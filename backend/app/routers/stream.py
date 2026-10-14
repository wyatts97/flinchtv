"""`/stream/{login}.ts` - a live channel as one continuous MPEG-TS stream.

The tuner url Jellyfin plays when `live_delivery` is "ts". Two engines sit
behind it, chosen by `ad_free_source`:

* off - full quality, with ad breaks spliced out by the same session engine the
  built-in player uses, written as one continuous stream (services.splice);
* on - streamlink playing Twitch's 360p `picture-by-picture` source as is
  (services.live_stream).

Either way Jellyfin reads one unbroken byte stream, with no playlist for its
ffmpeg to lose its place in.
"""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, HTTPException, Query, Request, status
from fastapi.responses import Response, StreamingResponse

from app.db import get_session_factory
from app.logging_conf import get_logger
from app.routers import hls as hls_router
from app.routers.hls import PlaybackPolicy, _channel_quality
from app.security import check_tuner_token
from app.services import live_stream, resolver, splice, stream_session
from app.services.settings_store import ResolvedSettings, get_settings

log = get_logger(__name__)

router = APIRouter(tags=["stream"])

TS_MEDIA_TYPE = "video/mp2t"
NO_STORE = {"Cache-Control": "no-store, no-cache, must-revalidate", "Pragma": "no-cache"}

# Jellyfin's sessions are keyed apart from the browser's and the legacy HLS
# proxy's, so none of them shares, advances or resets another's sequence space.
SPLICE_VARIANT = "jellyfin-ts"

# The splicer joins three segments behind the live edge, so a break can wait
# this long for a clean copy to cover it from its first segment - the same
# allowance the browser gets, for the same reason (see watch.WEB_HOLD_GRACE_SECONDS).
SPLICE_HOLD_GRACE_SECONDS = 2.5

# A poll that has not finished by now is abandoned and retried, so one slow
# resolve can never stall the stream for longer.
SPLICE_POLL_DEADLINE_SECONDS = 10.0


def _player_type(settings: ResolvedSettings) -> str | None:
    if settings.row.ad_free_source:
        return resolver.AD_FREE_PLAYER_TYPE
    return settings.row.twitch_player_type


def _unavailable(detail: str, retry_after: int) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail=detail,
        headers={"Retry-After": str(retry_after)},
    )


def splice_policy(settings: ResolvedSettings) -> PlaybackPolicy:
    row = settings.row
    return PlaybackPolicy(
        ad_free_source=False,
        strip_ads=row.strip_ads,
        # The splicer fetches every segment itself.
        proxy_segments=False,
        direct_playback=row.direct_playback,
        hold=row.strip_ads,
        ad_spoofing=row.ad_spoofing,
        hold_grace=SPLICE_HOLD_GRACE_SECONDS,
    )


def _same_picture_only(finder):
    """The backup search, restricted to copies at the picture already playing.

    The browser bridges a break with a smaller picture when nothing else is
    clean. Jellyfin's ffmpeg cannot follow a resolution change, so here nothing
    but the same picture is ever offered, and a break with no such copy is held
    on a frozen frame instead.
    """

    async def find(state, quality, full_quality_only=False, native_url=None):
        return await finder(state, quality, True, native_url)

    return find


def make_poll(login: str, quality: str, settings: ResolvedSettings) -> splice.Poll:
    """Advance this channel's Jellyfin session by one poll."""
    policy = splice_policy(settings)
    finder = hls_router._make_backup_finder(login, settings, policy)
    backup = _same_picture_only(finder) if finder is not None else None
    resolve = hls_router._make_resolver(login, quality, settings, policy)
    report_ads = hls_router._make_ad_reporter(settings, policy)

    async def poll():
        try:
            await asyncio.wait_for(
                stream_session.get_playlist(
                    login=login,
                    quality=quality,
                    strip_ads=policy.strip_ads,
                    resolve=resolve,
                    fetch=hls_router._fetch_playlist,
                    variant=SPLICE_VARIANT,
                    backup=backup,
                    report_ads=report_ads,
                    hold_uri=splice.hold_uri if policy.hold else None,
                    hold_grace=policy.hold_grace,
                ),
                timeout=SPLICE_POLL_DEADLINE_SECONDS,
            )
        except HTTPException as exc:
            # The resolver's way of saying the channel is offline.
            if exc.status_code == status.HTTP_503_SERVICE_UNAVAILABLE:
                raise splice.StreamOffline(str(exc.detail)) from exc
            raise
        return stream_session.get(login, quality, SPLICE_VARIANT)

    return poll


@router.api_route("/stream/{login}.ts", methods=["GET", "HEAD"], include_in_schema=False)
async def live_ts(
    login: str,
    request: Request,
    key: str | None = Query(default=None, description="Tuner access token"),
) -> Response:
    # Everything the stream needs from the database is read here, in a session
    # that is closed before the first byte is sent. A request-scoped `get_db`
    # dependency can stay open for the whole life of a StreamingResponse, and a
    # live stream runs for hours: a handful of viewers would hold the SQLite
    # pool and stall every other request in the app.
    async with get_session_factory()() as session:
        await check_tuner_token(session, request, key)
        settings = await get_settings(session)
        quality = await _channel_quality(session, settings, login)

    if request.method == "HEAD":
        # Jellyfin probes with HEAD; answering must not start a stream.
        return Response(status_code=status.HTTP_200_OK, media_type=TS_MEDIA_TYPE, headers=NO_STORE)

    if settings.row.ad_free_source:
        return await _streamlink_stream(login, quality, settings)
    return await _spliced_stream(login, quality, settings)


async def _spliced_stream(login: str, quality: str, settings: ResolvedSettings) -> Response:
    try:
        handle = await splice.open_stream(login, poll=make_poll(login, quality, settings))
    except splice.StreamOffline as exc:
        raise _unavailable(f"{login} is offline", retry_after=60) from exc
    except live_stream.StreamCapacityError as exc:
        log.warning("live stream refused: no free slot", login=login, error=str(exc))
        raise _unavailable(str(exc), retry_after=30) from exc
    except splice.StreamStartError as exc:
        log.warning("spliced stream failed to start", login=login, error=str(exc)[:300])
        raise _unavailable(f"could not start {login}: {exc}", retry_after=5) from exc

    return StreamingResponse(handle.iter_bytes(), media_type=TS_MEDIA_TYPE, headers=NO_STORE)


async def _streamlink_stream(login: str, quality: str, settings: ResolvedSettings) -> Response:
    cmd = resolver.streamlink_stdout_cmd(
        f"https://www.twitch.tv/{login}",
        quality,
        settings.twitch_user_token,
        _player_type(settings),
        settings.twitch_device_id,
    )
    try:
        handle = await live_stream.open_stream(login, cmd)
    except resolver.ChannelOffline as exc:
        raise _unavailable(f"{login} is offline", retry_after=60) from exc
    except live_stream.StreamCapacityError as exc:
        log.warning("live stream refused: no free slot", login=login, error=str(exc))
        raise _unavailable(str(exc), retry_after=30) from exc
    except live_stream.StreamStartError as exc:
        log.warning("live stream failed to start", login=login, error=str(exc)[:300])
        raise _unavailable(f"could not start {login}: {exc}", retry_after=5) from exc

    return StreamingResponse(handle.iter_bytes(), media_type=TS_MEDIA_TYPE, headers=NO_STORE)
