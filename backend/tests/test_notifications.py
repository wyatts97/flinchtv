"""Go-live push notifications."""

from __future__ import annotations

from app.models import Channel, Settings
from app.services import notifications
from app.services.settings_store import ResolvedSettings


def make_channel(**kwargs) -> Channel:
    defaults = {
        "twitch_login": "adapt",
        "twitch_user_id": "1",
        "display_name": "Adapt",
        "series_dir": "Adapt",
        "is_live": True,
        "live_title": "ALASKA MARATHON",
        "live_game": "Just Chatting",
        "live_viewers": 16840,
    }
    defaults.update(kwargs)
    return Channel(**defaults)


def make_settings(**kwargs) -> ResolvedSettings:
    row = Settings(**kwargs)
    return ResolvedSettings(row=row)


# ------------------------------------------------------------------ templating
def test_templates_are_filled_from_live_state():
    channel = make_channel()
    assert notifications.render("{display_name} is live", channel) == "Adapt is live"
    assert notifications.render("{title} - {game}", channel) == "ALASKA MARATHON - Just Chatting"
    assert notifications.render("{viewers} watching", channel) == "16840 watching"


def test_unknown_placeholders_are_left_alone_rather_than_raising():
    """A typo in a user-supplied template must not silence the notification."""
    channel = make_channel()
    assert notifications.render("{nope} {display_name}", channel) == "{nope} Adapt"


def test_empty_body_falls_back_to_the_game():
    settings = make_settings(notify_body_template="{title}")
    channel = make_channel(live_title=None)
    _title, body = notifications.build_message(settings, channel)
    assert body == "Just Chatting"


def test_empty_title_template_falls_back_to_a_sensible_default():
    settings = make_settings(notify_title_template="")
    _title, _body = notifications.build_message(settings, make_channel())
    assert _title == "Adapt is live"
