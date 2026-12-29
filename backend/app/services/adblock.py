"""Backup-stream ad avoidance.

Technique adapted from TTV-AB by GosuDRM - https://github.com/GosuDRM/TTV-AB
(MIT-based licence with attribution) and from the VAFT / `twitch-videoad`
userscripts. No source was copied; the approach and its constants are
reimplemented here.

The insight this module exists for: Twitch stitches ads **per token**, not per
channel. During a break on the stream being watched, another token for the same
channel is often carrying the live content, so the break can become a seam
instead of a hole.

What decides whether that works is *which* token. Measured live (September
2026), minting a fresh token for `embed`, `popout`, `site` or
`picture-by-picture`:

* the first playlist fetched for it is clean,
* a ~30s preroll is stitched into it a few seconds later,
* and once the preroll has played out, the token carries clean live content.

`autoplay` (the android preview tier, 360p) was never stitched at all - until
December 2026, when it began getting prerolls and midrolls like the rest.

So a token minted *during* a break - which is what this module used to do,
on every search - passes a first-fetch "clean" check and then serves its own
preroll moments after being spliced in: every hand-over lasted 3-8s before
the next one, with black in between. The search's verdict was worthless
because the one fetch it rested on was the one fetch Twitch never stitches.

What works instead is a **warm pool**: one long-lived token per player type,
minted once and fetched on every poll of the session, like a viewer that
never stops watching. A token plays out its preroll while nothing depends on
it, and is only offered as a backup once it has - "seasoned". A break is then
covered by a token that has already had its ad, the pool keeps judging every
token live, and a hand-over mid-break goes to another token that is clean
*now*, not to a fresh one that will be stitched in a few seconds.

A channel midroll, though, is stitched into *every* web and android token
within a second or two of the native stream (measured December 2026),
`autoplay` included - it is no longer the never-stitched tier it was - and
carried for the whole pod, three minutes and more for a long break. Two things
follow from that:

* **Other apps' streams.** Twitch decides ads per platform as well as per
  player type, so the pool also keeps the stream Twitch's iOS and PlayStation 5
  apps are given (`twitch_playback.PLATFORM_SOURCES`). Those were what the
  browser blockers found still clean through midrolls.
* **A device of its own.** Every warm token used to be minted under the
  install's device id - the one the native stream and the ad-event report use.
  Watched side by side through six live midrolls on three channels (December
  2026), copies each under their own long-lived device id stayed clean through
  every break on every player type but `embed`, while the install's tokens had
  all been stitched within a second of the native stream. A backup is now its
  own viewer from the moment it is minted, for as long as it lives.
* **No new viewers mid-break.** This module used to retire a token caught in a
  midroll and re-mint it under a new device id, on the theory that a newcomer
  gets a short preroll rather than the pod already running. By December 2026 a
  newcomer was given the running break from its very first fetch (a 9-ad pod
  on a large channel held every re-mint dirty for over three minutes), and
  each new session only invites another ad. So a token caught in a midroll is
  now kept and re-checked every poll, like a viewer sitting through the break,
  and offered again the moment its own pod ends - which, pods differing in
  length from token to token, is often well before the native stream's.

**None of that is dependable any more**, which is why the pool is no longer the
first thing a break relies on. Measured on 14 December 2026 over prerolls and
midrolls on three channels: no fresh token was clean on its first fetch, and
warm ones were clean for a quarter of a break at best. `picture-by-picture` minted
the moment an ad appears - how CoolCmd's Alternate Player covers a break - was
stitched every time as well; what it has going for it is a shorter preroll
(about 12s against 57s). So the channel's own in-progress recording, which no
ad is ever stitched into, now comes ahead of everything but a token that is
clean at the same picture - see services.recording. The pool is what is left
for channels that have no recording to use.

**The TV apps' streams** (`twitch_playback.TV_SOURCES`) are the exception, and
lead the pool. On 28 December 2026 a channel gave every web, android, iOS and
PS5 token the same preroll from its very first fetch, while `ps4` and `tvos`
tokens minted in the same second were clean. VideoAdBlockForTwitch, which found
them, reports that Twitch starts every new session with an ad once an address
has opened too many, and that the TV apps' are not counted. So `ps5` and
`embed`, never cleaner than the types that remain, gave up their places: the
pool opens no more sessions than it did.

That holds for prerolls. The first midroll met with them was stitched into both
within seconds, like the rest. For a midroll on a channel with no recording
there is one thing left, which is services.reopened.

That leaves the stream's very opening, where no token is through its preroll
yet: every token was minted at the same moment and is stitched at the same
moment. A fresh token used to have a clean opening of 5-9s before its preroll
was stitched in, and a **scout** is a token minted only for that opening -
fetched straight away, offered while it is clean, discarded the moment it is
not. Scouts are only sent in a session's opening minute, never for a midroll
(a newcomer joins the running break), and stop after a few in a row come back
already stitched: if Twitch has closed that gap, asking again changes nothing.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field

from app.crypto import random_device_id
from app.logging_conf import get_logger
from app.services import hls, recording, reopened, twitch_playback

log = get_logger(__name__)

# The player types kept warm, in order of preference between otherwise equal
# tokens. Everything but the preview tiers carries the whole rendition ladder,
# so it can cover a break at the picture already playing; `autoplay` and
# `picture-by-picture` are capped at 360p - a smaller clean picture still beats
# black. The TV apps' streams come first: see the module docstring.
BACKUP_PLAYER_TYPES = (
    "ps4",
    "tvos",
    "popout",
    "ios",
    "autoplay",
    "picture-by-picture",
)

# Types that only ever offer preview-tier renditions.
LOW_QUALITY_PLAYER_TYPES = frozenset({"autoplay", "picture-by-picture"})

# How long a low-quality backup has to have carried a break before the session
# swaps it for a full-quality token that has become clean, and how many times
# one break may do that. Each swap is a seam and a resolution change.
BRIDGE_HOLD_SECONDS = 6.0
MAX_BRIDGE_UPGRADES = 2

# Bound on one refresh of the pool - minting missing tokens and fetching every
# warm one - so a slow Twitch response can never wedge the session's search
# slot. Comfortably inside a poll interval.
SEARCH_DEADLINE_SECONDS = 5.0

# How long a player type waits before being minted again after its token could
# not be minted or went dead.
COOLDOWNS = {
    "ad-marked": 10.0,
    "stalled": 6.0,
    "not-playable": 2.0,
    "error": 1.5,
}

# A token is trusted to have had its preroll once it has been seen carrying an
# ad and come back, or once it has been warm this long without one - prerolls
# were measured arriving within ~5s of the first fetch, so a token clean for
# this long was simply not given one.
SEASON_SECONDS = 30.0

# How long a seasoned token must have been carrying content since its last ad
# for a new one to count as a midroll rather than the next pod of the preroll it
# was already playing out. Prerolls arrive as one or two pods seconds apart; a
# midroll comes after minutes of content.
MIDROLL_GAP_SECONDS = 20.0

# Scouts (see the module docstring). Only the full-ladder types, so a scout
# covers at the picture already playing.
SCOUT_PLAYER_TYPES = ("ps4", "tvos")
# Minimum time between scout mints. A scout is clean for 5-9s, so one every few
# seconds has the next ready before the one on air is stitched.
SCOUT_INTERVAL_SECONDS = 2.5
# Past this a scout is assumed to be about to be stitched, clean or not.
SCOUT_MAX_AGE_SECONDS = 20.0
# Scouts kept at once, and minted per break: a bound on what one break can cost
# in token requests.
MAX_LIVE_SCOUTS = 2
MAX_SCOUTS_PER_BREAK = 12
# Scouts are only for the opening preroll: past this long into a session the
# pool has had its own prerolls, so a break is a midroll, which a newcomer joins
# rather than escapes.
SCOUT_OPENING_SECONDS = 90.0
# Consecutive scouts stitched on their very first fetch before a break stops
# sending them. The clean opening is what a scout is for; without it each one is
# a token request and nothing more.
SCOUT_GIVE_UP_AFTER = 3

# How long an unexpected failure to look up a recording waits before another
# try - and, while a break has nothing to cover it, how long any does whose
# `retry_after` says the recording may yet appear.
RECORDING_RETRY_SECONDS = 15.0
RECORDING_MAY_APPEAR_SECONDS = 60.0

# Newest segments that must all be live content for a token to be usable. One
# is not enough: a pod is appended at the live edge a segment at a time, and a
# token whose last segment is content but whose next one is an ad is exactly
# the one about to be stitched.
USABLE_TAIL = 2

# Consecutive failed fetches before a warm token is written off and re-minted.
MAX_WARM_FAILURES = 2

# Consecutive clean polls of the native stream before switching back. Matches
# TTV-AB's AD_END_MIN_CLEAN_PLAYLISTS: one clean poll is routinely a gap between
# two pods rather than the end of the break.
MIN_CLEAN_POLLS_TO_RESUME = 3


@dataclass
class BackupCandidate:
    """A usable backup token, and the playlist proving it."""

    player_type: str
    quality: str
    url: str
    playlist: str
    # True when this is a different picture than the session is serving. The
    # session swaps it for a full-quality token as soon as one is usable.
    is_bridge: bool = False
    # When the playlist backing this verdict was fetched (`time.monotonic`).
    found_at: float = field(default_factory=time.monotonic)
    # Whether the token had already had its preroll (see SEASON_SECONDS).
    seasoned: bool = True
    # Costly to check - a whole segment is downloaded, or a token opened - so only
    # checked when no better candidate has passed (see services.recording and
    # services.reopened).
    on_demand: bool = False

    def age(self, now: float) -> float:
        return now - self.found_at


@dataclass
class WarmToken:
    """One long-lived backup token, and what its last fetch said about it."""

    player_type: str
    quality: str
    url: str
    exact: bool
    pixels: int
    is_bridge: bool
    born_at: float
    usable: bool = False
    in_ads: bool = False
    seen_ads: bool = False
    failures: int = 0
    checked_at: float = 0.0
    playlist: str = ""
    # When a fetch last showed this token carrying an ad (`time.monotonic`).
    last_ad_at: float = 0.0
    # Minted under its own device id rather than the install's (scouts).
    new_viewer: bool = False

    def seasoned(self, now: float) -> bool:
        # The TV apps' streams are not opened on a preroll, so there is none to
        # wait out. Scouts are kept only for their opening, whatever they are.
        if self.player_type in twitch_playback.TV_SOURCES and not self.new_viewer:
            return True
        return self._outlasted_preroll(now)

    def _outlasted_preroll(self, now: float) -> bool:
        return self.seen_ads or now - self.born_at >= SEASON_SECONDS

    def is_midroll(self, now: float) -> bool:
        """Would an ad arriving now be a midroll, not part of this token's preroll?"""
        if not self._outlasted_preroll(now):
            return False
        return self.last_ad_at == 0.0 or now - self.last_ad_at >= MIDROLL_GAP_SECONDS

    def snapshot(self, now: float) -> dict:
        return {
            "player_type": self.player_type,
            "quality": self.quality,
            "usable": self.usable,
            "in_ads": self.in_ads,
            "seasoned": self.seasoned(now),
            "new_viewer": self.new_viewer,
            "age_s": round(now - self.born_at, 1),
        }


@dataclass
class BackupState:
    """Per-session bookkeeping for the backup search."""

    active: BackupCandidate | None = None
    cooldowns: dict[str, float] = field(default_factory=dict)
    searching: bool = False
    searches: int = 0
    # The warm pool: one token per player type, kept for the session's life.
    warm: dict[str, WarmToken] = field(default_factory=dict)
    # How many times a token of each type has been caught carrying an ad this
    # session. Ranks tokens that have not proven themselves yet: a type Twitch
    # keeps stitching is the last one to trust with a break.
    stitches: dict[str, int] = field(default_factory=dict)
    # Cost of the last refresh, surfaced in the debug snapshot.
    last_attempt_seconds: float = 0.0
    # When the pool was first filled (`time.monotonic`): scouts belong to the
    # session's opening only.
    opened_at: float | None = None
    # Midrolls caught by warm tokens this session, surfaced for debugging.
    midrolls: int = 0
    # Set by the session while a break is not covered by a seasoned token:
    # the pool then mints scouts (see the module docstring).
    scout_wanted: bool = False
    scouts: list[WarmToken] = field(default_factory=list)
    last_scout_at: float = 0.0
    scouts_this_break: int = 0
    # Scouts in a row this break that were already stitched on their first fetch.
    scouts_stitched_in_a_row: int = 0
    scouts_minted: int = 0
    # The channel's in-progress recording, and when to look for one again after
    # a failure (`time.monotonic`). See services.recording.
    recording: recording.Recording | None = None
    recording_retry_at: float = 0.0
    # The same, for while a break has nothing to cover it.
    recording_urgent_retry_at: float = 0.0
    recording_error: str | None = None

    @property
    def has_recording(self) -> bool:
        return self.recording is not None and self.recording.ready

    @property
    def recording_status(self) -> str:
        """Why a break is, or is not, being covered from the recording."""
        if self.recording is None:
            return self.recording_error or "not looked up"
        if self.recording.ready:
            return "ready"
        if self.recording.failures >= recording.MAX_FAILURES:
            return "found, but it stopped answering"
        return self.recording_error or "found, but not placed on the live timeline yet"

    def back_off_recording(self, seconds: float) -> None:
        """Leave the recording alone for this long, or less if a break needs it.

        Twitch can take half an hour to offer a broadcast's recording, and then
        does so at any moment - the middle of a break included. One that is not
        coming (subscribers only, fragmented MP4) is not asked about sooner.
        """
        now = time.monotonic()
        self.recording_retry_at = now + seconds
        if seconds <= RECORDING_MAY_APPEAR_SECONDS:
            seconds = min(seconds, RECORDING_RETRY_SECONDS)
        self.recording_urgent_retry_at = now + seconds

    def available_types(self, exclude: str | None, now: float) -> list[str]:
        """Player types worth minting, best first, minus the native one."""
        return [
            pt
            for pt in BACKUP_PLAYER_TYPES
            if pt != exclude and self.cooldowns.get(pt, 0.0) <= now
        ]

    def penalise(self, player_type: str, reason: str, now: float) -> None:
        self.cooldowns[player_type] = now + COOLDOWNS.get(reason, COOLDOWNS["error"])
        log.debug(
            "backup player type cooling down",
            player_type=player_type,
            reason=reason,
        )

    def clear(self) -> None:
        self.active = None


def is_playable(playlist: str) -> bool:
    """Does this playlist actually carry media?

    TTV-AB's `_playlistHasMediaSegments`. A token can resolve and a playlist can
    parse while containing nothing to play - switching to that would trade an ad
    for a stall.
    """
    return "#EXTINF" in playlist or "#EXT-X-PART:" in playlist


def is_clean(playlist: str) -> bool:
    """Is this playlist free of ad markers *everywhere*?"""
    return not hls.has_ad_markers(playlist)


def accepts(playlist: str) -> tuple[bool, str]:
    """TTV-AB's promotion policy - playable first, then clean."""
    if not is_playable(playlist):
        return False, "not-playable"
    if not is_clean(playlist):
        return False, "ad-marked"
    return True, "clean-playable"


def judge(playlist: str, url: str) -> tuple[bool, bool]:
    """(usable, carrying ads) for one backup playlist.

    Usable means the live edge is content - the newest USABLE_TAIL segments are
    all programme. An ad further back in the window does not disqualify a
    token: it is a preroll or pod that has already played out, in time the
    session has long since served.
    """
    if not is_playable(playlist):
        return False, False
    parsed = hls.parse_media_playlist(playlist, url, strip_ads=True)
    if not parsed.segments:
        return False, False
    tail = parsed.segments[-USABLE_TAIL:]
    tail_is_content = not any(seg.is_ad for seg in tail)
    return tail_is_content, parsed.ad_segment_count > 0 and not tail_is_content


async def _mint(
    state: BackupState,
    *,
    login: str,
    player_type: str,
    quality: str,
    match: twitch_playback.Variant | None,
    user_token: str | None,
) -> None:
    """Add one player type to the warm pool, as a viewer of its own."""
    now = time.monotonic()
    try:
        master = await twitch_playback.master(
            login,
            player_type,
            user_token=user_token,
            # Never the install's id: that viewer is the one being served the
            # native stream's breaks (see the module docstring).
            device_id=random_device_id(),
            force=True,
        )
    except twitch_playback.PlaybackError as exc:
        state.penalise(player_type, "error", now)
        log.debug(
            "backup token failed", login=login, player_type=player_type, error=str(exc)[:160]
        )
        return

    variant = twitch_playback.pick_variant(master.variants, quality=quality, match=match)
    if variant is None:
        state.penalise(player_type, "not-playable", now)
        return
    exact = bool(match is not None and variant.matches(match))
    state.warm[player_type] = WarmToken(
        player_type=player_type,
        quality=variant.quality,
        url=variant.url,
        exact=exact,
        pixels=variant.pixels,
        # With nothing to match against, a preview tier is still a degraded
        # picture and must be marked so the session trades up from it.
        is_bridge=(not exact) if match is not None else player_type in LOW_QUALITY_PLAYER_TYPES,
        born_at=now,
    )
    log.info(
        "backup token warming up",
        login=login,
        player_type=player_type,
        quality=variant.quality,
        same_picture=exact,
    )


async def _check(state: BackupState, token: WarmToken, fetch, login: str) -> None:
    """Fetch one warm token and record whether it is usable right now."""
    status, playlist = await fetch(token.url)
    now = time.monotonic()
    token.checked_at = now
    if status != 200 or not playlist:
        token.failures += 1
        token.usable = False
        if token.failures >= MAX_WARM_FAILURES and state.warm.get(token.player_type) is token:
            # A dead variant url means the token expired, not that the type is
            # bad: drop it (and the cached master) and mint a new one.
            del state.warm[token.player_type]
            twitch_playback.invalidate(login, token.player_type)
            state.penalise(token.player_type, "error", now)
            log.info("backup token expired; re-minting", login=login, player_type=token.player_type)
        return
    token.failures = 0
    token.playlist = playlist
    usable, in_ads = judge(playlist, token.url)
    if in_ads and not token.in_ads:
        state.stitches[token.player_type] = state.stitches.get(token.player_type, 0) + 1
        midroll = token.is_midroll(now)
        log.info(
            "backup token is carrying an ad",
            login=login,
            player_type=token.player_type,
            age=round(now - token.born_at, 1),
            midroll=midroll,
        )
        if midroll:
            # Kept, not replaced: a new viewer joins the running break, and its
            # own pod may well end before the native stream's (see the module
            # docstring). Every poll re-checks it.
            state.midrolls += 1
    elif token.in_ads and not in_ads and usable:
        log.info(
            "backup token is clean again",
            login=login,
            player_type=token.player_type,
            age=round(now - token.born_at, 1),
            ad_seconds=round(now - token.last_ad_at, 1) if token.last_ad_at else None,
        )
    if in_ads:
        token.last_ad_at = now
    token.in_ads = in_ads
    token.seen_ads = token.seen_ads or in_ads
    token.usable = usable


def _scout_type(state: BackupState, native_player_type: str | None) -> str | None:
    types = [pt for pt in SCOUT_PLAYER_TYPES if pt != native_player_type]
    if not types:
        return None
    return types[state.scouts_minted % len(types)]


async def _send_scout(
    state: BackupState,
    *,
    login: str,
    player_type: str,
    quality: str,
    match: twitch_playback.Variant | None,
    user_token: str | None,
    fetch,
) -> None:
    """Mint a scout and fetch it at once: its clean opening is all it is for."""
    now = time.monotonic()
    state.last_scout_at = now
    state.scouts_this_break += 1
    state.scouts_minted += 1
    try:
        # Not through `twitch_playback.master`: a scout must not replace the
        # cached master the rest of the app resolves from.
        master = await twitch_playback.fetch_master(
            login, player_type, user_token=user_token, device_id=random_device_id()
        )
    except twitch_playback.PlaybackError as exc:
        log.debug("scout token failed", login=login, player_type=player_type, error=str(exc)[:160])
        return
    variant = twitch_playback.pick_variant(master.variants, quality=quality, match=match)
    if variant is None:
        return
    exact = bool(match is not None and variant.matches(match))
    scout = WarmToken(
        player_type=player_type,
        quality=variant.quality,
        url=variant.url,
        exact=exact,
        pixels=variant.pixels,
        is_bridge=(not exact) if match is not None else False,
        born_at=now,
        new_viewer=True,
    )
    status, playlist = await fetch(scout.url)
    scout.checked_at = time.monotonic()
    if status != 200 or not playlist:
        return
    usable, in_ads = judge(playlist, scout.url)
    if not usable or in_ads:
        state.scouts_stitched_in_a_row += 1
        log.info(
            "scout token was stitched before it could be used",
            login=login,
            player_type=player_type,
            in_a_row=state.scouts_stitched_in_a_row,
        )
        if state.scouts_stitched_in_a_row == SCOUT_GIVE_UP_AFTER:
            log.info("no clean opening on fresh tokens; no more scouts this break", login=login)
        return
    state.scouts_stitched_in_a_row = 0
    scout.playlist = playlist
    scout.usable = True
    state.scouts.append(scout)
    log.info(
        "scout token covering the break",
        login=login,
        player_type=player_type,
        quality=variant.quality,
        same_picture=exact,
        scouts_this_break=state.scouts_this_break,
    )


async def _check_scout(state: BackupState, scout: WarmToken, fetch) -> None:
    """Re-fetch a scout; it is dropped, never kept, once its opening is over."""
    status, playlist = await fetch(scout.url)
    now = time.monotonic()
    scout.checked_at = now
    usable, in_ads = (False, False)
    if status == 200 and playlist:
        usable, in_ads = judge(playlist, scout.url)
    if usable and not in_ads and now - scout.born_at < SCOUT_MAX_AGE_SECONDS:
        scout.playlist = playlist
        return
    scout.usable = False
    if scout in state.scouts:
        state.scouts.remove(scout)


def _wants_new_scout(state: BackupState, now: float, active_url: str | None) -> bool:
    if not state.scout_wanted:
        return False
    # The opening preroll only: past it a break is a midroll (see the docstring).
    if state.opened_at is None or now - state.opened_at > SCOUT_OPENING_SECONDS:
        return False
    if state.scouts_stitched_in_a_row >= SCOUT_GIVE_UP_AFTER:
        return False
    if state.scouts_this_break >= MAX_SCOUTS_PER_BREAK:
        return False
    if len(state.scouts) >= MAX_LIVE_SCOUTS:
        return False
    if now - state.last_scout_at < SCOUT_INTERVAL_SECONDS:
        return False
    # A seasoned token ready to take over needs no scout.
    if any(
        t.usable and t.seasoned(now) and t.url != active_url for t in state.warm.values()
    ):
        return False
    # One clean scout in reserve is enough; the one on air will be stitched soon.
    reserve = [s for s in state.scouts if s.usable and s.url != active_url]
    return not reserve


async def _refresh_recording(
    state: BackupState,
    *,
    login: str,
    quality: str,
    match: twitch_playback.Variant | None,
    native_url: str | None,
    user_token: str | None,
    fetch,
) -> None:
    """Know where the channel's recording is before a break needs it.

    A few small requests once per broadcast. Nothing of the recording itself is
    downloaded until a break is actually covered from it.
    """
    found = state.recording
    if found is not None and found.failures >= recording.MAX_FAILURES:
        # Ended, or a new broadcast has its own.
        log.info("recording stopped answering; looking it up again", login=login)
        state.recording = found = None
        state.recording_error = "the recording stopped answering"
        state.back_off_recording(RECORDING_RETRY_SECONDS)
    if found is None:
        # Scouts are wanted exactly while a break is not properly covered.
        urgent = state.scout_wanted
        if time.monotonic() < (
            state.recording_urgent_retry_at if urgent else state.recording_retry_at
        ):
            return
        # Set first, so a lookup that dies any other way still backs off.
        state.back_off_recording(RECORDING_RETRY_SECONDS)
        try:
            found = await recording.locate(
                login, quality=quality, match=match, user_token=user_token
            )
        except recording.RecordingUnavailable as exc:
            if str(exc) != state.recording_error:
                log.info("no recording to cover breaks with", login=login, reason=str(exc)[:160])
            state.recording_error = str(exc)
            state.back_off_recording(exc.retry_after)
            return
        state.recording = found
        state.recording_error = None
    elif match is not None:
        found.select(quality=quality, match=match)
    if found.needs_anchor and found.zero_epoch is None and native_url:
        status, playlist = await fetch(native_url)
        if status == 200 and playlist:
            found.zero_epoch = recording.broadcast_zero(playlist, native_url)


async def _keep_recording(state: BackupState, *, login: str, **kwargs) -> None:
    """`_refresh_recording`, with a failure nobody planned for put on record.

    The pool refresh runs everything at once and drops what any part of it
    raises, so one bad token cannot cost the others. For the recording that could
    hide the reason every break on a channel was held.
    """
    try:
        await _refresh_recording(state, login=login, **kwargs)
    except asyncio.CancelledError:
        # The refresh ran out of time, which it logs itself.
        if state.recording is None:
            state.recording_error = "the lookup timed out"
        raise
    except Exception as exc:  # noqa: BLE001 - a failed lookup is just no recording
        reason = f"the lookup failed: {type(exc).__name__}: {str(exc)[:160]}"
        if reason != state.recording_error:
            log.warning("recording lookup failed", login=login, reason=reason)
        state.recording_error = reason
    else:
        if state.has_recording:
            state.recording_error = None


async def find_backup(**kwargs) -> BackupCandidate | None:
    """The single best token usable right now. See `find_backups`."""
    ranked = await find_backups(**kwargs)
    return ranked[0] if ranked else None


async def find_backups(
    *,
    login: str,
    quality: str,
    native_player_type: str | None,
    state: BackupState,
    fetch,
    user_token: str | None = None,
    full_quality_only: bool = False,
    native_url: str | None = None,
    use_recording: bool = False,
    use_reopened: bool = False,
) -> list[BackupCandidate]:
    """Refresh the warm pool and return every token usable right now, best first.

    Called on every poll of a session, which is what keeps the pool warm: each
    token's playlist is fetched as a viewer's would be, so its preroll plays
    out long before a break needs it. Tokens are only minted when a type is
    missing - at the start of a session, or after one expired.

    "Best" means: a token that has already had its preroll over one that has
    not (a fresh token is clean for a few seconds and then stitched), then the
    same picture as the native stream, then the largest picture, then the
    preference order of BACKUP_PLAYER_TYPES. The session's active backup is
    never offered as its own replacement.

    All of them, not just the best, because a channel midroll is stitched into
    every warm token at once: the best-ranked one is routinely the first to go
    dirty at the very poll that needs it, while another - one still in its
    preroll gap, or a new viewer already through its preroll - sits further
    down the list. Offering only the best is what held whole breaks on black
    with a clean token in the pool.

    `use_recording` adds the channel's in-progress recording, ranked behind
    only a seasoned token at the same picture: those cost the viewer no delay,
    but nothing else here is as certain to be free of ads.

    `use_reopened` adds the mobile stream, last of all: it gets through a
    midroll nothing else does, at the price of a token every few seconds. Not
    "seasoned", so a clean low-quality backup is never traded up to it.
    """
    now = time.monotonic()
    state.searches += 1
    if state.opened_at is None:
        state.opened_at = now
    started = now
    # What the session is serving right now, when we resolved it ourselves. A
    # streamlink-resolved url is not in the variant memory, and the pool then
    # simply asks each player type for the session's quality instead.
    match = twitch_playback.variant_for_url(native_url)
    missing = [pt for pt in state.available_types(native_player_type, now) if pt not in state.warm]
    if not state.scout_wanted:
        state.scouts.clear()
        state.scouts_this_break = 0
        state.scouts_stitched_in_a_row = 0
    active_url = state.active.url if state.active is not None else None
    try:
        await asyncio.wait_for(
            asyncio.gather(
                *(
                    _mint(
                        state,
                        login=login,
                        player_type=pt,
                        quality=quality,
                        match=match,
                        user_token=user_token,
                    )
                    for pt in missing
                ),
                *(_check(state, token, fetch, login) for token in list(state.warm.values())),
                *(_check_scout(state, scout, fetch) for scout in list(state.scouts)),
                *(
                    [
                        _keep_recording(
                            state,
                            login=login,
                            quality=quality,
                            match=match,
                            native_url=native_url,
                            user_token=user_token,
                            fetch=fetch,
                        )
                    ]
                    if use_recording
                    else []
                ),
                return_exceptions=True,
            ),
            timeout=SEARCH_DEADLINE_SECONDS,
        )
        # After the pool is judged, so a scout is only sent when the pool has
        # nothing seasoned to offer *this* poll.
        scout_type = _scout_type(state, native_player_type)
        if scout_type is not None and _wants_new_scout(state, time.monotonic(), active_url):
            await asyncio.wait_for(
                _send_scout(
                    state,
                    login=login,
                    player_type=scout_type,
                    quality=quality,
                    match=match,
                    user_token=user_token,
                    fetch=fetch,
                ),
                timeout=SEARCH_DEADLINE_SECONDS,
            )
    except TimeoutError:
        log.info("backup pool refresh exceeded its deadline", login=login)
    finally:
        state.last_attempt_seconds = round(time.monotonic() - started, 3)

    now = time.monotonic()
    usable = [
        token
        for token in [*state.warm.values(), *state.scouts]
        if token.usable
        and token.url != active_url
        and token.player_type != native_player_type
        and not (full_quality_only and token.is_bridge)
    ]

    def rank(token: WarmToken):
        seasoned = token.seasoned(now)
        return (
            not seasoned,
            0 if seasoned else state.stitches.get(token.player_type, 0),
            not token.exact,
            -token.pixels,
            # Among unseasoned tokens the youngest has the most clean time left.
            0.0 if seasoned else -token.born_at,
            BACKUP_PLAYER_TYPES.index(token.player_type),
        )

    ranked = [
        BackupCandidate(
            player_type=token.player_type,
            quality=token.quality,
            url=token.url,
            playlist=token.playlist,
            is_bridge=token.is_bridge,
            found_at=token.checked_at or now,
            seasoned=token.seasoned(now),
        )
        for token in sorted(usable, key=rank)
    ]
    found = state.recording
    if (
        use_recording
        and found is not None
        and found.ready
        and found.url != active_url
        and (found.exact or not full_quality_only)
    ):
        candidate = BackupCandidate(
            player_type=recording.PLAYER_TYPE,
            quality=found.variant.quality,
            url=found.url,
            playlist="",
            is_bridge=not found.exact,
            found_at=now,
            on_demand=True,
        )
        ahead = sum(1 for c in ranked if c.seasoned and not c.is_bridge)
        ranked.insert(ahead, candidate)
    if use_reopened:
        mobile = reopened.source(login, quality=quality, match=match)
        if mobile.url != active_url and mobile.available():
            ranked.append(
                BackupCandidate(
                    player_type=reopened.PLAYER_TYPE,
                    quality=quality,
                    url=mobile.url,
                    playlist="",
                    found_at=now,
                    seasoned=False,
                    on_demand=True,
                )
            )
    return ranked
