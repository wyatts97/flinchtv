"""The box art of the category a channel is streaming.

A live channel comes with its category's name only. Helix knows the picture that
goes with it, and which one that is all but never changes.
"""

from __future__ import annotations

import asyncio
import time

from app.services.settings_store import ResolvedSettings
from app.services.twitch import TwitchClient

# Twice the largest size it is shown at, in the 3:4 every box art has.
SIZE = (72, 96)

FOUND_SECONDS = 7 * 24 * 3600
# Twitch knows no such category: a new one may still get its picture.
MISSING_SECONDS = 3600

_cache: dict[str, tuple[float, str | None]] = {}
_lock = asyncio.Lock()


def reset() -> None:
    _cache.clear()


def _cached(name: str) -> tuple[float, str | None] | None:
    entry = _cache.get(name)
    return entry if entry and entry[0] > time.monotonic() else None


async def url_for(settings: ResolvedSettings, name: str) -> str | None:
    """Where the category's picture is, or None if it has none."""
    if entry := _cached(name):
        return entry[1]
    # A page of cards asks for the same few categories all at once.
    async with _lock:
        if entry := _cached(name):
            return entry[1]
        async with TwitchClient(
            settings.twitch_client_id or "", settings.twitch_client_secret or ""
        ) as twitch:
            game = await twitch.get_game(name)
        template = (game or {}).get("box_art_url") or ""
        url = template.replace("{width}", str(SIZE[0])).replace("{height}", str(SIZE[1])) or None
        _cache[name] = (time.monotonic() + (FOUND_SECONDS if url else MISSING_SECONDS), url)
        return url
