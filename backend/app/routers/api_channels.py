from __future__ import annotations

import asyncio
from typing import Annotated

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.config import get_config
from app.db import get_db
from app.logging_conf import get_logger
from app.models import Channel, EventLog, EventSubSubscription, StreamSession, Vod, VodMode
from app.schemas import ChannelCreate, ChannelOut, ChannelUpdate, VodOut
from app.security import AdminUser
from app.services import category_art, images, library, tuner, vods
from app.services import channels as channel_service
from app.services.channels import ChannelError
from app.services.settings_store import ResolvedSettings, get_settings
from app.services.twitch import TwitchError
from app.util import sanitize_filename, thumbnail_at, twitch_thumbnail, utcnow
from app.worker.queue import enqueue

log = get_logger(__name__)

router = APIRouter(prefix="/api/channels", tags=["channels"])

NO_VODS = {"total": 0, "archived_bytes": 0}
# Widths a live preview is offered in. The dashboard's tiles are a fraction of
# the size of the full picture, and so is what they need to download.
PREVIEW_WIDTHS = (320, 640, 1280)


def _to_out(channel: Channel, settings: ResolvedSettings, counts: dict[str, int]) -> ChannelOut:
    cfg = get_config()
    return ChannelOut.build(
        channel,
        # The same url the M3U gives Jellyfin, so the dashboard never shows a
        # path that Jellyfin is not actually playing.
        stream_url=tuner.stream_url(
            settings.self_base_url,
            channel,
            settings.row.tuner_token,
            settings.row.live_delivery,
        ),
        library_path=str(library.series_path(cfg.media_root, channel)),
        vod_counts=counts,
    )


async def _counts(session: AsyncSession, channel_id: int) -> dict[str, int]:
    counts = await vods.counts_by_channel(session, channel_id)
    return counts.get(channel_id, NO_VODS)


@router.get("", response_model=list[ChannelOut])
async def list_channels(
    _user: AdminUser, session: Annotated[AsyncSession, Depends(get_db)]
) -> list[ChannelOut]:
    settings = await get_settings(session)
    rows = await channel_service.list_channels(session)
    counts = await vods.counts_by_channel(session)
    return [_to_out(c, settings, counts.get(c.id or 0, NO_VODS)) for c in rows]


@router.post("", response_model=ChannelOut, status_code=201)
async def create_channel(
    payload: ChannelCreate,
    _user: AdminUser,
    session: Annotated[AsyncSession, Depends(get_db)],
) -> ChannelOut:
    settings = await get_settings(session)
    overrides = payload.model_dump(exclude={"channel"}, exclude_unset=True)
    try:
        channel = await channel_service.add_channel(
            session, settings, payload.channel, overrides=overrides
        )
    except ChannelError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    await enqueue("sync_vods", channel.id, job_id=f"sync_vods:{channel.id}:new")
    if settings.row.eventsub_enabled:
        await enqueue("reconcile_eventsub", job_id="reconcile_eventsub")
    return _to_out(channel, settings, await _counts(session, channel.id or 0))


@router.get("/{channel_id}", response_model=ChannelOut)
async def read_channel(
    channel_id: int,
    _user: AdminUser,
    session: Annotated[AsyncSession, Depends(get_db)],
) -> ChannelOut:
    channel = await channel_service.get_channel(session, channel_id)
    if channel is None:
        raise HTTPException(status_code=404, detail="Channel not found")
    settings = await get_settings(session)
    return _to_out(channel, settings, await _counts(session, channel_id))


@router.patch("/{channel_id}", response_model=ChannelOut)
async def update_channel(
    channel_id: int,
    payload: ChannelUpdate,
    _user: AdminUser,
    session: Annotated[AsyncSession, Depends(get_db)],
) -> ChannelOut:
    channel = await channel_service.get_channel(session, channel_id)
    if channel is None:
        raise HTTPException(status_code=404, detail="Channel not found")

    values = payload.model_dump(exclude_unset=True)
    previous_dir = channel.series_dir
    previous_mode = channel.vod_mode
    previous_enabled = channel.enabled

    for key, value in values.items():
        setattr(channel, key, value)
    channel.updated_at = utcnow()
    session.add(channel)
    await session.commit()
    await session.refresh(channel)

    cfg = get_config()
    if previous_dir != channel.series_dir:
        # Move, never delete - the folder may hold gigabytes of archived VODs.
        moved = library.rename_series(cfg.media_root, previous_dir, channel.series_dir)
        if moved is not None:
            old_root = str(
                cfg.media_root / sanitize_filename(previous_dir, fallback=channel.twitch_login)
            )
            for row in await vods.channel_vods(session, channel_id):
                if row.file_path and row.file_path.startswith(old_root):
                    row.file_path = str(moved) + row.file_path[len(old_root):]
                    session.add(row)
            await session.commit()

    settings = await get_settings(session)
    if channel.vod_mode is not previous_mode or channel.enabled != previous_enabled:
        await enqueue("sync_vods", channel_id, job_id=f"sync_vods:{channel_id}:mode")
    await enqueue("publish_channel", channel_id, job_id=f"publish:{channel_id}")
    if settings.row.eventsub_enabled and channel.enabled != previous_enabled:
        await enqueue("reconcile_eventsub", job_id="reconcile_eventsub")

    return _to_out(channel, settings, await _counts(session, channel_id))


@router.delete("/{channel_id}", status_code=204, response_class=Response)
async def delete_channel(
    channel_id: int,
    _user: AdminUser,
    session: Annotated[AsyncSession, Depends(get_db)],
    delete_files: Annotated[bool, Query(description="Also delete the library folder")] = True,
) -> Response:
    channel = await channel_service.get_channel(session, channel_id)
    if channel is None:
        raise HTTPException(status_code=404, detail="Channel not found")

    settings = await get_settings(session)
    login = channel.twitch_login
    display = channel.display_name

    if delete_files:
        # Possibly hundreds of gigabytes of files, on a slow disk.
        await asyncio.to_thread(library.remove_series, get_config().media_root, channel)

    # Every table that references channel.id must be cleared first, or SQLite's
    # foreign key enforcement rejects the delete.
    for row in await vods.channel_vods(session, channel_id):
        await session.delete(row)
    for table in (StreamSession, EventSubSubscription):
        rows = (await session.exec(select(table).where(table.channel_id == channel_id))).all()
        for row in rows:
            await session.delete(row)
    await session.delete(channel)
    session.add(EventLog(category="channel", message=f"Removed channel {display} ({login})"))
    await session.commit()

    if settings.row.eventsub_enabled:
        await enqueue("reconcile_eventsub", job_id="reconcile_eventsub")


@router.post("/{channel_id}/sync")
async def sync_channel(
    channel_id: int,
    _user: AdminUser,
    session: Annotated[AsyncSession, Depends(get_db)],
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
) -> dict:
    channel = await channel_service.get_channel(session, channel_id)
    if channel is None:
        raise HTTPException(status_code=404, detail="Channel not found")
    job_id = await enqueue(
        "sync_vods", channel_id, limit, job_id=f"sync_vods:{channel_id}:manual"
    )
    return {"queued": job_id is not None, "limit": limit}


@router.post("/{channel_id}/publish")
async def publish_channel(
    channel_id: int,
    _user: AdminUser,
    session: Annotated[AsyncSession, Depends(get_db)],
) -> dict:
    channel = await channel_service.get_channel(session, channel_id)
    if channel is None:
        raise HTTPException(status_code=404, detail="Channel not found")
    job_id = await enqueue("publish_channel", channel_id, job_id=f"publish:{channel_id}")
    return {"queued": job_id is not None}


@router.get("/{channel_id}/vods", response_model=list[VodOut])
async def channel_vods(
    channel_id: int,
    _user: AdminUser,
    session: Annotated[AsyncSession, Depends(get_db)],
) -> list[VodOut]:
    channel = await channel_service.get_channel(session, channel_id)
    if channel is None:
        raise HTTPException(status_code=404, detail="Channel not found")
    rows: list[Vod] = await vods.channel_vods(session, channel_id)
    return [VodOut.build(row, channel_login=channel.twitch_login) for row in rows]


@router.get("/{channel_id}/preview")
async def preview_paths(
    channel_id: int,
    _user: AdminUser,
    session: Annotated[AsyncSession, Depends(get_db)],
) -> dict:
    """Show exactly what this channel will look like on disk."""
    channel = await channel_service.get_channel(session, channel_id)
    if channel is None:
        raise HTTPException(status_code=404, detail="Channel not found")
    cfg = get_config()
    settings = await get_settings(session)
    rows = await vods.channel_vods(session, channel_id)
    sample = rows[0] if rows else None
    extension = ".mp4" if channel.vod_mode is VodMode.archive else ".strm"
    return {
        "series_path": str(library.series_path(cfg.media_root, channel)),
        "season_path": str(
            library.season_path(cfg.media_root, channel, sample.season if sample else 2026)
        ),
        "episode_file": (
            str(library.episode_path(cfg.media_root, channel, sample, extension))
            if sample
            else None
        ),
        "strm_contents": (
            library.build_strm_content(settings.self_base_url, sample, settings.row.tuner_token)
            if sample
            else None
        ),
    }


@router.get("/{channel_id}/thumbnail", response_class=Response)
async def channel_thumbnail(
    channel_id: int,
    request: Request,
    session: Annotated[AsyncSession, Depends(get_db)],
    w: Annotated[int, Query(ge=1, description="Width it will be shown at")] = PREVIEW_WIDTHS[-1],
) -> Response:
    """Live preview for a channel, falling back to the avatar.

    Cached server-side, so a dashboard full of cards costs Twitch one fetch per
    channel per minute rather than one per render. There is deliberately no rate
    limit: the old 60/minute cap was reached by a single dashboard refresh with a
    handful of channels, and the 429s rendered as broken images.
    """
    channel = await channel_service.get_channel(session, channel_id)
    if channel is None:
        raise HTTPException(status_code=404, detail="Channel not found")

    # Re-normalise on read: rows written before the placeholder fix still hold a
    # literal `-{width}x{height}.jpg`, and this repairs them transparently.
    width = next((size for size in PREVIEW_WIDTHS if size >= w), PREVIEW_WIDTHS[-1])
    url = thumbnail_at(twitch_thumbnail(channel.live_thumbnail_url), width)
    # Twitch may take seconds to answer. Give the database connection back
    # first: a page of previews could otherwise hold every one there is.
    await session.close()
    entry = await images.get_image(f"preview:{channel_id}:{width}", url, ttl=images.PREVIEW_TTL)

    if entry is None and channel.avatar_url:
        entry = await images.get_image(
            f"avatar:{channel_id}", channel.avatar_url, ttl=images.AVATAR_TTL
        )

    if entry is None:
        content, media_type = images.placeholder_preview(channel.display_name)
        return Response(content, media_type=media_type, headers={"Cache-Control": "max-age=30"})

    return entry.response(request, max_age=30)


@router.get("/{channel_id}/category", response_class=Response)
async def channel_category(
    channel_id: int,
    request: Request,
    _user: AdminUser,
    session: Annotated[AsyncSession, Depends(get_db)],
) -> Response:
    """Box art of what the channel is streaming. A 404 where there is none.

    No placeholder: the page shows the category's name either way.
    """
    channel = await channel_service.get_channel(session, channel_id)
    settings = await get_settings(session)
    await session.close()
    url = None
    if channel is not None and channel.live_game and settings.twitch_configured:
        try:
            url = await category_art.url_for(settings, channel.live_game)
        except (TwitchError, httpx.HTTPError) as exc:
            log.warning("could not look up a category", name=channel.live_game, error=str(exc))
    entry = await images.get_image(f"category:{url}", url, ttl=images.CATEGORY_TTL)
    if entry is None:
        raise HTTPException(status_code=404, detail="No picture for this category")
    # The page puts the category's name in the url, so a new one is a new url.
    return entry.response(request, max_age=24 * 3600)


@router.get("/{channel_id}/avatar", response_class=Response)
async def channel_avatar(
    channel_id: int,
    request: Request,
    session: Annotated[AsyncSession, Depends(get_db)],
) -> Response:
    """Streamer avatar, cached server-side.

    On failure this serves a visible initial-letter placeholder rather than the
    1x1 transparent PNG it used to: an invisible "success" is what made broken
    avatars look like a frontend bug and kept them out of the logs.
    """
    channel = await channel_service.get_channel(session, channel_id)
    if channel is None:
        raise HTTPException(status_code=404, detail="Channel not found")

    await session.close()
    entry = await images.get_image(
        f"avatar:{channel_id}", channel.avatar_url, ttl=images.AVATAR_TTL
    )
    if entry is None:
        content, media_type = images.placeholder_avatar(channel.display_name)
        return Response(content, media_type=media_type, headers={"Cache-Control": "max-age=60"})

    return entry.response(request, max_age=300)
