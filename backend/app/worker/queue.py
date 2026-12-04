"""In-process background job queue.

Jobs run as asyncio tasks inside the API process, so the app needs no broker
and no separate worker container. The behaviour callers rely on is the one the
earlier arq/Redis queue had:

* `job_id` dedupes. An enqueue is refused while a job with that id is waiting
  or running, and for `KEEP_RESULT_SECONDS` after it finished - which is what
  lets e.g. `notify_live:<stream id>` stop EventSub and polling from both
  announcing the same broadcast.
* `defer_seconds` delays the start.
* At most `MAX_JOBS` run at once; each is cut off after `JOB_TIMEOUT_SECONDS`.
* A failing job is logged and not retried. The cron jobs reconcile state.

Nothing is persisted: jobs waiting at shutdown are dropped. Every task re-reads
its state from the database and the cron jobs re-derive anything missed, so a
restart costs at most a delay.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import Awaitable, Callable, Iterable
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from app.logging_conf import get_logger

log = get_logger(__name__)

TaskFn = Callable[..., Awaitable[Any]]

MAX_JOBS = 8
JOB_TIMEOUT_SECONDS = 60 * 60 * 8  # long VOD downloads
KEEP_RESULT_SECONDS = 3600

# A fixed job id means "run at most once an hour" (see above), which is rarely
# what a burst of triggers wants. Bucketing the id by a short window coalesces
# the burst without the hour-long blackout.
COALESCE_SECONDS = 30


def coalesced_job_id(name: str, *, window: int = COALESCE_SECONDS) -> str:
    """A job id that dedupes triggers within `window` seconds and no longer."""
    return f"{name}:{int(time.time() // window)}"


@dataclass(frozen=True, slots=True)
class CronJob:
    """Run `fn` at every local minute matching all the given fields.

    A field left as None matches every value, as in crontab.
    """

    fn: TaskFn
    minute: frozenset[int] | None = None
    hour: frozenset[int] | None = None
    run_at_startup: bool = False

    @property
    def name(self) -> str:
        return self.fn.__name__

    def matches(self, when: datetime) -> bool:
        return (self.minute is None or when.minute in self.minute) and (
            self.hour is None or when.hour in self.hour
        )


def cron(
    fn: TaskFn,
    *,
    minute: Iterable[int] | int | None = None,
    hour: Iterable[int] | int | None = None,
    run_at_startup: bool = False,
) -> CronJob:
    def _norm(value: Iterable[int] | int | None) -> frozenset[int] | None:
        if value is None:
            return None
        return frozenset({value}) if isinstance(value, int) else frozenset(value)

    return CronJob(fn, _norm(minute), _norm(hour), run_at_startup)


@dataclass(slots=True)
class _Runner:
    functions: dict[str, TaskFn]
    cron_jobs: list[CronJob]
    semaphore: asyncio.Semaphore = field(default_factory=lambda: asyncio.Semaphore(MAX_JOBS))
    active: dict[str, asyncio.Task[Any]] = field(default_factory=dict)
    finished: dict[str, float] = field(default_factory=dict)
    cron_task: asyncio.Task[None] | None = None

    def _forget_old_results(self) -> None:
        cutoff = time.monotonic() - KEEP_RESULT_SECONDS
        for job_id in [j for j, at in self.finished.items() if at < cutoff]:
            del self.finished[job_id]

    def submit(
        self,
        task: str,
        args: tuple[Any, ...],
        kwargs: dict[str, Any],
        *,
        job_id: str | None,
        defer_seconds: float | None,
    ) -> str | None:
        fn = self.functions.get(task)
        if fn is None:
            log.error("unknown job", task=task)
            return None
        self._forget_old_results()
        job_id = job_id or uuid.uuid4().hex
        if job_id in self.active or job_id in self.finished:
            return None
        self.active[job_id] = asyncio.create_task(
            self._run(job_id, task, fn, args, kwargs, defer_seconds or 0),
            name=f"job:{job_id}",
        )
        return job_id

    async def _run(
        self,
        job_id: str,
        task: str,
        fn: TaskFn,
        args: tuple[Any, ...],
        kwargs: dict[str, Any],
        defer_seconds: float,
    ) -> None:
        try:
            if defer_seconds > 0:
                await asyncio.sleep(defer_seconds)
            async with self.semaphore:
                ctx = {"job_id": job_id, "job_try": 1}
                started = time.monotonic()
                async with asyncio.timeout(JOB_TIMEOUT_SECONDS):
                    await fn(ctx, *args, **kwargs)
                log.debug(
                    "job finished",
                    task=task,
                    job_id=job_id,
                    seconds=round(time.monotonic() - started, 2),
                )
        except asyncio.CancelledError:
            raise
        except TimeoutError:
            log.error("job timed out", task=task, job_id=job_id)
        except Exception as exc:  # noqa: BLE001 - one job must not take down the rest
            log.exception("job failed", task=task, job_id=job_id, error=str(exc))
        finally:
            self.active.pop(job_id, None)
            self.finished[job_id] = time.monotonic()

    def _cron_running(self, job: CronJob) -> bool:
        prefix = f"cron:{job.name}:"
        return any(j.startswith(prefix) for j in self.active)

    def _fire(self, job: CronJob, stamp: int) -> None:
        # Overlapping runs of one cron job only ever duplicate work.
        if self._cron_running(job):
            log.debug("cron job still running, skipping this tick", task=job.name)
            return
        self.submit(job.name, (), {}, job_id=f"cron:{job.name}:{stamp}", defer_seconds=None)

    async def cron_loop(self) -> None:
        for job in self.cron_jobs:
            if job.run_at_startup:
                self._fire(job, 0)
        while True:
            # Wake just after each minute boundary.
            await asyncio.sleep(60 - (time.time() % 60) + 0.05)
            now = datetime.now()
            stamp = int(time.time() // 60)
            for job in self.cron_jobs:
                if job.matches(now):
                    self._fire(job, stamp)


_runner: _Runner | None = None


async def start(functions: Iterable[TaskFn], cron_jobs: Iterable[CronJob]) -> None:
    """Start running jobs. Called once from the app's lifespan."""
    global _runner
    if _runner is not None:
        return
    jobs = list(cron_jobs)
    _runner = _Runner({fn.__name__: fn for fn in functions}, jobs)
    _runner.cron_task = asyncio.create_task(_runner.cron_loop(), name="cron")
    log.info("background jobs started", functions=len(_runner.functions), cron_jobs=len(jobs))


async def stop() -> None:
    """Cancel the scheduler and every running or waiting job."""
    global _runner
    runner, _runner = _runner, None
    if runner is None:
        return
    tasks = [t for t in (runner.cron_task, *runner.active.values()) if t is not None]
    for t in tasks:
        t.cancel()
    for t in tasks:
        with suppress(asyncio.CancelledError, Exception):
            await t
    log.info("background jobs stopped", cancelled=len(tasks) - 1)


def running() -> bool:
    return _runner is not None


async def enqueue(
    task: str,
    *args: Any,
    job_id: str | None = None,
    defer_seconds: int | None = None,
    **kwargs: Any,
) -> str | None:
    """Queue a job. Returns its id, or None when it was not queued.

    Not queued means a job with this `job_id` is already waiting or running, or
    finished less than `KEEP_RESULT_SECONDS` ago - or that the queue is not
    running at all (tests, or a call during shutdown).
    """
    if _runner is None:
        log.debug("job queue not running, dropping job", task=task, job_id=job_id)
        return None
    queued = _runner.submit(task, args, kwargs, job_id=job_id, defer_seconds=defer_seconds)
    if queued is None and task in _runner.functions:
        log.debug("job already queued, skipping duplicate", task=task, job_id=job_id)
    return queued
