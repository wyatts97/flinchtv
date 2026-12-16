"""Serving the built web app: compressed ahead of time, and cached properly.

`npm run build` writes a `.br` and a `.gz` next to every text file. Handing one
of those over costs no more than handing over the original and is a quarter of
the size, which matters most to the installs with no proxy in front to do it.
"""

from __future__ import annotations

import os
from mimetypes import guess_type

from starlette.datastructures import Headers
from starlette.responses import FileResponse, Response
from starlette.staticfiles import NotModifiedResponse, StaticFiles
from starlette.types import Scope

from app.compression import accepts

# Vite puts a hash of the contents in each name under /assets, so a name never
# means anything else and the browser need not ask about it again.
IMMUTABLE = "public, max-age=31536000, immutable"
# Always ask, and be told "unchanged" when it is.
REVALIDATE = "no-cache"
# Icons and manifests: the same names from one release to the next.
SHORT = "public, max-age=3600"

# Best first. Browsers only offer brotli over https and on localhost.
_PRECOMPRESSED = (("br", ".br"), ("gzip", ".gz"))

# Types Python's mimetypes table does not reliably know on every platform.
MEDIA_TYPES = {
    ".webmanifest": "application/manifest+json",
    ".ico": "image/x-icon",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".js": "text/javascript",
    ".css": "text/css",
    ".woff2": "font/woff2",
}


def serve_file(
    path: str | os.PathLike[str],
    request_headers: Headers,
    *,
    cache_control: str,
    media_type: str | None = None,
    extra_headers: dict[str, str] | None = None,
) -> Response:
    """One file of the build, in the smallest form the client can read."""
    name = os.fspath(path)
    if media_type is None:
        media_type = MEDIA_TYPES.get(os.path.splitext(name)[1]) or guess_type(name)[0]
    headers = {"Cache-Control": cache_control, "Vary": "Accept-Encoding", **(extra_headers or {})}
    chosen = name
    for encoding, suffix in _PRECOMPRESSED:
        if accepts(request_headers, encoding) and os.path.isfile(name + suffix):
            chosen = name + suffix
            headers["Content-Encoding"] = encoding
            break
    response = FileResponse(
        chosen, media_type=media_type, headers=headers, stat_result=os.stat(chosen)
    )
    if StaticFiles.is_not_modified(_CHECK, response.headers, request_headers):
        return NotModifiedResponse(response.headers)
    return response


class HashedAssets(StaticFiles):
    """Everything under /assets."""

    def file_response(
        self,
        full_path: str | os.PathLike[str],
        stat_result: os.stat_result,
        scope: Scope,
        status_code: int = 200,
    ) -> Response:
        return serve_file(full_path, Headers(scope=scope), cache_control=IMMUTABLE)


# `is_not_modified` is a method that uses nothing of its instance.
_CHECK = StaticFiles(directory=None, packages=None, check_dir=False)
