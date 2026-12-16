"""Gzip for the text FlinchTV generates: API answers, playlists, the guide.

Starlette's own middleware compresses whatever it is given, streams included.
Here that would be live video, which does not get any smaller, and the event
feed, which would sit in the compressor's buffer instead of reaching the
browser. So this one only ever touches a complete body of a text type, and
passes everything else through without holding a byte of it back.

The web app's own files are not compressed here: the build already did, once
and harder than is worth doing per request (see `app.static_files`).
"""

from __future__ import annotations

import gzip

from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

COMPRESSIBLE = frozenset(
    {
        "application/json",
        "application/vnd.apple.mpegurl",
        "application/xml",
        "audio/x-mpegurl",
        "image/svg+xml",
        "text/html",
        "text/plain",
    }
)
# Below this the headers cost about what compressing saves.
MIN_BYTES = 1024
LEVEL = 5


def accepts(headers: Headers, encoding: str) -> bool:
    """Whether a client's Accept-Encoding allows `encoding`."""
    for item in headers.get("accept-encoding", "").split(","):
        name, _, params = item.partition(";")
        if name.strip().lower() == encoding:
            return params.replace(" ", "") not in {"q=0", "q=0.0", "q=0.00", "q=0.000"}
    return False


class CompressText:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not accepts(Headers(scope=scope), "gzip"):
            await self.app(scope, receive, send)
            return

        held: Message | None = None

        async def compress(message: Message) -> None:
            nonlocal held
            if message["type"] == "http.response.start":
                headers = Headers(raw=message["headers"])
                kind = headers.get("content-type", "").partition(";")[0].strip().lower()
                # Only a plain 200: a 206 is a byte range of the original.
                if (
                    message["status"] == 200
                    and kind in COMPRESSIBLE
                    and "content-encoding" not in headers
                ):
                    # Its headers depend on the body, which comes next.
                    held = message
                    return
            elif held is not None:
                start, held = held, None
                body = message.get("body", b"")
                headers = MutableHeaders(raw=start["headers"])
                headers.add_vary_header("Accept-Encoding")
                if not message.get("more_body") and len(body) >= MIN_BYTES:
                    body = gzip.compress(body, LEVEL, mtime=0)
                    headers["Content-Encoding"] = "gzip"
                    headers["Content-Length"] = str(len(body))
                    message = {**message, "body": body}
                await send(start)
            await send(message)

        await self.app(scope, receive, compress)
