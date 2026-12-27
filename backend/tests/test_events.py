"""The live activity feed: one subscriber's trouble must not reach the others."""

from __future__ import annotations

import asyncio
import json

import pytest

from app.services import events


async def test_a_subscriber_that_is_behind_only_loses_its_own_events(monkeypatch: pytest.MonkeyPatch) -> None:
    behind: asyncio.Queue[str] = asyncio.Queue(maxsize=1)
    behind.put_nowait("unread")
    keeping_up: asyncio.Queue[str] = asyncio.Queue(maxsize=1)
    monkeypatch.setattr(events, "_subscribers", {behind, keeping_up})

    await events.publish("recording.started", {"channel": "someone"})

    message = json.loads(keeping_up.get_nowait())
    assert message["type"] == "recording.started"
    assert message["data"] == {"channel": "someone"}
    assert behind.get_nowait() == "unread"
    assert behind.empty()
