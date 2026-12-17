"""Sending chat as the Twitch account a device has connected."""

from __future__ import annotations

import json
from datetime import timedelta
from urllib.parse import parse_qs

import httpx
import pytest
from httpx import ASGITransport
from sqlmodel import select

from app.db import session_scope
from app.models import Channel, ChatAccount
from app.services import chat_accounts
from app.services.settings_store import get_settings
from app.util import utcnow

SETUP_PAYLOAD = {
    "username": "admin",
    "password": "supersecret123",
    "twitch_client_id": "cid",
    "twitch_client_secret": "csecret",
    "self_base_url": "http://flinchtv:8730",
}


class FakeTwitch:
    """Twitch's sign-in and chat endpoints, with one approval to give."""

    def __init__(self) -> None:
        self.approved = False
        self.valid = {"access-1"}
        self.renewals = 0
        self.refresh_error: tuple[int, str] | None = None
        self.messages: list[dict] = []
        self.result: httpx.Response | None = None
        self.revoked: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
        if path == "/oauth2/device":
            assert form == {"client_id": "cid", "scopes": "user:write:chat"}
            return httpx.Response(
                200,
                json={
                    "device_code": "dev",
                    "user_code": "ABCDEFGH",
                    "verification_uri": "https://www.twitch.tv/activate?device-code=ABCDEFGH",
                    "expires_in": 1800,
                    "interval": 5,
                },
            )
        if path == "/oauth2/token" and form["grant_type"] == "refresh_token":
            if self.refresh_error:
                status, message = self.refresh_error
                return httpx.Response(status, json={"status": status, "message": message})
            assert form["client_secret"] == "csecret"
            assert form["refresh_token"] == f"refresh-{self.renewals + 1}"
            self.renewals += 1
            self.valid = {f"access-{self.renewals + 1}"}
            return self._tokens()
        if path == "/oauth2/token":
            if not self.approved:
                return httpx.Response(400, json={"status": 400, "message": "authorization_pending"})
            return self._tokens()
        if path == "/oauth2/validate":
            token = request.headers["authorization"].removeprefix("OAuth ")
            if token not in self.valid:
                return httpx.Response(401, json={"status": 401, "message": "invalid access token"})
            return httpx.Response(
                200, json={"user_id": "42", "login": "viewer", "scopes": ["user:write:chat"]}
            )
        if path == "/oauth2/revoke":
            self.revoked.append(form["token"])
            return httpx.Response(200)
        if path == "/helix/chat/messages":
            token = request.headers["authorization"].removeprefix("Bearer ")
            if token not in self.valid:
                return httpx.Response(401, json={"status": 401, "message": "Invalid OAuth token"})
            assert request.headers["client-id"] == "cid"
            self.messages.append(json.loads(request.content))
            return self.result or httpx.Response(
                200, json={"data": [{"message_id": "m", "is_sent": True, "drop_reason": None}]}
            )
        raise AssertionError(f"unexpected call to {request.url}")

    def _tokens(self) -> httpx.Response:
        n = self.renewals + 1
        return httpx.Response(
            200, json={"access_token": f"access-{n}", "refresh_token": f"refresh-{n}"}
        )


@pytest.fixture
async def twitch(monkeypatch: pytest.MonkeyPatch):
    fake = FakeTwitch()
    async with httpx.AsyncClient(transport=httpx.MockTransport(fake)) as http:
        monkeypatch.setattr(chat_accounts, "get_client", lambda: http)
        monkeypatch.setattr(chat_accounts, "MIN_GAP", 0.0)
        chat_accounts.reset()
        yield fake
        chat_accounts.reset()


@pytest.fixture
async def client(twitch):
    from app.db import dispose_engine, init_db
    from app.main import app

    await dispose_engine()
    await init_db()
    async with session_scope() as session:
        session.add(
            Channel(twitch_login="adapt", twitch_user_id="1", display_name="Adapt", series_dir="A")
        )
    async with httpx.AsyncClient(
        transport=ASGITransport(app=app), base_url="http://testserver"
    ) as http:
        assert (await http.post("/api/setup", json=SETUP_PAYLOAD)).status_code == 200
        yield http
    await dispose_engine()


async def poll(client: httpx.AsyncClient) -> str:
    for pending in chat_accounts._pending.values():
        pending.next_poll = 0
    return (await client.post("/api/chat/connect/poll")).json()["status"]


async def connect(client: httpx.AsyncClient, twitch: FakeTwitch) -> None:
    twitch.approved = True
    assert (await client.post("/api/chat/connect")).status_code == 200
    assert await poll(client) == "connected"


async def say(client: httpx.AsyncClient, text: str, **extra) -> httpx.Response:
    return await client.post("/api/chat/messages", json={"channel": "adapt", "text": text, **extra})


async def rows() -> list[ChatAccount]:
    async with session_scope() as session:
        return list((await session.exec(select(ChatAccount))).all())


async def test_a_device_connects_by_approving_a_code_on_twitch(client, twitch):
    assert (await client.get("/api/chat/account")).json() == {"available": True, "login": None}

    code = (await client.post("/api/chat/connect")).json()
    assert code["user_code"] == "ABCDEFGH"
    assert code["verification_uri"].startswith("https://www.twitch.tv/activate")
    assert "device_code" not in code  # what the tokens are collected with stays here
    assert await poll(client) == "pending"

    twitch.approved = True
    assert await poll(client) == "connected"
    assert (await client.get("/api/chat/account")).json()["login"] == "viewer"
    # Asked again because the answer got lost on the way.
    assert await poll(client) == "connected"
    await client.delete("/api/chat/account")
    assert await poll(client) == "expired"


async def test_polling_faster_than_twitch_allows_does_not_reach_it(client, twitch):
    await client.post("/api/chat/connect")
    twitch.approved = True
    response = await client.post("/api/chat/connect/poll")
    assert response.json() == {"status": "pending"}


async def test_tokens_and_the_devices_key_are_not_stored_readable(client, twitch):
    await connect(client, twitch)
    [row] = await rows()
    key = client.cookies[chat_accounts.DEVICE_COOKIE]
    assert "access-1" not in row.access_token_enc
    assert "refresh-1" not in row.refresh_token_enc
    assert key not in row.device_hash


async def test_the_cookie_is_out_of_reach_of_scripts_and_other_sites(client, twitch):
    header = (await client.post("/api/chat/connect")).headers["set-cookie"].lower()
    assert "httponly" in header
    assert "samesite=strict" in header
    assert "path=/api/chat" in header


async def test_a_message_is_sent_as_the_connected_account(client, twitch):
    await connect(client, twitch)
    response = await say(client, " hello\nthere ", reply_to="parent")
    assert response.json() == {"sent": True, "reason": None}
    assert twitch.messages == [
        {
            "broadcaster_id": "1",
            "sender_id": "42",
            "message": "hello there",
            "reply_parent_message_id": "parent",
        }
    ]


async def test_another_device_on_the_same_login_cannot_use_the_account(client, twitch):
    await connect(client, twitch)
    client.cookies.delete(chat_accounts.DEVICE_COOKIE)
    assert (await client.get("/api/chat/account")).json()["login"] is None
    assert (await say(client, "not me")).status_code == 409
    assert twitch.messages == []


async def test_everything_needs_the_admin_session(client, twitch):
    await connect(client, twitch)
    client.cookies.delete("flinchtv_session")
    assert (await client.get("/api/chat/account")).status_code == 401
    assert (await client.post("/api/chat/connect")).status_code == 401
    assert (await client.post("/api/chat/connect/poll")).status_code == 401
    assert (await client.delete("/api/chat/account")).status_code == 401
    assert (await say(client, "hi")).status_code == 401
    assert twitch.messages == []


async def test_an_expired_token_is_renewed_and_the_message_still_goes(client, twitch):
    await connect(client, twitch)
    twitch.valid = set()
    assert (await say(client, "first")).json()["sent"] is True
    twitch.valid = set()
    assert (await say(client, "second")).json()["sent"] is True
    # The second renewal used the token the first one handed out.
    assert twitch.renewals == 2
    assert [m["message"] for m in twitch.messages] == ["first", "second"]


async def test_an_account_disconnected_on_twitch_is_forgotten(client, twitch):
    await connect(client, twitch)
    twitch.valid = set()
    twitch.refresh_error = (400, "Invalid refresh token")
    assert (await say(client, "hi")).status_code == 409
    assert await rows() == []


async def test_wrong_app_credentials_do_not_drop_accounts(client, twitch):
    await connect(client, twitch)
    twitch.valid = set()
    twitch.refresh_error = (403, "invalid client secret")
    assert (await say(client, "hi")).status_code == 502
    twitch.refresh_error = (400, "invalid client")
    assert (await say(client, "hi")).status_code == 502
    assert len(await rows()) == 1


async def test_a_dropped_message_says_why(client, twitch):
    await connect(client, twitch)
    for code, words, expected in (
        ("followers_only_mode", "x", "Only followers"),
        ("something_new", "Twitch's own words", "Twitch's own words"),
    ):
        reason = {"code": code, "message": words}
        twitch.result = httpx.Response(
            200, json={"data": [{"message_id": "", "is_sent": False, "drop_reason": reason}]}
        )
        body = (await say(client, "hi")).json()
        assert body["sent"] is False
        assert body["reason"].startswith(expected)
    twitch.result = httpx.Response(403, json={"message": "no"})
    assert (await say(client, "hi")).json()["sent"] is False


async def test_commands_are_never_posted_as_messages(client, twitch):
    await connect(client, twitch)
    assert (await say(client, "/w friend a secret")).json()["sent"] is False
    assert twitch.messages == []
    assert (await say(client, "/me waves")).json()["sent"] is True


async def test_sending_stops_short_of_twitchs_limit(client, twitch):
    await connect(client, twitch)
    for i in range(chat_accounts.RATE_MESSAGES):
        assert (await say(client, f"message {i}")).json()["sent"] is True
    assert (await say(client, "one more")).json()["sent"] is False
    assert len(twitch.messages) == chat_accounts.RATE_MESSAGES


async def test_messages_are_checked_before_twitch_sees_them(client, twitch):
    await connect(client, twitch)
    assert (await say(client, "x" * 501)).status_code == 422
    assert (await say(client, " \n ")).status_code == 422
    response = await client.post("/api/chat/messages", json={"channel": "nobody", "text": "hi"})
    assert response.status_code == 404
    assert twitch.messages == []


async def test_disconnecting_forgets_and_revokes(client, twitch):
    await connect(client, twitch)
    assert (await client.delete("/api/chat/account")).status_code == 204
    assert await rows() == []
    assert twitch.revoked == ["access-1"]
    assert (await client.get("/api/chat/account")).json()["login"] is None


async def test_the_hourly_check_renews_drops_and_clears_out(client, twitch):
    async def check() -> int:
        async with session_scope() as session:
            settings = await get_settings(session)
        return await chat_accounts.check_all(settings)

    await connect(client, twitch)
    assert await check() == 1
    assert twitch.renewals == 0

    twitch.valid = set()
    assert await check() == 1
    assert twitch.renewals == 1

    twitch.valid = set()
    twitch.refresh_error = (500, "")
    assert await check() == 0
    assert len(await rows()) == 1  # Twitch having a bad day is not a goodbye

    twitch.refresh_error = (401, "")
    assert await check() == 0
    assert await rows() == []

    twitch.refresh_error = None
    twitch.renewals = 0
    twitch.valid = {"access-1"}
    await connect(client, twitch)
    async with session_scope() as session:
        [row] = (await session.exec(select(ChatAccount))).all()
        row.seen_at = utcnow() - timedelta(days=chat_accounts.DEVICE_DAYS + 1)
        session.add(row)
    assert await check() == 0
    assert await rows() == []


async def test_without_app_credentials_there_is_nothing_to_connect_with(client, twitch):
    await client.put("/api/settings", json={"twitch_client_secret": ""})
    assert (await client.get("/api/chat/account")).json()["available"] is False
    assert (await client.post("/api/chat/connect")).status_code == 409
