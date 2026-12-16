"""Channels Twitch delivers as fragmented MP4: every segment keeps the header it
needs, and a break is held in the same container.

A hold in MPEG-TS, or the channel's header applied to the ad's segments, froze
the player for the rest of the break.
"""

from __future__ import annotations

import re

import pytest

from app.routers import hls as hls_router
from app.services import fmp4, hls, stream_session
from tests.test_stream_session import HOLD_URI_PREFIX, build_playlist, poll_all


@pytest.fixture(autouse=True)
def _clean_sessions():
    stream_session.reset()
    yield
    stream_session.reset()


AD_MAP = '#EXT-X-MAP:URI="https://cdn.ttvnw.net/ad-init.mp4"'
LIVE_MAP = '#EXT-X-MAP:URI="https://cdn.ttvnw.net/live-init.mp4"'
HOLD_MAP = f'#EXT-X-MAP:URI="{HOLD_URI_PREFIX}0&container=mp4&init=1"'


def as_fmp4(playlist: str) -> str:
    """`playlist` the way Twitch sends such a channel: MP4, a header per source."""
    out: list[str] = []
    current = None
    segment: list[str] = []
    for line in playlist.replace(".ts", ".mp4").splitlines():
        if not line.startswith(("#EXTINF", "#EXT-X-PROGRAM", "https://")):
            out.append(line)
            continue
        segment.append(line)
        if line.startswith("https://"):
            wanted = AD_MAP if "/ad" in line else LIVE_MAP
            if wanted != current:
                out += ["#EXT-X-DISCONTINUITY"] * (current is not None) + [wanted]
                current = wanted
            out += segment
            segment = []
    return "\n".join(out) + "\n"


def headers_in_force(text: str) -> list[tuple[str | None, str]]:
    """(header, segment url) as a player reads a playlist."""
    found, current = [], None
    for line in text.splitlines():
        if line.startswith("#EXT-X-MAP"):
            current = line
        elif line and not line.startswith("#"):
            found.append((current, line))
    return found


def test_each_segment_keeps_the_header_in_force_where_it_stood():
    playlist = as_fmp4(build_playlist(start_seq=100, count=6, ad_at=100, ad_len=3, ad_duration=6.0))
    parsed = hls.parse_media_playlist(playlist, "https://cdn.ttvnw.net/x.m3u8")
    assert [s.init_map for s in parsed.segments] == [AD_MAP] * 3 + [LIVE_MAP] * 3
    assert parsed.passthrough_tags == []

    kept = hls.rewrite_playlist(playlist, "https://cdn.ttvnw.net/x.m3u8").text
    assert [header for header, _ in headers_in_force(kept)] == [LIVE_MAP] * 3
    assert kept.count("#EXT-X-MAP") == 1, "the header belongs once, not once per segment"


async def test_a_break_on_an_mp4_channel_is_held_in_mp4():
    playlists = [
        as_fmp4(build_playlist(start_seq=100, count=4)),
        as_fmp4(build_playlist(start_seq=102, count=6, ad_at=104, ad_len=4, ad_duration=8.0)),
        as_fmp4(build_playlist(start_seq=104, count=8, ad_at=104, ad_len=4, ad_duration=8.0)),
    ]
    renders, _ = await poll_all(playlists, with_hold=True)

    served = headers_in_force(renders[-1].text)
    holds = [(header, uri) for header, uri in served if uri.startswith(HOLD_URI_PREFIX)]
    assert len(holds) == 8
    assert all(uri.endswith("&container=mp4") for _, uri in holds)
    assert {header for header, _ in holds} == {HOLD_MAP}
    assert {h for h, uri in served if not uri.startswith(HOLD_URI_PREFIX)} == {LIVE_MAP}
    assert AD_MAP not in renders[-1].text
    # Content, hold, content again: each change of header sits at a seam.
    assert re.findall(r"#EXT-X-DISCONTINUITY\n(#EXT-X-MAP)", renders[-1].text) == ["#EXT-X-MAP"] * 2


async def test_a_break_on_an_ordinary_channel_is_held_in_mpeg_ts():
    playlists = [build_playlist(start_seq=100, count=4, ad_at=100, ad_len=4, ad_duration=8.0)]
    renders, _ = await poll_all(playlists, with_hold=True)
    assert HOLD_URI_PREFIX in renders[0].text
    assert "container=" not in renders[0].text
    assert "#EXT-X-MAP" not in renders[0].text


def _starts(fragment: bytes) -> list[int]:
    return [
        int.from_bytes(fragment[at + 4 : at + 12], "big")
        for kind, at, _ in fmp4.boxes(fragment)
        if kind == b"tfdt"
    ]


def test_the_mp4_hold_is_a_header_and_consecutive_seconds():
    header = hls_router.serve_hold("anychannel", container="mp4", init=True)
    assert header.media_type == "video/mp4"
    assert header.body[4:8] == b"ftyp"
    assert b"moof" not in header.body
    scales = fmp4.timescales(header.body)
    assert scales == {1: 48_000, 2: 90_000}

    first, second = (
        hls_router.serve_hold("anychannel", seq, container="mp4").body for seq in (7, 8)
    )
    assert first[4:8] == b"moof"
    moved = [b - a for a, b in zip(_starts(first), _starts(second), strict=True)]
    assert moved == list(scales.values())


def test_a_broken_mp4_is_refused_not_looped_over():
    with pytest.raises(ValueError):
        fmp4.split(b"\x00\x00\x00\x00moof" * 4)
    with pytest.raises(ValueError):
        fmp4.split(b"not an mp4 file at all")
