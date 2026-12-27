"""In-process event bus for the UI's live activity feed (SSE).

Background jobs run in the same process as the API, so events fan out through
one asyncio queue per connected subscriber. Publishing never blocks: a
subscriber too slow to keep up loses events rather than holding up the job
that emitted them.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Any

from app.logging_conf import get_logger
from app.util import iso_z, utcnow

log = get_logger(__name__)

PING_SECONDS = 15.0
SUBSCRIBER_BUFFER = 256

_subscribers: set[asyncio.Queue[str]] = set()


async def publish(event_type: str, payload: dict[str, Any] | None = None) -> None:
    message = json.dumps(
        {"type": event_type, "at": iso_z(utcnow()), "data": payload or {}},
        default=str,
    )
    for queue in list(_subscribers):
        try:
            queue.put_nowait(message)
        except asyncio.QueueFull:
            log.debug("event subscriber is behind, dropping event", event_type=event_type)


async def subscribe() -> AsyncIterator[str]:
    """Yield raw JSON strings for every event published on the bus.

    A ping is yielded after `PING_SECONDS` of silence so the SSE connection
    stays open through proxies.
    """
    queue: asyncio.Queue[str] = asyncio.Queue(maxsize=SUBSCRIBER_BUFFER)
    _subscribers.add(queue)
    try:
        while True:
            try:
                yield await asyncio.wait_for(queue.get(), timeout=PING_SECONDS)
            except TimeoutError:
                yield json.dumps({"type": "ping", "at": iso_z(utcnow()), "data": {}})
    finally:
        _subscribers.discard(queue)
