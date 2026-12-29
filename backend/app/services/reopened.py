"""A backup that renews itself: Twitch's mobile player, reopened through a break.

A channel midroll is stitched into every stream this app keeps open, and into
nearly every new one from its first fetch. The exception, a finding of
VideoAdBlockForTwitch (https://github.com/cleanlock/VideoAdBlockForTwitch;
reimplemented, no source copied), is the player of Twitch's mobile website.
Measured on 28 December 2026 through a real midroll: seven streams opened six
seconds apart were all clean at 1080p while `ps4`, `tvos`, android, the mobile
feed and both preview tiers opened on the ad. Each lists the last 28 seconds, two
behind live, and is given the ad itself some 4-15 seconds later.

So this is one source as far as a session is concerned - a url it polls like any
other backup - with a different token behind it every few seconds. A token is
kept for as long as it is clean, and replaced within the poll that finds it
stitched. The new one's window reaches well back over what the old one missed,
and segments are placed by their clock, so nothing shows at the join.

It is the last resort all the same. A three-minute break costs some twenty
tokens, and Twitch is reported to open *every* new session from an address on an
ad once it has opened a few hundred - which would take the opening of every
channel down with it. Hence the limits below, and its place behind everything
else in `adblock.find_backups`.
"""

from __future__ import annotations

import asyncio
import time
from collections import OrderedDict, deque
from dataclasses import dataclass, field

import httpx

from app.crypto import random_device_id
from app.logging_conf import get_logger
from app.services import hls, twitch_playback
from app.services import http as shared_http

log = get_logger(__name__)

# What the backup machinery calls this source, where others are player types.
PLAYER_TYPE = "mobile"

# Least time between two tokens for one channel. Until it has passed, a stitched
# token's last clean playlist is served again: the timeline waits, and the next
# token's window covers the wait. Kept well inside the player's 12s of buffer.
MIN_INTERVAL_SECONDS = 6.0

# Not polled for this long, the break it was for is over: its token has long been
# stitched, and its last playlist is the past.
IDLE_SECONDS = 15.0

# New tokens in a row that opened on the ad before this channel is left alone,
# and for how long: a break is three minutes, so not for much of one.
GIVE_UP_AFTER = 3
REST_SECONDS = 20.0

# Tokens opened in any hour, over all channels. The figure reported to turn
# every new session's opening into an ad is about 250.
MAX_PER_HOUR = 150
_HOUR = 3600.0

_SCHEME = "reopened:"
_MEMORY = 64


@dataclass
class Reopened:
    """One channel's self-renewing stream, at one picture."""

    login: str
    quality: str
    match: twitch_playback.Variant | None
    url: str
    # The token on air, and the last clean playlist any of them gave.
    token_url: str | None = None
    playlist: str = ""
    opened_at: float = 0.0
    polled_at: float = 0.0
    stitched_in_a_row: int = 0
    resting_until: float = 0.0
    # Sessions at the same picture share the tokens, and must not both renew.
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    def available(self) -> bool:
        """Is this worth offering - on air already, or free to open a token?"""
        now = time.monotonic()
        if now < self.resting_until:
            return False
        on_air = self.token_url is not None and now - self.polled_at <= IDLE_SECONDS
        return on_air or opened_last_hour() < MAX_PER_HOUR


_by_url: OrderedDict[str, Reopened] = OrderedDict()
_opened: deque[float] = deque()


def opened_last_hour() -> int:
    now = time.monotonic()
    while _opened and now - _opened[0] >= _HOUR:
        _opened.popleft()
    return len(_opened)


def source(login: str, *, quality: str, match: twitch_playback.Variant | None) -> Reopened:
    """The self-renewing stream for a channel. Costs nothing until it is fetched."""
    picture = f"{match.width}x{match.height}@{match.frame_rate}" if match else "any"
    url = f"{_SCHEME}//{login.lower()}/{quality}/{picture}"
    found = _by_url.get(url)
    if found is None:
        found = _by_url[url] = Reopened(login=login, quality=quality, match=match, url=url)
    _by_url.move_to_end(url)
    while len(_by_url) > _MEMORY:
        _by_url.popitem(last=False)
    return found


def owns(url: str) -> bool:
    return url.startswith(_SCHEME)


def _clean(playlist: str, url: str) -> str | None:
    """The playlist to serve, or None if any of it is an ad.

    Without its ad announcements. Twitch lists a pod's dateranges a poll before
    the first of its segments, and a session remembers the ranges its backup has
    listed. They hold for this token only: the next one has programme at those
    same moments, which the session then took for the ad and held on black.
    """
    parsed = hls.parse_media_playlist(playlist, url, strip_ads=True)
    if not parsed.segments or parsed.ad_segment_count:
        return None
    return "".join(
        line for line in playlist.splitlines(keepends=True) if not _announces_ad(line)
    )


def _announces_ad(line: str) -> bool:
    return line.startswith("#EXT-X-DATERANGE:") and hls.is_ad_daterange(
        hls.parse_attributes(line.split(":", 1)[1])
    )


async def _get(url: str) -> str | None:
    """A token's playlist, or None if it did not answer with one."""
    try:
        response = await shared_http.get_client().get(url, headers=shared_http.UPSTREAM_HEADERS)
    except httpx.HTTPError:
        return None
    return response.text if response.status_code == 200 else None


async def _open(stream: Reopened) -> bool:
    """Put a new token on air. False if there is none, or it opened on the ad."""
    stream.opened_at = time.monotonic()
    _opened.append(stream.opened_at)
    try:
        master = await twitch_playback.fetch_master(
            stream.login, PLAYER_TYPE, device_id=random_device_id()
        )
    except twitch_playback.PlaybackError as exc:
        log.info("mobile stream could not be opened", login=stream.login, error=str(exc)[:160])
        return False
    variant = twitch_playback.pick_variant(
        master.variants, quality=stream.quality, match=stream.match
    )
    playlist = await _get(variant.url) if variant is not None else None
    if variant is None or playlist is None:
        return False
    clean = _clean(playlist, variant.url)
    if clean is None:
        stream.stitched_in_a_row += 1
        if stream.stitched_in_a_row >= GIVE_UP_AFTER:
            stream.stitched_in_a_row = 0
            stream.resting_until = time.monotonic() + REST_SECONDS
            log.info("new mobile streams open on the ad; leaving them for now", login=stream.login)
        return False
    stream.stitched_in_a_row = 0
    stream.token_url = variant.url
    stream.playlist = clean
    log.info(
        "opened a mobile stream to cover the ad break",
        login=stream.login,
        quality=variant.quality,
        last_hour=opened_last_hour(),
    )
    return True


async def fetch_playlist(url: str) -> tuple[int, str]:
    """(status, playlist) as `hls._fetch_playlist` would answer for a live token."""
    stream = _by_url.get(url)
    if stream is None:
        return 404, ""
    async with stream.lock:
        now = time.monotonic()
        if now - stream.polled_at > IDLE_SECONDS:
            stream.token_url = None
            stream.playlist = ""
        stream.polled_at = now

        if stream.token_url is not None:
            playlist = await _get(stream.token_url)
            clean = _clean(playlist, stream.token_url) if playlist is not None else None
            if clean is not None:
                stream.playlist = clean
                return 200, clean
            stream.token_url = None
        if stream.playlist and now - stream.opened_at < MIN_INTERVAL_SECONDS:
            return 200, stream.playlist
        if stream.available() and await _open(stream):
            return 200, stream.playlist
        return 503, ""


def reset() -> None:
    """Forget every stream, and how many were opened."""
    _by_url.clear()
    _opened.clear()
