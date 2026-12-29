"""Covering ad breaks from the channel's own in-progress recording.

A recording's ten-second segments are the live stream's own segments laid end to
end, and everything rests on cutting them back apart exactly there: each piece
has to carry the bytes and the wall-clock time of the live segment it stands in
for, or the session repeats or skips what surrounds a break. These tests build
recording segments out of the hold asset - genuine H.264 and AAC, one second
long - and serve them from a stand-in for Twitch's CDN.
"""

from __future__ import annotations

import asyncio
import re
import time
from email.utils import formatdate
from pathlib import Path

import httpx
import pytest
from structlog.testing import capture_logs

from app.services import adblock, mpegts, recording, splice, twitch_playback

# Without its first packet, a service description Twitch does not send: its
# segments open on the program table.
HOLD = (Path(__file__).resolve().parents[1] / "app" / "assets" / "hold.ts").read_bytes()[188:]
PIECES = 5

CDN = "https://d1.cloudfront.net/abc/chunked"
PLAYLIST_URL = f"{CDN}/index-dvr.m3u8"


def live_segment(index: int) -> bytes:
    return mpegts.shift_timestamps(HOLD, index * mpegts.CLOCK_HZ)


def recording_segment(number: int) -> bytes:
    return b"".join(live_segment(number * PIECES + i) for i in range(PIECES))


def stamp(epoch: float) -> str:
    return recording._stamp(epoch)


class Cdn:
    """A recording being written, and the CDN serving it."""

    def __init__(self, segments: int = 4, *, lag: float = 4.0, pdt: bool = True) -> None:
        self.count = segments
        self.pdt = pdt
        self.now = 1_800_000_000.0
        self.zero = self.now - lag - segments * PIECES
        self.gate: asyncio.Event | None = None
        self.status = 200
        self.ended = False
        self.downloads: list[str] = []
        self.ranges: list[str] = []

    def playlist(self) -> str:
        lines = [
            "#EXTM3U",
            "#EXT-X-TARGETDURATION:5",
            f"#EXT-X-TWITCH-TOTAL-SECS:{self.count * PIECES:.3f}",
        ]
        for n in range(self.count):
            if self.pdt:
                lines.append(f"#EXT-X-PROGRAM-DATE-TIME:{stamp(self.zero + n * PIECES)}")
            lines += [f"#EXTINF:{PIECES}.000,", f"{n}.ts"]
        if self.ended:
            lines.append("#EXT-X-ENDLIST")
        return "\n".join(lines) + "\n"

    async def handle(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == PLAYLIST_URL:
            return httpx.Response(
                200, text=self.playlist(), headers={"Date": formatdate(self.now, usegmt=True)}
            )
        if self.status != 200:
            return httpx.Response(self.status)
        data = recording_segment(int(re.search(r"/(\d+)\.ts", url).group(1)))
        wanted = request.headers.get("Range")
        if wanted:
            self.ranges.append(wanted)
            first, last = (int(n) for n in wanted.removeprefix("bytes=").split("-"))
            return httpx.Response(206, content=data[first : last + 1])
        self.downloads.append(url.rsplit("/", 1)[1])
        return httpx.Response(200, stream=_Drip(data, self.gate))


class _Drip(httpx.AsyncByteStream):
    """A body that stops two and a half pieces in until its gate opens."""

    def __init__(self, data: bytes, gate: asyncio.Event | None) -> None:
        self.data, self.gate = data, gate

    async def __aiter__(self):
        if self.gate is None:
            yield self.data
            return
        # Past the gate by enough for the second join to be recognised.
        part = len(HOLD) * 5 // 2
        yield self.data[:part]
        await self.gate.wait()
        yield self.data[part:]


@pytest.fixture
async def cdn(monkeypatch: pytest.MonkeyPatch):
    server = Cdn()
    client = httpx.AsyncClient(transport=httpx.MockTransport(server.handle))
    monkeypatch.setattr(recording.shared_http, "get_client", lambda: client)
    monkeypatch.setattr(recording, "SEGMENT_SETTLE_SECONDS", 0.05)
    monkeypatch.setattr(recording, "SEGMENT_WAIT_SECONDS", 0.1)
    # Small enough that a body stopped part-way has been handed on up to there.
    monkeypatch.setattr(recording, "_CHUNK_BYTES", 188)
    recording.reset()
    yield server
    recording.reset()
    await client.aclose()


def variant(height: int = 1080, url: str = PLAYLIST_URL) -> twitch_playback.Variant:
    return twitch_playback.Variant(
        url=url,
        group_id="chunked",
        name=f"{height}p60",
        bandwidth=height * 6000,
        codecs="avc1.64002A,mp4a.40.2",
        width=round(height * 16 / 9),
        height=height,
        frame_rate=60.0,
    )


def found(**kwargs) -> recording.Recording:
    made = recording.Recording(
        login="chan", video_id="1", variants=[variant()], variant=variant(), **kwargs
    )
    made.select(quality="best", match=None)
    return made


def pieces(playlist: str) -> list[tuple[str, str]]:
    """(wall-clock time, url) of every piece listed."""
    times = re.findall(r"#EXT-X-PROGRAM-DATE-TIME:(\S+)", playlist)
    urls = [line for line in playlist.splitlines() if line and not line.startswith("#")]
    assert len(times) == len(urls)
    return list(zip(times, urls, strict=True))


# ------------------------------------------------------------------ cutting
def test_a_recording_segment_is_cut_where_its_live_segments_meet():
    cutter = recording.Cutter()
    cutter.feed(recording_segment(3))
    cutter.finish()

    cut = cutter.pieces(5.0)
    assert [(at, until) for _b, _s, at, until in cut] == [
        (float(i), float(i + 1)) for i in range(PIECES)
    ]
    for i, (begin, stop, _at, _until) in enumerate(cut):
        assert bytes(cutter.data[begin:stop]) == live_segment(15 + i), "not the live segment"


def test_a_piece_handed_out_early_is_the_same_piece_once_the_rest_arrives():
    """Its byte range is its identity: were it to move, it would be played twice."""
    data = recording_segment(0)
    cutter = recording.Cutter()
    seen: list[list[tuple[int, int, float, float]]] = []
    for at in range(0, len(data), 1000):  # not a whole number of packets
        cutter.feed(data[at : at + 1000])
        seen.append(cutter.pieces(5.0))
    cutter.finish()

    final = cutter.pieces(5.0)
    assert len(final) == PIECES
    assert all(early == final[: len(early)] for early in seen)
    assert 0 < len(seen[len(seen) // 2]) < PIECES, "nothing was ready before the end"


def test_what_cannot_be_cut_is_one_piece():
    for data in (b"\x00" * 1880, recording_segment(0)[188:]):
        cutter = recording.Cutter()
        cutter.feed(data)
        assert cutter.pieces(5.0) == []
        cutter.finish()
        assert cutter.pieces(5.0) == [(0, len(data), 0.0, 5.0)]


def test_a_clock_reset_stops_the_cutting_there():
    cutter = recording.Cutter()
    cutter.feed(live_segment(9) + live_segment(10) + live_segment(0) + live_segment(1))
    cutter.finish()
    assert cutter.pieces(4.0) == [
        (0, len(HOLD), 0.0, 1.0),
        (len(HOLD), 4 * len(HOLD), 1.0, 4.0),
    ]


# ------------------------------------------------------------------ playlist
async def test_the_newest_segment_is_listed_as_live_segments(cdn: Cdn):
    rec = found()
    status, text = await recording.fetch_playlist(rec.url)

    assert status == 200
    assert adblock.judge(text, rec.url) == (True, False), "it must pass for a clean backup"
    listed = pieces(text)
    assert [when for when, _ in listed] == [stamp(cdn.zero + 15 + i) for i in range(PIECES)]
    assert cdn.downloads == ["3.ts"], "older segments were on screen before the break"
    assert rec.lag == pytest.approx(4.0)

    for i, (_when, url) in enumerate(listed):
        assert recording.is_piece(url)
        assert await recording.fetch_piece(url) == live_segment(15 + i)
        assert await splice.fetch_segment(url) == live_segment(15 + i)
    assert cdn.ranges == [], "pieces of a segment still in memory were fetched again"


async def test_later_polls_carry_on_where_the_last_one_ended(cdn: Cdn):
    rec = found()
    first = pieces((await recording.fetch_playlist(rec.url))[1])
    # Two more were written since: a missed poll must not leave a gap.
    cdn.count += 2
    cdn.now += 10
    second = pieces((await recording.fetch_playlist(rec.url))[1])

    assert second[:PIECES] == first
    assert [when for when, _ in second] == [stamp(cdn.zero + 15 + i) for i in range(3 * PIECES)]
    assert cdn.downloads == ["3.ts", "4.ts", "5.ts"], "a segment was downloaded twice"


async def test_pieces_are_served_while_their_segment_is_still_downloading(cdn: Cdn):
    """Ten megabytes over a busy link is seconds; the first piece is a fifth of it."""
    rec = found()
    cdn.gate = asyncio.Event()
    early = pieces((await recording.fetch_playlist(rec.url))[1])
    assert len(early) == 2
    assert await recording.fetch_piece(early[1][1]) == live_segment(16)

    cdn.gate.set()
    late = pieces((await recording.fetch_playlist(rec.url))[1])
    assert len(late) == PIECES
    assert late[:2] == early
    assert cdn.downloads == ["3.ts"]


async def test_a_segment_still_downloading_holds_back_the_ones_after_it(cdn: Cdn):
    """Listing the later one would skip what the earlier one holds."""
    rec = found()
    await recording.fetch_playlist(rec.url)
    cdn.count += 2
    cdn.now += 10
    cdn.gate = asyncio.Event()
    listed = pieces((await recording.fetch_playlist(rec.url))[1])
    assert [when for when, _ in listed] == [stamp(cdn.zero + 15 + i) for i in range(PIECES + 2)]


async def test_a_recording_at_the_top_of_a_slow_channels_cycle_still_covers(cdn: Cdn):
    """stableronaldo's peaks 20.4s behind live, every cycle (December 2026)."""
    rec = found()
    cdn.now += 20.4 - 4.0
    assert pieces((await recording.fetch_playlist(rec.url))[1])
    # The CDN's clock is a Date header: whole seconds.
    assert rec.lag == pytest.approx(20.4, abs=1.0)
    assert rec.lag > 18
    assert rec.failures == 0


def test_the_session_waits_for_as_long_as_a_recording_may_lag():
    """Holding sooner commits black; re-basing on it would replay the past."""
    from app.services import stream_session

    assert 20.4 < stream_session.RECORDING_HOLD_GRACE_SECONDS < recording.MAX_LAG_SECONDS
    assert recording.MAX_LAG_SECONDS < stream_session.CLOCK_RESET_SECONDS


@pytest.mark.parametrize("case", ["stopped", "ended", "broken"])
async def test_a_recording_that_stops_working_is_given_up(cdn: Cdn, case: str):
    rec = found()
    if case == "stopped":
        cdn.now += recording.MAX_LAG_SECONDS
    elif case == "ended":
        cdn.ended = True
    else:
        cdn.status = 500
    for _ in range(recording.MAX_FAILURES):
        assert rec.ready
        assert (await recording.fetch_playlist(rec.url))[1] == ""
    assert not rec.ready


async def test_a_slow_download_is_not_a_failure(cdn: Cdn, monkeypatch):
    rec = found()
    cdn.gate = asyncio.Event()
    monkeypatch.setattr(recording.Cutter, "feed", lambda self, chunk: None)
    for _ in range(recording.MAX_FAILURES + 1):
        assert (await recording.fetch_playlist(rec.url))[1] == ""
    assert rec.ready


async def test_a_piece_that_aged_out_is_fetched_by_range(cdn: Cdn):
    rec = found()
    listed = pieces((await recording.fetch_playlist(rec.url))[1])
    recording._segments.clear()
    assert await recording.fetch_piece(listed[2][1]) == live_segment(17)
    assert cdn.ranges == [f"bytes={2 * len(HOLD)}-{3 * len(HOLD) - 1}"]


async def test_a_recording_without_times_is_placed_by_the_broadcasts_length(cdn: Cdn):
    """Some channels' recordings carry no wall-clock times; the live playlist does."""
    cdn.pdt = False
    rec = found(needs_anchor=True)
    assert not rec.ready, "its pieces cannot be placed yet"

    # Live is 4s ahead of the recording, and one window in is an ad.
    live_end = cdn.zero + 24
    live = "\n".join(
        [
            "#EXTM3U",
            "#EXT-X-TARGETDURATION:2",
            "#EXT-X-MEDIA-SEQUENCE:7",
            "#EXT-X-TWITCH-TOTAL-SECS:24.000",
            f"#EXT-X-PROGRAM-DATE-TIME:{stamp(live_end - 4)}",
            "#EXTINF:2.000,Amazon|1",
            "https://x.hls.ttvnw.net/a.ts",
            f"#EXT-X-PROGRAM-DATE-TIME:{stamp(live_end - 2)}",
            "#EXTINF:2.000,Amazon|1",
            "https://x.hls.ttvnw.net/b.ts",
        ]
    )
    rec.zero_epoch = recording.broadcast_zero(live, "https://x.hls.ttvnw.net/live.m3u8")
    assert rec.zero_epoch == pytest.approx(cdn.zero)
    assert rec.ready
    listed = pieces((await recording.fetch_playlist(rec.url))[1])
    assert [when for when, _ in listed] == [stamp(cdn.zero + 15 + i) for i in range(PIECES)]


# -------------------------------------------------------------------- lookup
MASTER = """#EXTM3U
#EXT-X-MEDIA:TYPE=VIDEO,GROUP-ID="chunked",NAME="1080p60",AUTOSELECT=NO,DEFAULT=NO
#EXT-X-STREAM-INF:BANDWIDTH=8000000,CODECS="avc1.64002A,mp4a.40.2",RESOLUTION=1920x1080,VIDEO="chunked",FRAME-RATE=60.000
{url}
"""


def serve_lookup(monkeypatch, *, video: str | None = "42", usher: int = 200, media: str = "") -> list:
    seen: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.host == "gql.twitch.tv":
            if b"archiveVideo" in request.content:
                archive = {"id": video} if video else None
                return httpx.Response(
                    200, json={"data": {"user": {"stream": {"archiveVideo": archive}}}}
                )
            token = {"value": "v", "signature": "s"}
            return httpx.Response(200, json={"data": {"videoPlaybackAccessToken": token}})
        if request.url.host == "usher.ttvnw.net":
            return httpx.Response(usher, text=MASTER.format(url=PLAYLIST_URL))
        return httpx.Response(200, text=media or Cdn().playlist())

    client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
    monkeypatch.setattr(recording.shared_http, "get_client", lambda: client)
    recording.reset()
    return seen


async def test_the_recording_of_the_current_broadcast_is_found(monkeypatch):
    seen = serve_lookup(monkeypatch)
    rec = await recording.locate("chan", match=variant(url="https://live/"))
    assert (rec.video_id, rec.url, rec.exact, rec.ready) == ("42", PLAYLIST_URL, True, True)
    assert recording.owns(PLAYLIST_URL)
    assert not any("Authorization" in r.headers for r in seen)


async def test_a_user_token_is_sent_to_twitch_and_nowhere_else(monkeypatch):
    """It is what opens a subscribers-only recording to a subscriber."""
    seen = serve_lookup(monkeypatch)
    await recording.locate("chan", user_token="secret")
    for request in seen:
        sent = request.headers.get("Authorization")
        assert sent == ("OAuth secret" if request.url.host == "gql.twitch.tv" else None)


@pytest.mark.parametrize(
    ("options", "reason"),
    [
        ({"video": None}, "not being recorded"),
        ({"usher": 403}, "subscribers only"),
        ({"media": '#EXTM3U\n#EXT-X-MAP:URI="init.mp4"\n#EXTINF:10,\n0.mp4\n'}, "fragmented MP4"),
    ],
)
async def test_a_channel_without_a_usable_recording_says_why(monkeypatch, options, reason):
    serve_lookup(monkeypatch, **options)
    with pytest.raises(recording.RecordingUnavailable, match=reason) as caught:
        await recording.locate("chan")
    assert caught.value.retry_after >= 60


# --------------------------------------------------------------------- ranking
CLEAN = """#EXTM3U
#EXT-X-TARGETDURATION:2
#EXT-X-MEDIA-SEQUENCE:100
#EXTINF:2.000,live
https://video-weaver.b.hls.ttvnw.net/v1/playlist/seg100.ts
"""


async def ranked(monkeypatch, *, rec=None, seasoned=(), heights=None, **kwargs) -> list[str]:
    """What a search offers, in order, for a pool with these tokens seasoned."""
    heights = heights or {}

    async def master(login, player_type, **_):
        found_variant = variant(heights.get(player_type, 1080), url=f"https://x/{player_type}/")
        return twitch_playback.Master(login=login, player_type=player_type, variants=[found_variant])

    async def locate(login, **_):
        if rec is None:
            raise recording.RecordingUnavailable("the broadcast is not being recorded", 60.0)
        return rec

    monkeypatch.setattr(twitch_playback, "master", master)
    monkeypatch.setattr(recording, "locate", locate)
    native = variant(url="https://live/")
    monkeypatch.setattr(
        twitch_playback, "variant_for_url", lambda url: native if url == native.url else None
    )

    async def fetch(url: str):
        return 200, CLEAN

    state = adblock.BackupState()
    search = {
        "login": "chan", "quality": "best", "native_player_type": "web", "state": state,
        "fetch": fetch, "native_url": native.url, "use_recording": True, **kwargs,
    }
    await adblock.find_backups(**search)
    for name in seasoned:
        state.warm[name].born_at -= adblock.SEASON_SECONDS + 1
    offered = await adblock.find_backups(**search)
    assert state.has_recording == (rec is not None and search["use_recording"])
    return [c.player_type for c in offered]


async def test_the_recording_comes_after_only_a_proven_token_at_the_same_picture(monkeypatch):
    order = await ranked(
        monkeypatch,
        rec=found(exact=True),
        seasoned=["popout", "autoplay"],
        heights={"autoplay": 360, "picture-by-picture": 360},
    )
    # Not the 360p token, proven or not, nor a fresh one about to be stitched.
    assert order[:4] == ["ps4", "tvos", "popout", "recording"]
    assert "autoplay" in order[4:]


async def test_the_recording_is_not_offered_to_a_client_that_cannot_wait(monkeypatch):
    assert "recording" not in await ranked(
        monkeypatch, rec=found(exact=True), use_recording=False
    )


async def test_a_channel_without_a_recording_still_has_the_pool(monkeypatch):
    order = await ranked(monkeypatch, seasoned=["ps4"])
    assert order[0] == "ps4"
    assert "recording" not in order


async def test_a_recording_given_up_on_is_looked_up_again(monkeypatch):
    lookups = []

    async def locate(login, **_):
        lookups.append(login)
        return found(exact=True)

    monkeypatch.setattr(recording, "locate", locate)
    state = adblock.BackupState()

    async def look():
        await adblock._refresh_recording(
            state, login="chan", quality="best", match=None, native_url=None,
            user_token=None, fetch=None,
        )

    await look()
    await look()
    assert len(lookups) == 1, "once per broadcast is enough"
    state.recording.failures = recording.MAX_FAILURES
    await look()
    assert state.recording is None and len(lookups) == 1, "it must not be hammered"
    state.recording_retry_at = time.monotonic() - 1
    await look()
    assert state.has_recording and len(lookups) == 2


# --------------------------------------------------------------- saying why not
async def keep(state: adblock.BackupState, **kwargs) -> None:
    await adblock._keep_recording(
        state, login="chan", quality="best", match=None, user_token=None,
        **{"native_url": None, "fetch": None, **kwargs},
    )


@pytest.mark.parametrize(
    ("retry_after", "in_break", "asked_again"),
    [(60.0, False, False), (60.0, True, True), (600.0, True, False)],
)
async def test_an_uncovered_break_asks_again_sooner(
    monkeypatch, retry_after, in_break, asked_again
):
    """Twitch offered one channel's recording half an hour in, mid-break."""
    lookups = []

    async def locate(login, **_):
        lookups.append(login)
        raise recording.RecordingUnavailable("the broadcast is not being recorded", retry_after)

    monkeypatch.setattr(recording, "locate", locate)
    state = adblock.BackupState(scout_wanted=in_break)
    await keep(state)
    await keep(state)
    assert len(lookups) == 1, "not on every poll, break or no break"
    # As if RECORDING_RETRY_SECONDS had passed.
    state.recording_retry_at -= adblock.RECORDING_RETRY_SECONDS
    state.recording_urgent_retry_at -= adblock.RECORDING_RETRY_SECONDS
    await keep(state)
    assert len(lookups) == (2 if asked_again else 1)


async def test_an_unplanned_lookup_failure_is_logged_not_swallowed(monkeypatch):
    async def locate(login, **_):
        raise KeyError("archiveVideo")

    monkeypatch.setattr(recording, "locate", locate)
    state = adblock.BackupState()
    with capture_logs() as logs:
        await keep(state)
        state.recording_retry_at = 0.0
        await keep(state)
    failed = [entry for entry in logs if entry["event"] == "recording lookup failed"]
    assert len(failed) == 1, "the same failure twice is one line"
    assert failed[0]["login"] == "chan" and "KeyError" in failed[0]["reason"]
    assert "KeyError" in state.recording_status


async def test_a_lookup_cut_short_says_so(monkeypatch):
    async def locate(login, **_):
        await asyncio.sleep(60)

    monkeypatch.setattr(recording, "locate", locate)
    state = adblock.BackupState()
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(keep(state), 0.01)
    assert state.recording_status == "the lookup timed out"


async def test_the_status_follows_the_recording(monkeypatch):
    async def locate(login, **_):
        return rec

    async def fetch(url):
        raise RuntimeError("boom")

    rec = found(exact=True)
    rec.needs_anchor, rec.zero_epoch = True, None
    monkeypatch.setattr(recording, "locate", locate)
    state = adblock.BackupState()
    assert state.recording_status == "not looked up"
    await keep(state)
    assert "not placed" in state.recording_status
    await keep(state, native_url="https://live/", fetch=fetch)
    assert "boom" in state.recording_status
    rec.zero_epoch = 1.0
    await keep(state)
    assert state.recording_status == "ready" and state.recording_error is None
    rec.failures = recording.MAX_FAILURES
    assert "stopped answering" in state.recording_status
    await keep(state)
    assert state.recording is None and "stopped answering" in state.recording_status
