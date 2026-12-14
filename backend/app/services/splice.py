"""Live channels for Jellyfin at full quality, with ad breaks spliced out.

This is the built-in player's ad handling, made safe for ffmpeg. The stream
session (services.stream_session) does what it does for the browser: plays the
channel at full quality, and when an ad break starts, switches to a clean copy
of the same stream from another Twitch player type kept warm in the background
(services.adblock). What changes is the output. Instead of a playlist for
hls.js, Jellyfin gets one continuous MPEG-TS stream, assembled here segment by
segment - the same shape streamlink used to hand it, so nothing on Jellyfin's
side changes.

Jellyfin's ffmpeg freezes on two things the browser shrugs off: a picture that
changes size mid-stream, and timestamps that jump. So this path only ever
switches to a copy at the *same* resolution and frame rate - never the 360p
bridge the browser falls back to - and every seam is made continuous:

* A same-picture copy is the same transcode. Measured live, a segment fetched
  through `embed` or `popout` is byte-for-byte the one `site` serves for that
  moment, so that seam needs nothing at all.
* When nothing clean exists, the session holds. For the browser a hold is a
  black 640x360 second; here it is the last keyframe the stream sent, shown
  again at the stream's own resolution, with silent audio - a frozen picture
  rather than a resized one, and decodable by anything that was already
  playing the stream.
* Anything that still does not line up - the content after a hold, a segment
  that could not be fetched - is re-stamped so its clock carries on from where
  the output left off (see `Splicer.content`).

The output keeps one program table and one set of PIDs for its whole life, and
its continuity counters never skip, so ffmpeg sees one unbroken stream however
many sources went into it.
"""

from __future__ import annotations

import asyncio
import functools
import itertools
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path

import httpx

from app.config import get_config
from app.logging_conf import get_logger
from app.services import http as shared_http
from app.services import live_stream, mpegts, recording
from app.services.hls import OutputSegment
from app.services.stream_session import StreamSession

log = get_logger(__name__)

# What the session is told a hold segment's url is. Never fetched: the splicer
# makes the hold itself.
HOLD_SCHEME = "flinchtv-hold:"

# The hold asset the browser path serves, used here only for its silent audio.
HOLD_SEGMENT_PATH = Path(__file__).resolve().parent.parent / "assets" / "hold.ts"

# How far a source's clock may disagree with the output's before it is
# re-stamped. Consecutive segments of one source agree to the tick, and copies
# of one transcode are the same bytes; this only absorbs a playlist whose
# EXTINF is rounded. Anything real - a skipped segment, a source on another
# clock - is a second or more.
REBASE_TOLERANCE_TICKS = round(0.1 * mpegts.CLOCK_HZ)

# A hold's PCR runs this far ahead of its picture, as a muxer's would.
HOLD_PCR_LEAD_TICKS = round(0.5 * mpegts.CLOCK_HZ)

# AAC frames are 1024 samples.
AAC_FRAME_SAMPLES = 1024

VIDEO_STREAM_ID = 0xE0
AUDIO_STREAM_ID = 0xC0


def hold_uri(seq: int) -> str:
    return f"{HOLD_SCHEME}{seq}"


def is_hold(segment: OutputSegment) -> bool:
    return segment.uri.startswith(HOLD_SCHEME)


@functools.cache
def silent_aac_frame() -> bytes | None:
    """One frame of silent AAC, taken from the hold asset."""
    try:
        data = HOLD_SEGMENT_PATH.read_bytes()
    except OSError:  # pragma: no cover - packaging error
        log.error("hold segment asset is missing", path=str(HOLD_SEGMENT_PATH))
        return None
    program = mpegts.scan_segment(data).program
    if program is None or program.audio_pid is None:
        return None
    frames = [
        frame
        for payload in mpegts.elementary_stream(data, program.audio_pid)
        for frame in mpegts.adts_frames(payload)
    ]
    # The last: well past any encoder priming at the start of the file.
    return frames[-1] if frames else None


@dataclass
class SpliceStats:
    segments: int = 0
    holds: int = 0
    rebases: int = 0
    # Segments that could not be used at all: unfetchable, or not a stream.
    dropped: int = 0
    # Hold seconds before the first keyframe, when there is nothing to freeze.
    skipped_holds: int = 0


def _kind(stream_type: int) -> object:
    if stream_type in mpegts.VIDEO_STREAM_TYPES:
        return "video"
    if stream_type in mpegts.AUDIO_STREAM_TYPES:
        return "audio"
    return stream_type


class Splicer:
    """Turns source segments and holds into one continuous transport stream.

    Pure bytes in, bytes out, so it can be tested without a network. The first
    segment fixes the output's program table and PIDs; everything after it is
    fitted to them.
    """

    def __init__(self, *, login: str = "", silent_audio: bytes | None = None) -> None:
        self.login = login
        self.program: mpegts.Program | None = None
        self.stats = SpliceStats()
        # Added to every source timestamp, so the output's clock runs on.
        self.offset = 0
        # Where the next picture should be shown, on the output's clock. Video
        # sets the clock: it is what a viewer sees jump.
        self.expected: int | None = None
        # Where the audio should carry on from. A frame or so ahead of the
        # video, the way the source muxed it, and kept that way through holds.
        self.expected_audio: int | None = None
        self.keyframe: bytes | None = None
        self.adts_header: bytes | None = None
        self.last_pcr: int | None = None
        self._silent = silent_audio
        self._audio_lag: float | None = None
        self._source_program: mpegts.Program | None = None
        self._pid_maps: dict[tuple, dict[int, int]] = {}
        self._counter = mpegts.ContinuityCounter()
        self._warned_audio = False

    @property
    def started(self) -> bool:
        return self.expected is not None

    def content(self, data: bytes, duration: float, *, seam: bool = False) -> bytes:
        """Fit one source segment onto the output. Empty when it is unusable."""
        scan = mpegts.scan_segment(data)
        program = scan.program or self._source_program
        if program is None or scan.first_pts is None:
            self.stats.dropped += 1
            return b""
        if self.program is None:
            self.program = program
        self._source_program = program

        clock = scan.video_pts if scan.video_pts is not None else scan.first_pts
        if self.expected is not None:
            # Copies of the same transcode line up exactly, and so does each
            # segment of one source with the one before it. Anything else - the
            # content after a hold, a segment skipped - is moved to carry on
            # from where the output ended.
            drift = mpegts.signed_delta(mpegts.wrap(clock + self.offset), self.expected)
            if abs(drift) > REBASE_TOLERANCE_TICKS:
                self.offset = mpegts.wrap(self.offset - drift)
                self.stats.rebases += 1
                log.info(
                    "re-stamping a source onto the stream's clock",
                    login=self.login,
                    seconds=round(drift / mpegts.CLOCK_HZ, 3),
                    seam=seam,
                )
        ticks = round(duration * mpegts.CLOCK_HZ)
        self.expected = mpegts.wrap(clock + self.offset + ticks)
        self.expected_audio = (
            mpegts.wrap(scan.audio_pts + self.offset + ticks) if scan.audio_pts is not None else None
        )
        if scan.keyframe is not None:
            self.keyframe = scan.keyframe
        if scan.adts_header is not None:
            self.adts_header = scan.adts_header

        body, last_pcr = mpegts.remux(
            data,
            program_pids=frozenset({mpegts.PAT_PID, program.pmt_pid}),
            pid_map=self._pid_map(program),
            ticks=self.offset,
        )
        if last_pcr is not None:
            self.last_pcr = last_pcr
        self._audio_lag = None
        self.stats.segments += 1
        return self._emit(body)

    def hold(self, duration: float) -> bytes:
        """`duration` seconds of the last keyframe, frozen, with silent audio.

        Empty before the stream has sent a keyframe: there is nothing to show,
        and a picture of any other size is the thing that freezes ffmpeg.
        """
        program = self.program
        if program is None or self.keyframe is None or self.expected is None:
            self.stats.skipped_holds += 1
            return b""
        video_pid = program.video_pid
        if video_pid is None:
            self.stats.skipped_holds += 1
            return b""

        start = self.expected
        ticks = round(duration * mpegts.CLOCK_HZ)
        pcr = mpegts.wrap(start - HOLD_PCR_LEAD_TICKS)
        if self.last_pcr is not None and mpegts.signed_delta(pcr, self.last_pcr) <= 0:
            pcr = mpegts.wrap(self.last_pcr + 1)
        self.last_pcr = pcr

        body = bytearray()
        on_video = program.pcr_pid == video_pid
        if not on_video:
            body += mpegts.packetize(program.pcr_pid, b"", pcr=pcr)
        body += mpegts.packetize(
            video_pid,
            mpegts.pes_packet(VIDEO_STREAM_ID, self.keyframe, start),
            pcr=pcr if on_video else None,
            random_access=True,
        )

        frame = self._silent_frame()
        audio_pid = program.audio_pid
        audio_start = self.expected_audio if self.expected_audio is not None else start
        if frame is not None and audio_pid is not None:
            rate = mpegts.adts_sample_rate(frame) or 48_000
            frame_ticks = AAC_FRAME_SAMPLES * mpegts.CLOCK_HZ / rate
            # Carried across a run of holds, so their audio neither drifts
            # nor overlaps however the frame length divides into a second.
            clock = audio_start + (self._audio_lag or 0.0)
            end = audio_start + ticks
            while clock < end:
                body += mpegts.packetize(
                    audio_pid, mpegts.pes_packet(AUDIO_STREAM_ID, frame, mpegts.wrap(round(clock)))
                )
                clock += frame_ticks
            self._audio_lag = clock - end

        self.expected = mpegts.wrap(start + ticks)
        self.expected_audio = mpegts.wrap(audio_start + ticks)
        self.stats.holds += 1
        return self._emit(body)

    def _silent_frame(self) -> bytes | None:
        frame = self._silent
        if frame is None:
            return None
        header = self.adts_header
        if header is None:
            return frame
        if mpegts.adts_channels(header) != mpegts.adts_channels(frame):
            if not self._warned_audio:
                self._warned_audio = True
                log.warning(
                    "stream audio layout does not match the silent frame; holds will be mute",
                    login=self.login,
                    channels=mpegts.adts_channels(header),
                )
            return None
        return mpegts.with_sample_rate(frame, header)

    def _pid_map(self, program: mpegts.Program) -> dict[int, int]:
        """Source PIDs onto the output's, matched by what each stream carries."""
        key = (program.streams, program.pcr_pid)
        cached = self._pid_maps.get(key)
        if cached is not None:
            return cached
        assert self.program is not None
        mapping: dict[int, int] = {}
        taken: set[int] = set()
        for stream_type, pid in program.streams:
            for out_type, out_pid in self.program.streams:
                if out_pid not in taken and _kind(out_type) == _kind(stream_type):
                    mapping[pid] = out_pid
                    taken.add(out_pid)
                    break
        if program.pcr_pid not in mapping:
            mapping[program.pcr_pid] = self.program.pcr_pid
        self._pid_maps[key] = mapping
        return mapping

    def _emit(self, body: bytes | bytearray) -> bytes:
        assert self.program is not None
        buf = bytearray(self.program.pat_packet + self.program.pmt_packet)
        buf += body
        self._counter.apply(buf)
        return bytes(buf)


# ------------------------------------------------------------------ the loop
class StreamOffline(RuntimeError):
    """The broadcast has ended."""


class StreamStartError(RuntimeError):
    """No stream bytes could be produced in time."""


# Advances the channel's session one poll and returns it.
Poll = Callable[[], Awaitable[StreamSession | None]]
SegmentFetcher = Callable[[str], Awaitable[bytes | None]]

# Twitch's segments are two seconds; one poll per segment keeps up without
# spending playlist fetches. A poll that brought nothing is retried sooner.
POLL_SECONDS = 2.0
EMPTY_POLL_SECONDS = 1.0
FAILED_POLL_SECONDS = 2.0


async def fetch_segment(url: str) -> bytes | None:
    """One segment's bytes from Twitch's CDN, or None after a retry."""
    if recording.is_piece(url):
        return await recording.fetch_piece(url) or await recording.fetch_piece(url)
    cfg = get_config()
    timeout = httpx.Timeout(cfg.live_segment_timeout_seconds, connect=5.0)
    for _ in range(2):
        try:
            response = await shared_http.get_client().get(
                url, headers=shared_http.UPSTREAM_HEADERS, timeout=timeout
            )
        except httpx.HTTPError as exc:
            log.debug("segment fetch failed", error=str(exc)[:200])
            continue
        if response.status_code == 200 and response.content:
            return response.content
    return None


def _content_end(segment: OutputSegment) -> float | None:
    """Where a content segment ends, in PROGRAM-DATE-TIME epoch seconds."""
    if not segment.key.startswith("pdt:"):
        return None
    try:
        return int(segment.key[4:]) / 10 + segment.duration
    except ValueError:
        return None


@dataclass(eq=False)
class SplicedStream:
    """One Jellyfin viewer of one channel: polls the session, writes the stream."""

    id: int
    login: str
    poll: Poll
    fetch: SegmentFetcher
    live_edge: int
    splicer: Splicer
    started_at: float = field(default_factory=time.monotonic)
    bytes_sent: int = 0
    closed: bool = False
    first_chunk: bytes = b""
    # Which session, and how far through its window, this viewer has got.
    _session: StreamSession | None = None
    _last_seq: int = -1
    # The end of the newest content written, so a replacement session (the
    # old one aged out) picks up where this one left off.
    _written_until: float | None = None
    _last_progress: float = field(default_factory=time.monotonic)

    async def open(self, timeout: float) -> None:
        """Poll until the first real bytes exist, or raise.

        Answering only once there is something to send is what lets the route
        return a genuine 503 for an offline channel instead of a 200 that ends
        at once.
        """
        deadline = time.monotonic() + timeout
        last_error = "nothing playable yet"
        parts: list[bytes] = []
        while not parts:
            if time.monotonic() > deadline:
                raise StreamStartError(f"no stream bytes within {timeout:.0f}s: {last_error}")
            try:
                session = await self.poll()
            except (StreamOffline, asyncio.CancelledError):
                raise
            except Exception as exc:  # noqa: BLE001 - retried until the deadline
                last_error = str(exc)[:200]
                session = None
            if session is not None:
                parts = [chunk async for chunk in self._produce(session)]
            if not parts:
                await asyncio.sleep(EMPTY_POLL_SECONDS)
        self.first_chunk = b"".join(parts)

    async def iter_bytes(self):
        """Yield the stream until the broadcast ends or the client goes away."""
        cfg = get_config()
        try:
            if self.first_chunk:
                self.bytes_sent += len(self.first_chunk)
                yield self.first_chunk
            while not self.closed:
                began = time.monotonic()
                wrote = False
                try:
                    session = await self.poll()
                except StreamOffline:
                    log.info("broadcast ended; closing spliced stream", login=self.login)
                    return
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001 - every poll failure is retried
                    log.info("spliced stream poll failed", login=self.login, error=str(exc)[:200])
                    session = None
                if session is not None:
                    async for chunk in self._produce(session):
                        wrote = True
                        self.bytes_sent += len(chunk)
                        yield chunk
                if wrote:
                    self._last_progress = time.monotonic()
                elif time.monotonic() - self._last_progress > cfg.live_stream_timeout_seconds:
                    log.warning(
                        "spliced stream made no progress; ending it",
                        login=self.login,
                        seconds=cfg.live_stream_timeout_seconds,
                    )
                    return
                if wrote:
                    pause = POLL_SECONDS
                elif session is None:
                    pause = FAILED_POLL_SECONDS
                else:
                    pause = EMPTY_POLL_SECONDS
                await asyncio.sleep(max(0.0, pause - (time.monotonic() - began)))
        finally:
            self.close()

    async def _produce(self, session: StreamSession):
        """Write every segment this viewer has not had yet, as each is ready."""
        for segment in self._pending(session):
            if is_hold(segment):
                chunk = self.splicer.hold(segment.duration)
            else:
                data = await self.fetch(segment.uri)
                if data is None:
                    # Whatever comes next is re-stamped over the gap.
                    self.splicer.stats.dropped += 1
                    log.info("segment could not be fetched; skipping it", login=self.login)
                    continue
                # Tens of milliseconds of byte work per 1080p segment: off the
                # event loop, so it never delays anyone else's playlist.
                chunk = await asyncio.to_thread(
                    self.splicer.content, data, segment.duration, seam=segment.discontinuity
                )
                end = _content_end(segment)
                if chunk and end is not None:
                    self._written_until = end
            if chunk:
                yield chunk

    def _pending(self, session: StreamSession) -> list[OutputSegment]:
        """The segments of the session's window this viewer has not written yet."""
        window = list(session.window)
        if session is self._session:
            pending = [s for s in window if s.seq > self._last_seq]
        elif self._session is None:
            # Join near the live edge, as streamlink does: a few segments of
            # cushion, not the whole window.
            pending = window[-self.live_edge :] if self.live_edge > 0 else window
        else:
            # The old session aged out and a new one numbers from scratch.
            # Carry on after the content already written; holds ahead of the
            # first new content stand for time that is already on screen.
            log.info("stream session was replaced; resuming", login=self.login)
            pending = []
            for segment in window:
                end = _content_end(segment)
                if not pending and (
                    end is None or (self._written_until is not None and end <= self._written_until)
                ):
                    continue
                pending.append(segment)
        self._session = session
        if window:
            self._last_seq = window[-1].seq
        return pending

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        _active.pop(self.id, None)
        stats = self.splicer.stats
        log.info(
            "spliced stream closed",
            login=self.login,
            seconds=round(time.monotonic() - self.started_at, 1),
            megabytes=round(self.bytes_sent / 1_000_000, 1),
            segments=stats.segments,
            holds=stats.holds,
            rebases=stats.rebases,
            dropped=stats.dropped,
        )


_ids = itertools.count(1)
_active: dict[int, SplicedStream] = {}
_starting = 0


async def open_stream(
    login: str,
    *,
    poll: Poll,
    fetch: SegmentFetcher = fetch_segment,
) -> SplicedStream:
    """Start a spliced stream and return once its first bytes exist.

    Raises `StreamOffline`, `StreamStartError` or
    `live_stream.StreamCapacityError`.
    """
    global _starting
    cfg = get_config()
    # Shares the cap with the streamlink path: one setting bounds both.
    in_use = len(_active) + _starting + live_stream.active_count()
    if in_use >= cfg.max_live_streams:
        raise live_stream.StreamCapacityError(
            f"all {cfg.max_live_streams} live stream slots are in use"
        )
    _starting += 1
    try:
        stream = SplicedStream(
            id=next(_ids),
            login=login,
            poll=poll,
            fetch=fetch,
            live_edge=cfg.live_hls_live_edge,
            splicer=Splicer(login=login, silent_audio=silent_aac_frame()),
        )
        log.info("starting spliced stream", login=login)
        await stream.open(cfg.live_startup_timeout_seconds)
    finally:
        _starting -= 1
    _active[stream.id] = stream
    log.info("spliced stream started", login=login, active=len(_active))
    return stream


def snapshot() -> list[dict]:
    """Active spliced streams, for the debug endpoint."""
    now = time.monotonic()
    return [
        {
            "login": s.login,
            "age_s": round(now - s.started_at, 1),
            "megabytes": round(s.bytes_sent / 1_000_000, 2),
            "segments": s.splicer.stats.segments,
            "holds": s.splicer.stats.holds,
            "rebases": s.splicer.stats.rebases,
            "dropped": s.splicer.stats.dropped,
        }
        for s in _active.values()
    ]


def active_count() -> int:
    return len(_active)
