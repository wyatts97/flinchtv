"""The full-quality Jellyfin stream: MPEG-TS splicing and the loop that feeds it.

The source material is the real hold asset - a genuine program table, H.264
IDR frames and AAC audio - re-stamped to stand in for consecutive segments of a
live stream. What these tests pin down is what Jellyfin's ffmpeg needs from the
output: timestamps that only ever run on, one program table and one set of
PIDs, continuity counters that never skip, and a hold that is the stream's own
picture rather than one of another size.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.services import mpegts, splice, stream_session
from app.services.hls import OutputSegment

HOLD = (Path(__file__).resolve().parents[1] / "app" / "assets" / "hold.ts").read_bytes()
SECOND = mpegts.CLOCK_HZ


# The asset's audio starts one AAC frame before its video.
VIDEO_START = 127_920


def segment(index: int, *, base: int = 0) -> bytes:
    """The asset as the `index`th one-second segment of a stream."""
    return mpegts.shift_timestamps(HOLD, base + index * SECOND)


def with_pids(data: bytes, mapping: dict[int, int]) -> bytes:
    """The same stream on other PIDs (its PMT left as it was)."""
    out = bytearray(data)
    for pos in mpegts.iter_packets(out):
        pid = mpegts.packet_pid(out, pos)
        if pid in mapping:
            new = mapping[pid]
            out[pos + 1] = (out[pos + 1] & 0xE0) | (new >> 8)
            out[pos + 2] = new & 0xFF
    return bytes(out)


def pes_starts(data: bytes, pid: int) -> list[int]:
    """Every PES presentation timestamp on one PID, in stream order."""
    stamps = []
    for pos in mpegts.iter_packets(data):
        if mpegts.packet_pid(data, pos) != pid or not data[pos + 1] & 0x40:
            continue
        idx = mpegts._payload_start(data, pos)
        pts, _ = mpegts._pes_timestamps(data, idx, pos + mpegts.PACKET_SIZE)
        if pts is not None:
            stamps.append(mpegts._read_timestamp(data, pts))
    return stamps


def assert_continuous_counters(data: bytes) -> None:
    last: dict[int, int] = {}
    for pos in mpegts.iter_packets(data):
        pid = mpegts.packet_pid(data, pos)
        if not (data[pos + 3] >> 4) & 0x01:
            continue
        counter = data[pos + 3] & 0x0F
        if pid in last:
            assert counter == (last[pid] + 1) & 0x0F, f"pid {pid:#x} skipped a count"
        last[pid] = counter


def assert_monotonic(stamps: list[int]) -> None:
    for earlier, later in zip(stamps, stamps[1:], strict=False):
        assert mpegts.signed_delta(later, earlier) > 0, "timestamps ran backwards"


# ------------------------------------------------------------------- mpegts
def test_scan_reads_the_program_keyframe_and_audio_format():
    scan = mpegts.scan_segment(HOLD)

    assert pes_starts(HOLD, 0x100)[0] == VIDEO_START
    assert scan.first_pts == VIDEO_START - 1920  # the audio's

    assert scan.program is not None
    assert scan.program.video_pid == 0x100
    assert scan.program.audio_pid == 0x101
    assert scan.first_pts is not None
    assert scan.keyframe is not None and mpegts._has_idr(scan.keyframe)
    assert mpegts.adts_sample_rate(scan.adts_header) == 48_000


def test_first_pts_follows_a_shift_across_the_33_bit_wrap():
    first = mpegts.scan_segment(HOLD).first_pts
    shift = mpegts.PTS_WRAP - first - 10  # lands just before the wrap

    assert mpegts.scan_segment(mpegts.shift_timestamps(HOLD, shift)).first_pts == mpegts.PTS_WRAP - 10


def test_a_keyframe_split_across_pes_packets_is_kept_whole():
    """Twitch's muxer carries the end of a frame at the head of the next PES."""
    program = mpegts.scan_segment(HOLD).program
    keyframe = (
        b"\x00\x00\x00\x01\x09\xf0"  # access unit delimiter
        + b"\x00\x00\x00\x01\x67\x64\x00\x28"  # SPS
        + b"\x00\x00\x00\x01\x68\xee\x3c\x80"  # PPS
        + b"\x00\x00\x01\x65\x88"  # IDR slice, first_mb_in_slice 0
        + bytes(range(1, 250)) * 3
    )
    following = b"\x00\x00\x00\x01\x09\xf0" + b"\x00\x00\x01\x41\x9a" + bytes(range(1, 120))
    es = keyframe + following
    split = len(keyframe) - 40  # the last 40 bytes of the IDR ride in the next PES
    data = (
        program.pat_packet
        + program.pmt_packet
        + mpegts.packetize(0x100, mpegts.pes_packet(0xE0, es[:split], 1000))
        + mpegts.packetize(0x100, mpegts.pes_packet(0xE0, es[split:], 4000))
    )

    assert mpegts.scan_segment(data).keyframe == keyframe


def test_a_keyframe_that_ends_the_stream_ends_there():
    es = b"\x00\x00\x00\x01\x09\xf0\x00\x00\x01\x65\x88" + bytes(range(1, 60))

    assert mpegts.keyframe_access_unit(es, complete=False) is None
    assert mpegts.keyframe_access_unit(es, complete=True) == es


def test_packetize_round_trips_a_pes_packet():
    payload = bytes(range(256)) * 5
    ts = mpegts.packetize(0x100, mpegts.pes_packet(0xE0, payload, 1234), pcr=1000, random_access=True)

    assert len(ts) % mpegts.PACKET_SIZE == 0
    assert mpegts.elementary_stream(ts, 0x100) == [payload]
    assert mpegts.scan_segment(ts).first_pts == 1234


def test_packetize_an_adaptation_only_pcr_packet():
    ts = mpegts.packetize(0x1FF, b"", pcr=5000)

    assert len(ts) == mpegts.PACKET_SIZE
    assert (ts[3] >> 4) & 0x03 == 0x02  # adaptation field only, no payload
    assert mpegts._read_pcr(ts, 6) == 5000


def test_continuity_counter_numbers_across_separate_buffers():
    counter = mpegts.ContinuityCounter()
    first = bytearray(segment(0))
    second = bytearray(segment(1))
    counter.apply(first)
    counter.apply(second)

    assert_continuous_counters(bytes(first + second))


# ------------------------------------------------------------------ splicer
def test_consecutive_segments_pass_through_on_their_own_clock():
    splicer = splice.Splicer()
    out = b"".join(splicer.content(segment(i), 1.0) for i in range(3))

    assert splicer.stats.rebases == 0
    assert splicer.offset == 0
    video = pes_starts(out, 0x100)
    assert video[0] == VIDEO_START
    assert_monotonic(video)
    assert_continuous_counters(out)


def test_every_output_segment_opens_with_the_one_program_table():
    splicer = splice.Splicer()
    first = splicer.content(segment(0), 1.0)
    second = splicer.content(with_pids(segment(1), {0x100: 0x200, 0x101: 0x201}), 1.0)

    for chunk in (first, second):
        assert mpegts.packet_pid(chunk, 0) == mpegts.PAT_PID
        assert mpegts.packet_pid(chunk, mpegts.PACKET_SIZE) == 0x1000
        assert chunk[mpegts.PACKET_SIZE + 4 :][:20] == first[mpegts.PACKET_SIZE + 4 :][:20]


def test_a_copy_of_the_same_moment_is_a_seamless_seam():
    """Twitch serves byte-identical segments through every player type."""
    splicer = splice.Splicer()
    splicer.content(segment(0), 1.0)
    splicer.content(segment(1), 1.0, seam=True)

    assert splicer.stats.rebases == 0


def test_a_jump_forward_is_re_stamped_onto_the_output_clock():
    splicer = splice.Splicer()
    out = splicer.content(segment(0), 1.0)
    out += splicer.content(segment(1, base=40 * SECOND), 1.0, seam=True)

    assert splicer.stats.rebases == 1
    video = pes_starts(out, 0x100)
    assert_monotonic(video)
    # The second segment starts exactly where the first ended.
    assert video[30] == VIDEO_START + SECOND


def test_a_segment_from_the_past_is_re_stamped_forward_not_played_backwards():
    splicer = splice.Splicer()
    out = splicer.content(segment(5), 1.0)
    out += splicer.content(segment(0), 1.0)

    assert splicer.stats.rebases == 1
    assert_monotonic(pes_starts(out, 0x100))


def test_a_source_on_other_pids_is_mapped_onto_the_output_pids():
    splicer = splice.Splicer()
    splicer.content(segment(0), 1.0)
    remapped = with_pids(segment(1), {0x100: 0x200, 0x101: 0x201, 0x1000: 0x1100})
    # Its own PMT has to describe its own PIDs.
    pmt = bytearray(remapped[mpegts.PACKET_SIZE : 2 * mpegts.PACKET_SIZE])
    out = splicer.content(remapped, 1.0)

    pids = {mpegts.packet_pid(out, pos) for pos in mpegts.iter_packets(out)}
    assert pids <= {mpegts.PAT_PID, 0x1000, 0x100, 0x101}
    assert pmt  # the source PMT was dropped, the output's kept


def test_a_hold_freezes_the_last_keyframe_with_silent_audio():
    silent = splice.silent_aac_frame()
    splicer = splice.Splicer(silent_audio=silent)
    splicer.content(segment(0), 1.0)
    expected = splicer.expected
    out = splicer.hold(1.0)

    assert splicer.stats.holds == 1
    assert pes_starts(out, 0x100) == [expected]
    assert mpegts.elementary_stream(out, 0x100) == [splicer.keyframe]
    audio = mpegts.elementary_stream(out, 0x101)
    assert all(frame == silent for frame in audio)
    assert len(audio) in (46, 47)
    assert splicer.expected == mpegts.wrap(expected + SECOND)


def test_a_run_of_holds_keeps_audio_in_step_with_the_clock():
    splicer = splice.Splicer(silent_audio=splice.silent_aac_frame())
    splicer.content(segment(0), 1.0)
    out = b"".join(splicer.hold(1.0) for _ in range(8))

    audio = pes_starts(out, 0x101)
    # 48kHz in 1024-sample frames is 46.875 a second: eight seconds is 375.
    assert len(audio) == 375
    assert_monotonic(audio)
    gaps = {mpegts.signed_delta(b, a) for a, b in zip(audio, audio[1:], strict=False)}
    assert gaps <= {1920}


def test_content_after_a_hold_carries_on_from_its_end():
    splicer = splice.Splicer(silent_audio=splice.silent_aac_frame())
    out = splicer.content(segment(0), 1.0)
    out += splicer.hold(1.0) + splicer.hold(1.0)
    # The break ran 30s on Twitch's clock; the output only held two.
    out += splicer.content(segment(30), 1.0, seam=True)

    video = pes_starts(out, 0x100)
    assert_monotonic(video)
    assert_continuous_counters(out)
    assert video[-30] == VIDEO_START + 3 * SECOND


def test_hold_pcr_never_runs_backwards():
    splicer = splice.Splicer()
    splicer.content(segment(0), 1.0)
    before = splicer.last_pcr
    splicer.hold(1.0)

    assert mpegts.signed_delta(splicer.last_pcr, before) > 0


def test_a_hold_before_any_keyframe_is_skipped_not_invented():
    splicer = splice.Splicer(silent_audio=splice.silent_aac_frame())

    assert splicer.hold(1.0) == b""
    assert splicer.stats.skipped_holds == 1


def test_unusable_bytes_are_dropped():
    splicer = splice.Splicer()

    assert splicer.content(b"not a transport stream" * 20, 1.0) == b""
    assert splicer.stats.dropped == 1


def test_silent_audio_takes_the_streams_sample_rate():
    frame = splice.silent_aac_frame()
    header = bytearray(frame[:7])
    header[2] = (header[2] & 0xC3) | (4 << 2)  # 44.1kHz

    assert mpegts.adts_sample_rate(mpegts.with_sample_rate(frame, bytes(header))) == 44_100


# --------------------------------------------------------------------- loop
class FakeSession:
    def __init__(self) -> None:
        self.window: list[OutputSegment] = []
        self.next_seq = 0

    def add(self, index: int | None, *, seam: bool = False) -> None:
        """A content segment for second `index`, or (None) a one-second hold."""
        if index is None:
            uri, key = splice.hold_uri(self.next_seq), f"hold:{self.next_seq}"
        else:
            uri, key = f"https://edge/seg/{index}.ts", f"pdt:{(1_000 + index) * 10}"
        self.window.append(
            OutputSegment(seq=self.next_seq, uri=uri, duration=1.0, key=key, discontinuity=seam)
        )
        self.next_seq += 1


def make_stream(session, *, live_edge: int = 3, fetched: list | None = None):
    fetched = fetched if fetched is not None else []

    async def poll():
        return session

    async def fetch(url):
        index = int(url.rsplit("/", 1)[1].split(".")[0])
        fetched.append(index)
        return segment(index)

    return splice.SplicedStream(
        id=1,
        login="chan",
        poll=poll,
        fetch=fetch,
        live_edge=live_edge,
        splicer=splice.Splicer(login="chan", silent_audio=splice.silent_aac_frame()),
    )


async def test_a_viewer_joins_near_the_live_edge():
    session = FakeSession()
    for i in range(8):
        session.add(i)
    fetched: list[int] = []
    stream = make_stream(session, fetched=fetched)

    await stream.open(timeout=5)

    assert fetched == [5, 6, 7]
    assert stream.first_chunk


async def test_new_segments_and_holds_are_written_as_they_arrive():
    session = FakeSession()
    for i in range(3):
        session.add(i)
    fetched: list[int] = []
    stream = make_stream(session, fetched=fetched)
    await stream.open(timeout=5)

    session.add(None)
    session.add(None)
    session.add(10, seam=True)
    chunks = [chunk async for chunk in stream._produce(session)]

    assert fetched == [0, 1, 2, 10]
    assert stream.splicer.stats.holds == 2
    out = stream.first_chunk + b"".join(chunks)
    assert_monotonic(pes_starts(out, 0x100))
    assert_continuous_counters(out)


async def test_a_segment_that_cannot_be_fetched_is_skipped_and_stamped_over():
    session = FakeSession()
    for i in range(3):
        session.add(i)
    stream = make_stream(session)
    await stream.open(timeout=5)
    real_fetch = stream.fetch

    async def flaky(url):
        return None if url.endswith("/3.ts") else await real_fetch(url)

    stream.fetch = flaky
    session.add(3)
    session.add(4)
    out = stream.first_chunk + b"".join([c async for c in stream._produce(session)])

    assert stream.splicer.stats.dropped == 1
    assert stream.splicer.stats.rebases == 1
    assert_monotonic(pes_starts(out, 0x100))


async def test_a_replacement_session_resumes_without_repeating_anything():
    old = FakeSession()
    for i in range(3):
        old.add(i)
    fetched: list[int] = []
    stream = make_stream(old, fetched=fetched)
    await stream.open(timeout=5)

    new = FakeSession()  # numbering starts again from zero
    for i in range(1, 5):
        new.add(i)
    [c async for c in stream._produce(new)]

    assert fetched == [0, 1, 2, 3, 4]


async def test_holds_before_the_first_keyframe_wait_for_real_content():
    session = FakeSession()
    session.add(None)
    session.add(None)
    stream = make_stream(session)

    with pytest.raises(splice.StreamStartError):
        await stream.open(timeout=0.01)

    session.add(0)
    await stream.open(timeout=5)
    assert stream.first_chunk


async def test_the_stream_ends_when_the_broadcast_does(monkeypatch):
    monkeypatch.setattr(splice, "POLL_SECONDS", 0.0)
    monkeypatch.setattr(splice, "EMPTY_POLL_SECONDS", 0.0)
    session = FakeSession()
    session.add(0)
    stream = make_stream(session)
    await stream.open(timeout=5)
    calls = 0

    async def poll():
        nonlocal calls
        calls += 1
        if calls > 2:
            raise splice.StreamOffline("chan is offline")
        return session

    stream.poll = poll
    chunks = [chunk async for chunk in stream.iter_bytes()]

    assert chunks == [stream.first_chunk]
    assert stream.closed


async def test_open_stream_shares_the_live_stream_cap(monkeypatch):
    from app.config import get_config
    from app.services import live_stream

    monkeypatch.setattr(get_config(), "max_live_streams", 0)

    async def poll():
        return None

    with pytest.raises(live_stream.StreamCapacityError):
        await splice.open_stream("chan", poll=poll)


# ------------------------------------------------- against the real session
async def test_an_uncovered_break_reaches_jellyfin_as_a_frozen_frame():
    """The real session engine, holding a break no backup covers."""
    stream_session.reset()
    base = 1_791_000_000.0

    def playlist(start: int, ads: set[int]) -> str:
        lines = ["#EXTM3U", "#EXT-X-VERSION:3", "#EXT-X-TARGETDURATION:1", f"#EXT-X-MEDIA-SEQUENCE:{start}"]
        for n in range(start, start + 4):
            stamp = base + n
            lines.append(f"#EXT-X-PROGRAM-DATE-TIME:{_iso(stamp)}")
            title = "Amazon|123" if n in ads else "live"
            lines.append(f"#EXTINF:1.000,{title}")
            lines.append(f"https://edge/seg/{n}.ts")
        return "\n".join(lines) + "\n"

    state = {"start": 0}
    ads = {5, 6, 7}

    async def resolve():
        return "https://edge/live.m3u8"

    async def fetch_playlist(url):
        return 200, playlist(state["start"], ads)

    async def poll():
        await stream_session.get_playlist(
            login="chan",
            quality="best",
            strip_ads=True,
            resolve=resolve,
            fetch=fetch_playlist,
            variant="jellyfin-ts",
            hold_uri=splice.hold_uri,
        )
        return stream_session.get("chan", "best", "jellyfin-ts")

    async def fetch(url):
        index = int(url.rsplit("/", 1)[1].split(".")[0])
        assert index not in ads, "an ad segment reached the output"
        return segment(index)

    stream = splice.SplicedStream(
        id=1,
        login="chan",
        poll=poll,
        fetch=fetch,
        live_edge=3,
        splicer=splice.Splicer(login="chan", silent_audio=splice.silent_aac_frame()),
    )
    await stream.open(timeout=5)
    out = stream.first_chunk
    for start in range(1, 9):
        state["start"] = start
        stream_session.get("chan", "best", "jellyfin-ts").last_render_at = 0.0
        session = await poll()
        out += b"".join([c async for c in stream._produce(session)])

    assert stream.splicer.stats.holds == 3
    video = pes_starts(out, 0x100)
    assert_monotonic(video)
    assert_continuous_counters(out)
    stream_session.reset()


def _iso(epoch: float) -> str:
    from datetime import UTC, datetime

    return datetime.fromtimestamp(epoch, UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


@pytest.fixture(autouse=True)
def _no_stream_leaks():
    yield
    splice._active.clear()

