"""Connecting a Twitch account to this device, and chatting with it."""

from __future__ import annotations

from typing import Annotated

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlmodel.ext.asyncio.session import AsyncSession

from app.crypto import random_token
from app.db import get_db
from app.schemas import ChatSendRequest
from app.security import AdminUser
from app.services import channels as channel_service
from app.services import chat_accounts
from app.services.settings_store import ResolvedSettings, get_settings
from app.services.twitch import TwitchError

router = APIRouter(prefix="/api/chat", tags=["chat"])

NO_ANSWER = "Twitch did not answer. Try again in a moment."


def _device(request: Request) -> str | None:
    key = request.cookies.get(chat_accounts.DEVICE_COOKIE)
    return chat_accounts.device_id(key) if key else None


def _remember(request: Request, response: Response, key: str) -> None:
    response.set_cookie(
        chat_accounts.DEVICE_COOKIE,
        key,
        max_age=chat_accounts.DEVICE_DAYS * 24 * 3600,
        httponly=True,
        samesite="strict",
        secure=request.url.scheme == "https",
        path="/api/chat",
    )


async def _configured(session: AsyncSession) -> ResolvedSettings:
    settings = await get_settings(session)
    # Twitch is slow compared to everything else here; the connection goes back.
    await session.close()
    if not settings.twitch_configured:
        raise HTTPException(
            status_code=409, detail="Add the Twitch app credentials in Settings first"
        )
    return settings


@router.get("/account")
async def account(
    request: Request,
    response: Response,
    _user: AdminUser,
    session: Annotated[AsyncSession, Depends(get_db)],
) -> dict:
    """Who this device chats as; `login` is null until it has connected someone."""
    settings = await get_settings(session)
    await session.close()
    device = _device(request)
    found = await chat_accounts.load(device) if device else None
    if found is not None:
        # Keeps the cookie from running out on a device that is in use.
        _remember(request, response, request.cookies[chat_accounts.DEVICE_COOKIE])
    return {"available": settings.twitch_configured, "login": found.login if found else None}


@router.post("/connect")
async def connect(
    request: Request,
    response: Response,
    _user: AdminUser,
    session: Annotated[AsyncSession, Depends(get_db)],
) -> dict:
    """A code to approve on Twitch. Follow with `/connect/poll` until it settles."""
    settings = await _configured(session)
    key = request.cookies.get(chat_accounts.DEVICE_COOKIE) or random_token(32)
    try:
        code = await chat_accounts.start(settings, chat_accounts.device_id(key))
    except TwitchError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail=NO_ANSWER) from exc
    _remember(request, response, key)
    return code


@router.post("/connect/poll")
async def connect_poll(
    request: Request, _user: AdminUser, session: Annotated[AsyncSession, Depends(get_db)]
) -> dict:
    settings = await _configured(session)
    device = _device(request)
    if device is None:
        return {"status": "expired"}
    try:
        return {"status": await chat_accounts.poll(settings, device)}
    except TwitchError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except httpx.HTTPError:
        # The viewer may still be approving it; the next poll asks again.
        return {"status": "pending"}


@router.delete("/account", status_code=204, response_class=Response)
async def disconnect(
    request: Request, _user: AdminUser, session: Annotated[AsyncSession, Depends(get_db)]
) -> Response:
    settings = await get_settings(session)
    await session.close()
    device = _device(request)
    if device is not None:
        await chat_accounts.disconnect(settings, device)
    response = Response(status_code=204)
    response.delete_cookie(chat_accounts.DEVICE_COOKIE, path="/api/chat")
    return response


@router.post("/messages")
async def send(
    payload: ChatSendRequest,
    request: Request,
    _user: AdminUser,
    session: Annotated[AsyncSession, Depends(get_db)],
) -> dict:
    """`sent`, or the reason it was not - a chat's rules are not an error."""
    channel = await channel_service.get_channel_by_login(session, payload.channel)
    if channel is None:
        raise HTTPException(status_code=404, detail=f"channel {payload.channel} is not tracked")
    broadcaster_id = channel.twitch_user_id
    settings = await _configured(session)
    text = " ".join(payload.text.splitlines()).strip()
    if not text:
        raise HTTPException(status_code=422, detail="The message is empty")
    device = _device(request)
    try:
        if device is None:
            raise chat_accounts.NotConnected
        await chat_accounts.send(settings, device, broadcaster_id, text, payload.reply_to)
    except chat_accounts.NotConnected as exc:
        raise HTTPException(
            status_code=409, detail="Connect your Twitch account again to chat"
        ) from exc
    except chat_accounts.Refused as exc:
        return {"sent": False, "reason": str(exc)}
    except TwitchError as exc:
        raise HTTPException(status_code=502, detail=f"Twitch: {exc}") from exc
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=502,
            detail="Twitch did not answer. Check chat before sending it again.",
        ) from exc
    return {"sent": True, "reason": None}
