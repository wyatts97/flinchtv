"""Sending chat as the viewer: the Twitch account each device has connected.

Reading chat needs nobody's permission and never comes through here. Sending
does: Twitch only takes a message from a person who has let this app write in
chat for them. Everyone shares FlinchTV's one admin login, so a Twitch account
belongs to a *device* - the browser holding the random key in `DEVICE_COOKIE` -
and nobody can write as somebody else from their own.

Connecting uses Twitch's device code flow. It needs no redirect url, so it works
on any address FlinchTV is opened on with the Twitch app exactly as it was
registered, and the approval can happen on another device altogether.

The tokens never leave the server, and are encrypted at rest. Only a hash of a
device's key is stored, so the database alone cannot be used to write as anyone.
"""

from __future__ import annotations

import asyncio
import hashlib
import time
from collections import defaultdict, deque
from dataclasses import dataclass
from datetime import timedelta

import httpx
from sqlmodel import select

from app.crypto import decrypt, encrypt
from app.db import session_scope
from app.logging_conf import get_logger
from app.models import ChatAccount
from app.services.http import get_client
from app.services.settings_store import ResolvedSettings
from app.services.twitch import HELIX_BASE, OAUTH_TOKEN_URL, OAUTH_VALIDATE_URL, TwitchError
from app.util import utcnow

log = get_logger(__name__)

OAUTH_DEVICE_URL = "https://id.twitch.tv/oauth2/device"
OAUTH_REVOKE_URL = "https://id.twitch.tv/oauth2/revoke"
DEVICE_GRANT = "urn:ietf:params:oauth:grant-type:device_code"
SCOPE = "user:write:chat"

DEVICE_COOKIE = "flinchtv_chat"
# A device not seen for this long has lost its cookie or is gone, and with it
# the only way to use or disconnect the account.
DEVICE_DAYS = 180
# How often opening chat is worth a write to say the device is still around.
SEEN_EVERY = timedelta(days=1)

# Twitch takes 20 messages in 30 seconds and one a second from an ordinary
# account, and ignores everything for an hour from one that goes over. Kept to
# for moderators as well, who are allowed more.
RATE_MESSAGES = 20
RATE_WINDOW = 30.0
MIN_GAP = 1.0

# What Twitch's reasons mean to the person typing. Its own words for the rest.
DROP_REASONS = {
    "msg_duplicate": "You just sent that. Wait 30 seconds or change the message.",
    "user_banned": "You are banned from this chat.",
    "user_timed_out": "You are timed out in this chat.",
    "user_warned": "You have a warning to read. Open this chat on Twitch to acknowledge it.",
    "emote_only_mode": "Only Twitch emotes are allowed in this chat right now.",
    "slow_mode": "This chat is in slow mode. Wait a little before the next message.",
    "followers_only_mode": "Only followers can chat here. Follow the channel on Twitch first.",
    "subs_only_mode": "Only subscribers can chat here right now.",
    "unique_mode": "Somebody already said that, and this chat wants every message to be new.",
    "verified_account": "This chat needs a verified Twitch account.",
    "verified_phone_number": "This chat needs a Twitch account with a verified phone number.",
    "automod_held": "AutoMod is holding your message until a moderator looks at it.",
}


class NotConnected(Exception):
    """This device has no Twitch account, or no longer has one that works."""


class Refused(Exception):
    """Twitch, or its rules, will not take this message. Says why, for the viewer."""


@dataclass(frozen=True, slots=True)
class Account:
    device: str
    user_id: str
    login: str
    access_token: str
    refresh_token: str


@dataclass(slots=True)
class _Pending:
    device_code: str
    expires_at: float
    interval: float
    next_poll: float


# Approvals under way, by device. Lost on a restart, which costs the viewer
# nothing but asking for another code.
_pending: dict[str, _Pending] = {}
# One thing at a time per Twitch account: a refresh token may only be used once,
# and messages are paced.
_locks: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
_sent: defaultdict[str, deque[float]] = defaultdict(deque)


def reset() -> None:
    _pending.clear()
    _locks.clear()
    _sent.clear()


def device_id(key: str) -> str:
    """What a device is known by here. The key itself is never stored."""
    return hashlib.sha256(key.encode()).hexdigest()


def _message(response: httpx.Response) -> str:
    try:
        return str(response.json().get("message", ""))
    except (ValueError, AttributeError):
        return ""


# ------------------------------------------------------------------- storage
async def _row(session, device: str) -> ChatAccount | None:  # type: ignore[no-untyped-def]
    found = await session.exec(select(ChatAccount).where(ChatAccount.device_hash == device))
    return found.first()


async def load(device: str, *, here: bool = True) -> Account | None:
    """The device's account. `here` is false when it is not the one asking."""
    async with session_scope() as session:
        row = await _row(session, device)
        if row is None:
            return None
        access, refresh = decrypt(row.access_token_enc), decrypt(row.refresh_token_enc)
        if not access or not refresh:
            # The encryption key changed; nothing can be done with these.
            await session.delete(row)
            return None
        if here and utcnow() - row.seen_at > SEEN_EVERY:
            row.seen_at = utcnow()
            session.add(row)
        return Account(device, row.twitch_user_id, row.login, access, refresh)


async def _save(account: Account) -> None:
    async with session_scope() as session:
        row = await _row(session, account.device) or ChatAccount(device_hash=account.device)
        row.twitch_user_id = account.user_id
        row.login = account.login
        row.access_token_enc = encrypt(account.access_token) or ""
        row.refresh_token_enc = encrypt(account.refresh_token) or ""
        session.add(row)


async def _forget(device: str) -> None:
    async with session_scope() as session:
        row = await _row(session, device)
        if row is not None:
            await session.delete(row)


# ---------------------------------------------------------------- connecting
async def start(settings: ResolvedSettings, device: str) -> dict:
    """Ask Twitch for a code the viewer approves on its site."""
    now = time.monotonic()
    for key in [key for key, pending in _pending.items() if pending.expires_at <= now]:
        del _pending[key]

    response = await get_client().post(
        OAUTH_DEVICE_URL, data={"client_id": settings.twitch_client_id, "scopes": SCOPE}
    )
    if response.status_code != 200:
        raise TwitchError(
            f"Twitch would not start the sign-in: {_message(response) or response.status_code}",
            status=response.status_code,
        )
    body = response.json()
    interval = float(body.get("interval") or 5)
    expires_in = float(body.get("expires_in") or 1800)
    _pending[device] = _Pending(
        device_code=body["device_code"],
        expires_at=now + expires_in,
        interval=interval,
        next_poll=now + interval,
    )
    return {
        "user_code": body["user_code"],
        "verification_uri": body["verification_uri"],
        "interval": interval,
    }


async def poll(settings: ResolvedSettings, device: str) -> str:
    """`pending`, `connected`, or `expired` when a new code is needed."""
    pending = _pending.get(device)
    now = time.monotonic()
    if pending is None or pending.expires_at <= now:
        _pending.pop(device, None)
        # An iPad drops the page's requests while Twitch is in front, so the
        # answer that said it was connected may never have arrived.
        return "connected" if await load(device) else "expired"
    if now < pending.next_poll:
        return "pending"
    pending.next_poll = now + pending.interval

    response = await get_client().post(
        OAUTH_TOKEN_URL,
        data={
            "client_id": settings.twitch_client_id,
            "scopes": SCOPE,
            "device_code": pending.device_code,
            "grant_type": DEVICE_GRANT,
        },
    )
    if response.status_code != 200:
        message = _message(response)
        if response.status_code >= 500 or message == "authorization_pending":
            return "pending"
        if message == "slow_down":
            pending.interval += 5
            return "pending"
        log.info("chat sign-in was not completed", status=response.status_code, message=message)
        _pending.pop(device, None)
        return "expired"

    _pending.pop(device, None)
    tokens = response.json()
    who = await _validate(tokens["access_token"])
    if who is None or SCOPE not in (who.get("scopes") or []):
        raise TwitchError("Twitch did not allow sending chat messages")
    account = Account(
        device=device,
        user_id=str(who["user_id"]),
        login=str(who["login"]),
        access_token=tokens["access_token"],
        refresh_token=tokens["refresh_token"],
    )
    await _save(account)
    log.info("chat account connected", login=account.login)
    return "connected"


async def disconnect(settings: ResolvedSettings, device: str) -> None:
    _pending.pop(device, None)
    account = await load(device)
    if account is None:
        return
    async with _locks[account.user_id]:
        account = await load(device) or account
        await _forget(device)
    try:
        await get_client().post(
            OAUTH_REVOKE_URL,
            data={"client_id": settings.twitch_client_id, "token": account.access_token},
        )
    except httpx.HTTPError as exc:
        # Forgotten here either way, and it runs out by itself within hours.
        log.warning("could not revoke a chat token", error=str(exc))


# -------------------------------------------------------------------- tokens
async def _validate(access_token: str) -> dict | None:
    """Whose token it is, or None if it no longer works."""
    response = await get_client().get(
        OAUTH_VALIDATE_URL, headers={"Authorization": f"OAuth {access_token}"}
    )
    if response.status_code == 401:
        return None
    if response.status_code != 200:
        raise TwitchError("Twitch could not check a token", status=response.status_code)
    return response.json()


async def _refresh(settings: ResolvedSettings, account: Account) -> Account:
    """A new access token. The caller holds the account's lock."""
    response = await get_client().post(
        OAUTH_TOKEN_URL,
        data={
            "client_id": settings.twitch_client_id,
            "client_secret": settings.twitch_client_secret,
            "grant_type": "refresh_token",
            "refresh_token": account.refresh_token,
        },
    )
    if response.status_code == 200:
        tokens = response.json()
        fresh = Account(
            device=account.device,
            user_id=account.user_id,
            login=account.login,
            access_token=tokens["access_token"],
            refresh_token=tokens.get("refresh_token") or account.refresh_token,
        )
        await _save(fresh)
        return fresh
    message = _message(response)
    # "Invalid client" is about the credentials in Settings. Fixing those brings
    # every account back, so it is no reason to drop them.
    if response.status_code in (400, 401) and "client" not in message.lower():
        log.info("chat account is no longer connected", login=account.login, message=message)
        await _forget(account.device)
        raise NotConnected
    raise TwitchError(
        f"Twitch would not renew the sign-in: {message or response.status_code}",
        status=response.status_code,
    )


async def check_all(settings: ResolvedSettings) -> int:
    """Twitch requires every kept token to be checked hourly.

    It is how a viewer who disconnects FlinchTV on Twitch's side is disconnected
    here too. Returns how many accounts are still good.
    """
    async with session_scope() as session:
        for row in (await session.exec(select(ChatAccount))).all():
            if utcnow() - row.seen_at > timedelta(days=DEVICE_DAYS):
                await session.delete(row)
    async with session_scope() as session:
        devices = list((await session.exec(select(ChatAccount.device_hash))).all())

    good = 0
    for device in devices:
        account = await load(device, here=False)
        if account is None:
            continue
        try:
            async with _locks[account.user_id]:
                account = await load(device, here=False)
                if account is None:
                    continue
                if await _validate(account.access_token) is None:
                    await _refresh(settings, account)
            good += 1
        except NotConnected:
            continue
        except (TwitchError, httpx.HTTPError) as exc:
            log.warning("could not check a chat account", login=account.login, error=str(exc))
    return good


# ------------------------------------------------------------------- sending
async def _pace(user_id: str) -> None:
    sent = _sent[user_id]
    now = time.monotonic()
    while sent and now - sent[0] >= RATE_WINDOW:
        sent.popleft()
    if len(sent) >= RATE_MESSAGES:
        wait = int(RATE_WINDOW - (now - sent[0])) + 1
        raise Refused(f"That is a lot of messages. Wait {wait}s so Twitch does not mute you.")
    if sent and now - sent[-1] < MIN_GAP:
        await asyncio.sleep(MIN_GAP - (now - sent[-1]))
    sent.append(time.monotonic())


async def send(
    settings: ResolvedSettings,
    device: str,
    broadcaster_id: str,
    text: str,
    reply_to: str | None = None,
) -> None:
    """Say something in a channel's chat as this device's account."""
    if text.startswith("/") and not text.startswith("/me "):
        # Never passed on: a whisper typed as `/w name ...` must not end up as
        # a message everyone can read.
        raise Refused("Commands that start with / only work on Twitch.")
    account = await load(device)
    if account is None:
        raise NotConnected
    async with _locks[account.user_id]:
        account = await load(device)
        if account is None:
            raise NotConnected
        await _pace(account.user_id)
        response = await _post(settings, account, broadcaster_id, text, reply_to)
        if response.status_code == 401:
            account = await _refresh(settings, account)
            response = await _post(settings, account, broadcaster_id, text, reply_to)

    if response.status_code == 403:
        raise Refused("Twitch does not let this account chat here.")
    if response.status_code == 422:
        raise Refused("That message is too long.")
    if response.status_code == 429:
        raise Refused("Too many messages at once. Wait a little and try again.")
    if response.status_code != 200:
        raise TwitchError(
            _message(response) or "Twitch did not take the message", status=response.status_code
        )
    result = (response.json().get("data") or [{}])[0]
    if not result.get("is_sent"):
        reason = result.get("drop_reason") or {}
        raise Refused(
            DROP_REASONS.get(reason.get("code", ""))
            or reason.get("message")
            or "Twitch did not post the message."
        )


async def _post(
    settings: ResolvedSettings,
    account: Account,
    broadcaster_id: str,
    text: str,
    reply_to: str | None,
) -> httpx.Response:
    body = {"broadcaster_id": broadcaster_id, "sender_id": account.user_id, "message": text}
    if reply_to:
        body["reply_parent_message_id"] = reply_to
    return await get_client().post(
        f"{HELIX_BASE}/chat/messages",
        json=body,
        headers={
            "Authorization": f"Bearer {account.access_token}",
            "Client-Id": settings.twitch_client_id or "",
        },
    )
