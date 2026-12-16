"""The shortcuts that keep FlinchTV quick must not change what it answers."""

from __future__ import annotations

import asyncio
import gzip
import os
import random

import httpx
import pytest
import pytest_asyncio
from httpx import ASGITransport
from starlette.applications import Starlette
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Route

from app.compression import CompressText
from app.services import images, library
from app.static_files import HashedAssets

GZIP = {"Accept-Encoding": "gzip"}
PAYLOAD = {"rows": ["the same thing"] * 500}


def _client(app) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


# ----------------------------------------------------------------- compression
@pytest_asyncio.fixture
async def compressed():
    async def data(_request):
        return JSONResponse(PAYLOAD)

    async def small(_request):
        return JSONResponse({"ok": True})

    async def part(_request):
        return Response(
            b"x" * 4000,
            status_code=206,
            media_type="text/plain",
            headers={"Content-Range": "bytes 0-3999/9000"},
        )

    async def video(_request):
        return Response(b"\x47" * 4000, media_type="video/mp2t")

    async def playlist(_request):
        async def lines():
            for _ in range(3):
                yield b"#EXTINF:2.0,\n" * 200

        return StreamingResponse(lines(), media_type="application/vnd.apple.mpegurl")

    routes = [Route(f"/{f.__name__}", f) for f in (data, small, part, video, playlist)]
    async with _client(CompressText(Starlette(routes=routes))) as http:
        yield http


async def test_text_is_compressed_and_reads_the_same(compressed):
    response = await compressed.get("/data", headers=GZIP)
    assert response.headers["content-encoding"] == "gzip"
    assert response.headers["vary"] == "Accept-Encoding"
    assert int(response.headers["content-length"]) < 500
    assert response.json() == PAYLOAD


@pytest.mark.parametrize("header", ["identity", "gzip;q=0", "br"])
async def test_a_client_that_does_not_take_gzip_gets_none(compressed, header):
    response = await compressed.get("/data", headers={"Accept-Encoding": header})
    assert "content-encoding" not in response.headers
    assert response.json() == PAYLOAD


@pytest.mark.parametrize("path", ["/small", "/part", "/video", "/playlist"])
async def test_small_partial_binary_and_streamed_answers_are_left_alone(compressed, path):
    response = await compressed.get(path, headers=GZIP)
    assert "content-encoding" not in response.headers
    assert response.content


# ------------------------------------------------------------- built web assets
@pytest_asyncio.fixture
async def assets(tmp_path):
    script = b"console.log('hello');" * 100
    (tmp_path / "app-1a2b.js").write_bytes(script)
    (tmp_path / "app-1a2b.js.gz").write_bytes(gzip.compress(script))
    (tmp_path / "app-1a2b.js.br").write_bytes(b"brotli bytes")
    (tmp_path / "font.woff2").write_bytes(b"font")
    async with _client(HashedAssets(directory=tmp_path)) as http:
        yield http, script


async def test_the_best_prebuilt_form_is_served(assets):
    http, script = assets

    async with http.stream(
        "GET", "/app-1a2b.js", headers={"Accept-Encoding": "gzip, br"}
    ) as response:
        raw = b"".join([chunk async for chunk in response.aiter_raw()])
    assert response.headers["content-encoding"] == "br"
    assert raw == b"brotli bytes"
    assert response.headers["content-type"].startswith("text/javascript")
    assert "immutable" in response.headers["cache-control"]

    assert (await http.get("/app-1a2b.js", headers=GZIP)).content == script
    plain = await http.get("/app-1a2b.js", headers={"Accept-Encoding": "identity"})
    assert "content-encoding" not in plain.headers
    assert plain.content == script


async def test_an_unchanged_asset_is_not_sent_again(assets):
    http, _ = assets
    first = await http.get("/font.woff2")
    again = await http.get("/font.woff2", headers={"If-None-Match": first.headers["etag"]})
    assert again.status_code == 304
    assert again.content == b""


# ---------------------------------------------------------------------- images
async def test_one_fetch_answers_everyone_who_asks_at_once(monkeypatch):
    calls = 0

    async def fetch(_url):
        nonlocal calls
        calls += 1
        await asyncio.sleep(0.01)
        return b"picture", "image/jpeg"

    monkeypatch.setattr(images, "_fetch", fetch)
    monkeypatch.setattr(images, "_cache", {})
    found = await asyncio.gather(
        *(images.get_image("k", "https://example.test/a.jpg", ttl=60) for _ in range(10))
    )
    assert calls == 1
    assert {entry.content for entry in found} == {b"picture"}


# --------------------------------------------------------------------- library
def test_an_unchanged_library_file_keeps_its_modification_time(tmp_path):
    path = tmp_path / "Season 2026" / "episode.nfo"
    library._write_text(path, "<episodedetails/>")
    os.utime(path, (1_000_000, 1_000_000))

    library._write_text(path, "<episodedetails/>")
    assert path.stat().st_mtime == 1_000_000

    library._write_text(path, "<episodedetails>new</episodedetails>")
    assert path.stat().st_mtime != 1_000_000
    assert path.read_text() == "<episodedetails>new</episodedetails>"


async def test_the_library_size_is_remembered_until_it_changes(media_root):
    library.forget_library_size()
    (media_root / "a.mp4").write_bytes(b"x" * 100)
    assert (await library.disk_usage(media_root))["library"] == 100

    (media_root / "b.mp4").write_bytes(b"x" * 50)
    assert (await library.disk_usage(media_root))["library"] == 100
    library.forget_library_size()
    assert (await library.disk_usage(media_root))["library"] == 150
    library.forget_library_size()


# -------------------------------------------------------------------- vod counts
async def test_vods_are_counted_by_the_database():
    from app.db import init_db, session_scope
    from app.models import Channel, Vod, VodState
    from app.services import vods
    from app.util import utcnow

    await init_db()
    async with session_scope() as session:
        for number, login in enumerate(("one", "two", "none"), start=1):
            session.add(
                Channel(
                    id=number,
                    twitch_login=login,
                    twitch_user_id=login,
                    display_name=login,
                    series_dir=login,
                )
            )
        await session.flush()
        rows = [(1, VodState.complete, 10), (1, VodState.complete, 5), (1, VodState.failed, None)]
        rows += [(2, VodState.pending, None)]
        for index, (channel_id, state, size) in enumerate(rows):
            session.add(
                Vod(
                    channel_id=channel_id,
                    twitch_video_id=str(index),
                    title="t",
                    url="u",
                    published_at=utcnow(),
                    season=2026,
                    episode=index,
                    state=state,
                    bytes=size,
                )
            )

    async with session_scope() as session:
        counts = await vods.counts_by_channel(session)
        assert counts == {
            1: {"total": 3, "archived_bytes": 15, "complete": 2, "failed": 1},
            2: {"total": 1, "archived_bytes": 0, "pending": 1},
        }
        assert await vods.counts_by_channel(session, 2) == {2: counts[2]}
        assert await vods.archived_bytes(session) == 15


# --------------------------------------------------------------------- mpeg-ts
def test_finding_marked_packets_matches_reading_every_header():
    from app.services import mpegts

    rng = random.Random(7)
    size = mpegts.PACKET_SIZE
    data = bytearray()
    for _ in range(400):
        packet = bytearray(rng.randbytes(size))
        packet[0] = 0x47
        data += packet
    expected = [
        at for at in range(0, len(data), size) if data[at + 1] & 0x40 or data[at + 3] & 0x20
    ]
    assert sorted(mpegts._marked_packets(bytes(data))) == expected
