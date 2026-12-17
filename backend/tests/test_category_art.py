"""What a live channel's card is made of: its category's box art, and since when."""

from __future__ import annotations

import asyncio
from datetime import datetime

import httpx
import pytest
from httpx import ASGITransport

from app.db import session_scope
from app.models import Channel
from app.services import category_art, images
from app.services.twitch import TwitchClient, TwitchError

SETUP_PAYLOAD = {
    "username": "admin",
    "password": "supersecret123",
    "twitch_client_id": "cid",
    "twitch_client_secret": "csecret",
    "self_base_url": "http://flinchtv:8730",
}


@pytest.fixture
async def client(monkeypatch: pytest.MonkeyPatch):
    from app.db import dispose_engine, init_db
    from app.main import app

    async def fetch(url: str) -> tuple[bytes, str]:
        return url.encode(), "image/jpeg"

    monkeypatch.setattr(images, "_fetch", fetch)
    category_art.reset()
    images.reset()
    await dispose_engine()
    await init_db()
    async with session_scope() as session:
        for uid, game in ((1, "Just Chatting"), (2, "Just Chatting"), (3, None)):
            session.add(
                Channel(
                    id=uid,
                    twitch_login=f"c{uid}",
                    twitch_user_id=str(uid),
                    display_name=f"C{uid}",
                    series_dir=f"C{uid}",
                    is_live=True,
                    live_game=game,
                    live_started_at=datetime(2026, 12, 17, 1, 0),
                )
            )
    async with httpx.AsyncClient(
        transport=ASGITransport(app=app), base_url="http://testserver"
    ) as http:
        assert (await http.post("/api/setup", json=SETUP_PAYLOAD)).status_code == 200
        yield http
    category_art.reset()
    images.reset()
    await dispose_engine()


@pytest.fixture
def helix(monkeypatch: pytest.MonkeyPatch):
    calls: list[str] = []

    async def fake(self, name: str):
        calls.append(name)
        await asyncio.sleep(0)
        return {"id": "509658", "box_art_url": "https://cdn/509658-{width}x{height}.jpg"}

    monkeypatch.setattr(TwitchClient, "get_game", fake)
    return calls


async def test_channels_in_one_category_cost_one_lookup(client, helix):
    both = await asyncio.gather(
        client.get("/api/channels/1/category"), client.get("/api/channels/2/category")
    )
    assert [r.status_code for r in both] == [200, 200]
    assert both[0].content == b"https://cdn/509658-72x96.jpg"
    assert helix == ["Just Chatting"]


async def test_no_category_or_no_picture_is_a_404(client, helix, monkeypatch):
    assert (await client.get("/api/channels/3/category")).status_code == 404
    assert (await client.get("/api/channels/9/category")).status_code == 404
    assert helix == []

    async def unknown(self, name: str):
        return None

    monkeypatch.setattr(TwitchClient, "get_game", unknown)
    assert (await client.get("/api/channels/1/category")).status_code == 404


async def test_twitch_failing_is_not_remembered(client, helix, monkeypatch):
    async def refuse(self, name: str):
        raise TwitchError("no", status=500)

    with monkeypatch.context() as patch:
        patch.setattr(TwitchClient, "get_game", refuse)
        assert (await client.get("/api/channels/1/category")).status_code == 404
    assert (await client.get("/api/channels/1/category")).status_code == 200


async def test_it_needs_the_admin_session(client, helix):
    client.cookies.clear()
    assert (await client.get("/api/channels/1/category")).status_code == 401
    assert helix == []


async def test_times_say_they_are_utc(client):
    channel = (await client.get("/api/channels")).json()[0]
    assert channel["live_started_at"] == "2026-12-17T01:00:00Z"
    assert channel["last_vod_sync_at"] is None
