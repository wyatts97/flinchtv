from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager, suppress

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from slowapi.errors import RateLimitExceeded

from app import __version__, static_files
from app.compression import CompressText
from app.config import get_config
from app.db import dispose_engine, init_db, session_scope
from app.logging_conf import configure_logging, get_logger
from app.ratelimit import limiter
from app.routers import (
    api_auth,
    api_channels,
    api_chat,
    api_debug,
    api_push,
    api_settings,
    api_system,
    api_vods,
    eventsub,
    hls,
    stream,
    tuner,
    watch,
)
from app.services import http as shared_http
from app.services import stream_session
from app.services.settings_store import get_settings_row
from app.worker import queue as job_queue
from app.worker.queue import coalesced_job_id, enqueue
from app.worker.settings import CRON_JOBS, FUNCTIONS

log = get_logger(__name__)
cfg = get_config()
configure_logging(cfg.log_level, cfg.log_format)


@asynccontextmanager
async def lifespan(app: FastAPI):
    cfg.ensure_dirs()
    await init_db()
    # Slow enough to notice, so done before anyone is waiting on a stream.
    await asyncio.to_thread(shared_http.ssl_context)
    async with session_scope() as session:
        row = await get_settings_row(session)
        log.info(
            "flinchtv api starting",
            version=__version__,
            setup_complete=row.setup_complete,
            media_root=str(cfg.media_root),
            eventsub=row.eventsub_enabled,
        )
    await job_queue.start(FUNCTIONS, CRON_JOBS)
    # Converge subscriptions after a restart.
    await enqueue(
        "reconcile_eventsub",
        job_id=coalesced_job_id("reconcile_eventsub", window=60),
        defer_seconds=15,
    )
    sweeper = asyncio.create_task(stream_session.sweeper_task())
    try:
        yield
    finally:
        sweeper.cancel()
        with suppress(asyncio.CancelledError):
            await sweeper
        await job_queue.stop()
        await shared_http.aclose()
        await dispose_engine()
        log.info("flinchtv api stopped")


app = FastAPI(
    title="FlinchTV",
    version=__version__,
    description="Watch and archive Twitch livestreams and VODs.",
    lifespan=lifespan,
    docs_url="/api/docs",
    openapi_url="/api/openapi.json",
    redoc_url=None,
)
app.state.limiter = limiter
app.add_middleware(CompressText)


@app.exception_handler(RateLimitExceeded)
async def rate_limit_handler(_request: Request, exc: RateLimitExceeded) -> JSONResponse:
    return JSONResponse(status_code=429, content={"detail": f"rate limit exceeded: {exc.detail}"})


app.include_router(api_auth.router)
app.include_router(api_settings.router)
app.include_router(api_channels.router)
app.include_router(api_vods.router)
app.include_router(api_system.router)
app.include_router(api_debug.router)
app.include_router(api_push.router)
app.include_router(api_chat.router)
app.include_router(watch.router)
app.include_router(tuner.router)
app.include_router(stream.router)
app.include_router(hls.router)
app.include_router(eventsub.router)


# ---------------------------------------------------------------- static SPA
static_dir = cfg.static_dir
if static_dir.is_dir():
    assets = static_dir / "assets"
    if assets.is_dir():
        app.mount("/assets", static_files.HashedAssets(directory=assets), name="assets")

    @app.get("/sw.js", include_in_schema=False)
    async def service_worker(request: Request):  # pragma: no cover
        # Never cached by the browser's HTTP cache: a stale worker keeps serving
        # a stale app shell, and updates are how a worker fix ever reaches you.
        path = static_dir / "sw.js"
        if path.exists():
            return static_files.serve_file(
                path,
                request.headers,
                cache_control=static_files.REVALIDATE,
                extra_headers={"Service-Worker-Allowed": "/"},
            )
        return JSONResponse(status_code=404, content={"detail": "not found"})

    @app.get("/{full_path:path}", include_in_schema=False)
    async def spa(full_path: str, request: Request):
        # Anything that is not an API/tuner route falls through to the SPA so
        # client-side routing works on refresh.
        if full_path.startswith(("api/", "tuner/", "hls/", "stream/", "eventsub/", "vod/")):
            return JSONResponse(status_code=404, content={"detail": "not found"})
        # The app's own top-level files (icons in every variant, the manifests):
        # Vite copies frontend/public to the root of the build, all of it public.
        if "/" not in full_path and "\\" not in full_path and full_path not in ("", ".", ".."):
            asset = static_dir / full_path
            if asset.is_file() and asset.resolve().parent == static_dir.resolve():
                return static_files.serve_file(
                    asset, request.headers, cache_control=static_files.SHORT
                )
        index = static_dir / "index.html"
        if index.exists():
            # Revalidated on every visit: it names the current build's files.
            return static_files.serve_file(
                index, request.headers, cache_control=static_files.REVALIDATE
            )
        return JSONResponse(status_code=404, content={"detail": "ui not built"})
else:  # pragma: no cover - dev mode, Vite serves the UI

    @app.get("/", include_in_schema=False)
    async def root():
        return {
            "name": "FlinchTV",
            "version": __version__,
            "ui": "not built - run `npm run dev` in frontend/ or build the docker image",
            "docs": "/api/docs",
        }
