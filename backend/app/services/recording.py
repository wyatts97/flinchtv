"""The channel's own in-progress recording, as a source for covering ad breaks.

Every other way out of a break asks Twitch for another *live* token and hopes it
is not carrying the ad too (services.adblock). Measured in December 2026, that
hope is mostly gone: across real prerolls and midrolls, all 39 combinations of
player type and platform tried were stitched on their very first fetch, and a
fresh token was clean on one or two polls in a hundred.

A channel that keeps past broadcasts is also being *recorded* while it is live,
and that recording is the broadcaster's output: Twitch's ads are stitched into
live playback sessions and never into it. It is public, it is served from the
same transcode at the same renditions, and it runs 1-12 seconds behind live.
Falling back to the recording when every live token is dirty is what TTV-AB
(GosuDRM) introduced in v42; no source was copied, and the splitting below is
our own.

What makes it seamless here is how a recording is put together. Its segments are
10 seconds long and each is five 2-second live segments laid end to end: on
channels served straight from the transcoder, byte for byte the ones the live
playlist lists, and everywhere with the same timestamps. Cut at those joins, the
recording yields exactly the live segments the ad replaced, each with the
wall-clock time it was broadcast - so the session folds them into its timeline
like any other source, with nothing repeated and nothing skipped.

Two things follow from where it is served:

* Twitch's recording CDN only allows `www.twitch.tv` to read it from a browser,
  so the pieces are relayed through us. That costs the server the stream's own
  bitrate, but only while a break is being covered from here.
* A piece exists once the 10-second segment it belongs to has been written, so a
  viewer ends up that much further behind live for the rest of the break.

Not every channel can be covered this way: some keep no recordings, some keep
them for subscribers only (a user token for a subscribed account unlocks those),
and some are recorded as fragmented MP4, which this does not cut. Those fall
back to the token pool.
"""

from __future__ import annotations

import asyncio
import contextlib
import re
import time
from collections import OrderedDict
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime

import httpx

from app.logging_conf import get_logger
from app.services import hls, mpegts, twitch_playback
from app.services import http as shared_http

log = get_logger(__name__)

# What the backup machinery calls this source, where others are player types.
PLAYER_TYPE = "recording"

USHER_VOD_URL = "https://usher.ttvnw.net/vod/{video_id}.m3u8"

# Furthest a recording may run behind live and still cover a break. Its lag is a
# sawtooth, rising 10s as each segment is written, and where that starts depends
# on the channel: measured in December 2026 it peaked at 10s on some, 15s on
# others and 20.4s on stableronaldo. At 18s that last one was dropped at the top
# of every cycle, a few seconds of black each time, all break long. Well past the
# peak, the recording has stopped, or its broadcast has.
MAX_LAG_SECONDS = 25.0

# How many of the newest recording segments are considered. Only ones not seen
# yet are downloaded, so this is how far a run of missed polls can be made up.
TAIL_SEGMENTS = 3
# Playlist lines that certainly hold them: at most a handful of tags each.
TAIL_LINES = TAIL_SEGMENTS * 8

# A segment is served piece by piece as it downloads. One poll waits this long
# for all of it, then - with nothing new to show yet - this long for a first
# piece. The download carries on regardless and the next poll picks it up.
SEGMENT_SETTLE_SECONDS = 1.0
SEGMENT_WAIT_SECONDS = 2.5

# Downloaded segments kept for the players about to ask for their pieces: for
# how long, and how much in all. A 1080p segment is about 10 MB.
CACHE_SECONDS = 60.0
CACHE_MAX_BYTES = 96 * 1024 * 1024
_CHUNK_BYTES = 256 * 1024

# Consecutive failed polls before a recording is given up and looked up again.
MAX_FAILURES = 3

# A join between two live segments is a program table followed at once by a
# keyframe; tables repeated mid-segment are not.
_JOIN_SEARCH_PACKETS = 12
# A join closer than this to the end of its segment is rounding, not a piece.
_MIN_PIECE_SECONDS = 0.1

_TOTAL_SECONDS = re.compile(r"^#EXT-X-TWITCH-TOTAL-SECS:([\d.]+)", re.MULTILINE)
_PIECE = re.compile(r"^(?P<url>[^#]+)#bytes=(?P<start>\d+)-(?P<end>\d+)$")

_ARCHIVE_QUERY = "query($login: String!) { user(login: $login) { stream { archiveVideo { id } } } }"


class RecordingUnavailable(RuntimeError):
    """This channel has no recording that can cover a break.

    `retry_after` is how long that is likely to stay true: a recording can
    appear a minute into a broadcast, while one kept for subscribers stays so.
    """

    def __init__(self, reason: str, retry_after: float) -> None:
        super().__init__(reason)
        self.retry_after = retry_after


@dataclass
class Recording:
    """One broadcast's recording, and the rendition of it in use."""

    login: str
    video_id: str
    variants: list[twitch_playback.Variant]
    variant: twitch_playback.Variant
    exact: bool = False
    # Epoch of the broadcast's first second, for a recording whose playlist
    # carries no wall-clock times of its own (see `anchor`).
    zero_epoch: float | None = None
    needs_anchor: bool = False
    failures: int = 0
    lag: float | None = None

    @property
    def url(self) -> str:
        return self.variant.url

    @property
    def ready(self) -> bool:
        """Can a piece of this recording be placed on the live timeline?"""
        return self.failures < MAX_FAILURES and not (
            self.needs_anchor and self.zero_epoch is None
        )

    def select(self, *, quality: str, match: twitch_playback.Variant | None) -> None:
        """Use the rendition matching the picture already playing."""
        chosen = twitch_playback.pick_variant(self.variants, quality=quality, match=match)
        if chosen is None:
            return
        self.variant = chosen
        self.exact = match is None or chosen.matches(match)
        _remember(chosen.url, self)

    def snapshot(self) -> dict:
        return {
            "video_id": self.video_id,
            "quality": self.variant.quality,
            "same_picture": self.exact,
            "ready": self.ready,
            "lag_s": round(self.lag, 1) if self.lag is not None else None,
            "failures": self.failures,
        }


# ------------------------------------------------------------------- lookup
async def _gql(body: dict, user_token: str | None) -> dict:
    headers = {"Client-ID": twitch_playback.CLIENT_ID}
    if user_token:
        # What makes a subscribers-only recording readable for a subscriber.
        headers["Authorization"] = f"OAuth {user_token}"
    try:
        response = await shared_http.get_client().post(
            twitch_playback.GQL_URL,
            json=body,
            headers=headers,
            timeout=twitch_playback.REQUEST_TIMEOUT,
        )
        payload = response.json() if response.status_code == 200 else None
    except (httpx.HTTPError, ValueError) as exc:
        raise RecordingUnavailable(f"twitch api request failed: {exc}", 10.0) from exc
    if not isinstance(payload, dict) or payload.get("errors"):
        raise RecordingUnavailable("twitch api rejected the request", 60.0)
    return payload.get("data") or {}


async def locate(
    login: str,
    *,
    quality: str = "best",
    match: twitch_playback.Variant | None = None,
    user_token: str | None = None,
) -> Recording:
    """Find the recording of a channel's current broadcast."""
    data = await _gql({"query": _ARCHIVE_QUERY, "variables": {"login": login}}, user_token)
    stream = (data.get("user") or {}).get("stream") or {}
    video_id = (stream.get("archiveVideo") or {}).get("id")
    if not video_id:
        raise RecordingUnavailable("the broadcast is not being recorded", 60.0)

    data = await _gql(
        {
            "operationName": "PlaybackAccessToken",
            "variables": {
                "isLive": False,
                "login": "",
                "isVod": True,
                "vodID": video_id,
                "playerType": "site",
                "platform": "web",
            },
            "extensions": {
                "persistedQuery": {
                    "version": 1,
                    "sha256Hash": twitch_playback.PLAYBACK_ACCESS_TOKEN_HASH,
                }
            },
        },
        user_token,
    )
    token = data.get("videoPlaybackAccessToken") or {}
    if not token.get("value") or not token.get("signature"):
        raise RecordingUnavailable("no playback token for the recording", 60.0)

    try:
        response = await shared_http.get_client().get(
            USHER_VOD_URL.format(video_id=video_id),
            params={
                "nauth": token["value"],
                "nauthsig": token["signature"],
                "allow_source": "true",
                "allow_audio_only": "true",
                "player": "twitchweb",
                "playlist_include_framerate": "true",
                "supported_codecs": "avc1",
            },
            headers=shared_http.UPSTREAM_HEADERS,
            timeout=twitch_playback.REQUEST_TIMEOUT,
        )
    except httpx.HTTPError as exc:
        raise RecordingUnavailable(f"recording request failed: {exc}", 10.0) from exc
    if response.status_code == 403:
        raise RecordingUnavailable("the recording is for subscribers only", 600.0)
    if response.status_code != 200:
        raise RecordingUnavailable(f"recording returned {response.status_code}", 30.0)

    variants = twitch_playback.parse_master(response.text)
    chosen = twitch_playback.pick_variant(variants, quality=quality, match=match)
    if chosen is None:
        raise RecordingUnavailable("the recording has no renditions", 30.0)
    found = Recording(login=login, video_id=video_id, variants=variants, variant=chosen)
    found.select(quality=quality, match=match)

    status, text, _lag_clock = await _get_playlist(found.url)
    if status != 200 or not text:
        raise RecordingUnavailable(f"recording playlist returned {status}", 30.0)
    if "#EXT-X-MAP" in text:
        raise RecordingUnavailable("the recording is fragmented MP4", 600.0)
    found.needs_anchor = "#EXT-X-PROGRAM-DATE-TIME:" not in text
    log.info(
        "recording located",
        login=login,
        video_id=video_id,
        quality=found.variant.quality,
        same_picture=found.exact,
        needs_anchor=found.needs_anchor,
    )
    return found


def broadcast_zero(live_playlist: str, url: str) -> float | None:
    """The epoch of a broadcast's first second, read off its live playlist.

    Both playlists count the broadcast's length so far in
    `#EXT-X-TWITCH-TOTAL-SECS`; the live one also says what time its end is. The
    count carries on through an ad break, so this works during one.
    """
    total = _TOTAL_SECONDS.search(live_playlist)
    if total is None:
        return None
    segments = hls.parse_media_playlist(live_playlist, url, strip_ads=False).segments
    if not segments or segments[-1].program_date_epoch is None:
        return None
    return segments[-1].program_date_epoch + segments[-1].duration - float(total.group(1))


# ------------------------------------------------------------------ cutting
class Cutter:
    """Finds the live segments inside a recording segment as its bytes arrive.

    `points` holds (byte offset, seconds from the start) of each, and always
    begins with (0, 0.0): when no joins are found the segment is one piece.
    Points are only ever added, so a piece already handed out stays valid.
    """

    def __init__(self) -> None:
        self.data = bytearray()
        self.points: list[tuple[int, float]] = [(0, 0.0)]
        self.complete = False
        self._pos = 0
        self._first: int | None = None
        # No (more) joins can be placed: not a transport stream we can read, or
        # its clock was reset part-way. What is left is one piece.
        self._closed = False

    def feed(self, chunk: bytes) -> None:
        self.data += chunk
        self._scan(_JOIN_SEARCH_PACKETS * mpegts.PACKET_SIZE)

    def finish(self) -> None:
        self._scan(0)
        self.complete = True

    def _scan(self, lookahead: int) -> None:
        """Look for joins, leaving `lookahead` bytes for when more has arrived."""
        size = mpegts.PACKET_SIZE
        data, pos = self.data, self._pos
        stop = len(data) - size - lookahead
        while pos <= stop and not self._closed:
            if data[pos] != mpegts.SYNC_BYTE:
                self._closed = True
            elif data[pos + 2] == 0 and data[pos + 1] & 0x1F == 0:
                self._join(pos, _keyframe_pts(data, pos + size))
            elif pos == 0:
                self._closed = True
            pos += size
        self._pos = pos

    def _join(self, pos: int, pts: int | None) -> None:
        if pts is None:
            # A table repeated mid-segment - unless it is the first, and then
            # there is no clock to place the others on.
            self._closed = pos == 0
        elif self._first is None:
            self._first = pts
        else:
            at = mpegts.signed_delta(pts, self._first) / mpegts.CLOCK_HZ
            if at > self.points[-1][1]:
                self.points.append((pos, at))
            else:
                self._closed = True

    def pieces(self, duration: float) -> list[tuple[int, int, float, float]]:
        """(start, stop, from second, to second) of every piece that is all here."""
        points = [p for p in self.points if p[1] < duration - _MIN_PIECE_SECONDS]
        if self.complete:
            points.append((len(self.data), duration))
        return [
            (begin, stop, at, until)
            for (begin, at), (stop, until) in zip(points, points[1:], strict=False)
        ]


def _keyframe_pts(data: bytes | bytearray, pos: int) -> int | None:
    """PTS of the video keyframe starting within a few packets of `pos`."""
    size = mpegts.PACKET_SIZE
    for at in range(pos, min(pos + _JOIN_SEARCH_PACKETS * size, len(data) - size + 1), size):
        if data[at + 2] == 0 and data[at + 1] & 0x1F == 0:
            # Another table first: the keyframe belongs to that one.
            return None
        if not data[at + 1] & 0x40 or not (data[at + 3] >> 4) & 0x02:
            continue
        # Adaptation field present, non-empty, with random_access_indicator.
        if not data[at + 4] or not data[at + 5] & 0x40:
            continue
        pts = mpegts.video_pes_pts(data, at)
        if pts is not None:
            return pts
    return None


# ------------------------------------------------------------------- segments
class _Segment(Cutter):
    """A recording segment being downloaded, or downloaded."""

    def __init__(self) -> None:
        super().__init__()
        self.task: asyncio.Task[None] | None = None
        # Set once there is a piece to serve, or never will be.
        self.started = asyncio.Event()


_segments: OrderedDict[str, _Segment] = OrderedDict()


def _download(url: str) -> _Segment:
    """The segment at `url`, its download started if it was not already."""
    segment = _segments.get(url)
    if segment is None:
        segment = _segments[url] = _Segment()
        segment.task = asyncio.create_task(_fill(url, segment))
    return segment


async def _fill(url: str, segment: _Segment) -> None:
    error = "no data"
    try:
        async with shared_http.get_client().stream(
            "GET", url, headers=shared_http.UPSTREAM_HEADERS, timeout=shared_http.SEGMENT_TIMEOUT
        ) as response:
            if response.status_code == 200:
                async for chunk in response.aiter_bytes(_CHUNK_BYTES):
                    segment.feed(chunk)
                    if len(segment.points) > 1:
                        segment.started.set()
                segment.finish()
            else:
                error = f"status {response.status_code}"
    except httpx.HTTPError as exc:
        error = str(exc)[:160] or type(exc).__name__
    finally:
        segment.started.set()
        if not segment.complete or not segment.data:
            # Forgotten, so the next poll tries again from the start.
            log.info("recording segment fetch failed", error=error)
            _forget(url, segment)
    while len(_segments) > 1 and sum(len(s.data) for s in _segments.values()) > CACHE_MAX_BYTES:
        _segments.popitem(last=False)
    asyncio.get_running_loop().call_later(CACHE_SECONDS, _forget, url, segment)


def _forget(url: str, segment: _Segment) -> None:
    if _segments.get(url) is segment:
        del _segments[url]


async def _wait_for(segments: list[_Segment]) -> None:
    """Give new segments a moment to arrive, and the first of them longer."""
    tasks = [s.task for s in segments if s.task is not None and not s.task.done()]
    if not tasks:
        return
    await asyncio.wait(tasks, timeout=SEGMENT_SETTLE_SECONDS)
    with contextlib.suppress(TimeoutError):
        await asyncio.wait_for(
            segments[0].started.wait(), SEGMENT_WAIT_SECONDS - SEGMENT_SETTLE_SECONDS
        )


# ------------------------------------------------------------------- playlist
# Every rendition url handed out, so a caller holding only the url - which is
# all the session engine keeps of a backup - can be answered from here.
_by_url: OrderedDict[str, Recording] = OrderedDict()
_URL_MEMORY = 256


def _remember(url: str, recording: Recording) -> None:
    _by_url[url] = recording
    _by_url.move_to_end(url)
    while len(_by_url) > _URL_MEMORY:
        _by_url.popitem(last=False)


def owns(url: str) -> bool:
    return url in _by_url


async def _get_playlist(url: str) -> tuple[int, str, float | None]:
    """(status, body, the CDN's clock when it answered)."""
    try:
        response = await shared_http.get_client().get(url, headers=shared_http.UPSTREAM_HEADERS)
    except httpx.HTTPError as exc:
        log.debug("recording playlist transport error", error=str(exc)[:160])
        return 0, "", None
    clock: float | None = None
    with contextlib.suppress(TypeError, ValueError):
        clock = parsedate_to_datetime(response.headers.get("date", "")).timestamp()
    return response.status_code, response.text, clock


def _place(recording: Recording, text: str) -> list[tuple[str, float, float]]:
    """(url, start epoch, duration) of the newest recording segments."""
    # A recording lists the whole broadcast - ten thousand segments on a day-long
    # one - and only its end is of any use here.
    tail = "\n".join(text.splitlines()[-TAIL_LINES:])
    segments = hls.parse_media_playlist(tail, recording.url, strip_ads=False).segments
    if not segments:
        return []
    if segments[-1].program_date_epoch is not None:
        return [
            (s.uri, s.program_date_epoch, s.duration)
            for s in segments[-TAIL_SEGMENTS:]
            if s.program_date_epoch is not None
        ]
    recording.needs_anchor = True
    total = _TOTAL_SECONDS.search(text)
    if recording.zero_epoch is None or total is None:
        return []
    placed = []
    end = recording.zero_epoch + float(total.group(1))
    for segment in reversed(segments[-TAIL_SEGMENTS:]):
        placed.append((segment.uri, end - segment.duration, segment.duration))
        end -= segment.duration
    return placed[::-1]


def _stamp(epoch: float) -> str:
    moment = datetime.fromtimestamp(round(epoch, 3), UTC)
    return moment.isoformat(timespec="milliseconds").replace("+00:00", "Z")


async def fetch_playlist(url: str) -> tuple[int, str]:
    """The recording's live end as a playlist of live-sized segments.

    Answers like any upstream playlist fetch, so the session treats a recording
    as it does every other backup. An empty body means there is nothing usable
    right now.
    """
    recording = _by_url.get(url)
    if recording is None:
        return 404, ""
    status, text, clock = await _get_playlist(url)
    placed = _place(recording, text) if status == 200 else []
    if not placed:
        recording.failures += 1
        return (status if status != 200 else 200), ""

    end = placed[-1][1] + placed[-1][2]
    recording.lag = (clock if clock is not None else time.time()) - end
    if recording.lag > MAX_LAG_SECONDS or "#EXT-X-ENDLIST" in text:
        recording.failures += 1
        log.info(
            "recording is too far behind to cover a break",
            login=recording.login,
            lag=round(recording.lag, 1),
        )
        return 200, ""

    # Everything newer than what is already here; just the newest on a first
    # look, since anything older was on screen before the break began.
    have = [i for i, (uri, _s, _d) in enumerate(placed) if uri in _segments]
    first = have[0] if have else len(placed) - 1
    run = [(_download(uri), uri, start, duration) for uri, start, duration in placed[first:]]
    await _wait_for([segment for segment, *_ in run if not segment.complete])

    # One unbroken run. A segment still downloading ends it: serving the one
    # after would skip what it holds.
    lines: list[str] = []
    longest = 0.0
    for segment, uri, start, duration in run:
        for begin, stop, at, until in segment.pieces(duration):
            lines += [
                f"#EXT-X-PROGRAM-DATE-TIME:{_stamp(start + at)}",
                f"#EXTINF:{until - at:.3f},live",
                f"{uri}#bytes={begin}-{stop}",
            ]
            longest = max(longest, until - at)
        if not segment.complete:
            break
    if not lines:
        # Slow is not broken: a download still running will be there next time.
        if all(segment.task is None or segment.task.done() for segment, *_ in run):
            recording.failures += 1
        return 200, ""
    recording.failures = 0
    header = ["#EXTM3U", "#EXT-X-VERSION:3", f"#EXT-X-TARGETDURATION:{max(1, round(longest))}"]
    return 200, "\n".join([*header, "#EXT-X-MEDIA-SEQUENCE:0", *lines]) + "\n"


# --------------------------------------------------------------------- pieces
def is_piece(url: str) -> bool:
    return _PIECE.match(url) is not None


async def fetch_piece(url: str) -> bytes | None:
    """The bytes of one piece, from memory or - if it has aged out - the CDN.

    A piece is named by its segment's url and a `#bytes=start-stop` fragment,
    `stop` exclusive. Deliberately not an HLS byte range: the player cannot
    read this CDN itself, so the range is ours to apply.
    """
    match = _PIECE.match(url)
    if match is None:
        return None
    source, begin, stop = match["url"], int(match["start"]), int(match["end"])
    if stop <= begin:
        return None
    segment = _segments.get(source)
    if segment is not None and (segment.complete or stop <= len(segment.data)):
        return bytes(segment.data[begin:stop]) or None
    try:
        response = await shared_http.get_client().get(
            source,
            headers={**shared_http.UPSTREAM_HEADERS, "Range": f"bytes={begin}-{stop - 1}"},
            timeout=shared_http.SEGMENT_TIMEOUT,
        )
    except httpx.HTTPError as exc:
        log.info("recording piece fetch failed", error=str(exc)[:160])
        return None
    if response.status_code == 206:
        return response.content or None
    if response.status_code == 200:
        return response.content[begin:stop] or None
    return None


def reset() -> None:
    """Forget every recording and cached segment."""
    for segment in _segments.values():
        if segment.task is not None:
            segment.task.cancel()
    _segments.clear()
    _by_url.clear()
