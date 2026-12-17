"""The badge pictures shown beside names in chat.

Chat itself goes straight from Twitch to the browser. A message only names its
badges (`subscriber/12`), and the pictures behind those names come from Helix,
which wants the app's credentials - the one part of chat that has to pass
through here.
"""

from __future__ import annotations

import time

from app.services.settings_store import ResolvedSettings
from app.services.twitch import TwitchClient

# Streamers change their badges a few times a year.
CACHE_SECONDS = 6 * 3600

_GLOBAL = ""
_cache: dict[str, tuple[float, dict[str, dict[str, str]]]] = {}


def reset() -> None:
    _cache.clear()


def _index(sets: list[dict]) -> dict[str, dict[str, str]]:
    """Keyed the way a chat message names them."""
    return {
        f"{badge_set['set_id']}/{version['id']}": {
            "title": version.get("title") or badge_set["set_id"],
            "url": version["image_url_2x"],
        }
        for badge_set in sets
        for version in badge_set.get("versions", [])
        if version.get("image_url_2x")
    }


async def for_channel(settings: ResolvedSettings, user_id: str) -> dict[str, dict[str, str]]:
    """Twitch's own badges, with the channel's replacing those they override."""
    now = time.monotonic()
    missing = [
        key for key in (_GLOBAL, user_id) if key not in _cache or _cache[key][0] <= now
    ]
    if missing:
        async with TwitchClient(
            settings.twitch_client_id or "", settings.twitch_client_secret or ""
        ) as twitch:
            for key in missing:
                badges = _index(await twitch.get_chat_badges(key or None))
                _cache[key] = (now + CACHE_SECONDS, badges)
    return _cache[_GLOBAL][1] | _cache[user_id][1]
