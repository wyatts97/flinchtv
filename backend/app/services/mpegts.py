"""MPEG-TS surgery: just enough to splice live sources into one stream.

Jellyfin's ffmpeg reads a live channel as one continuous transport stream, and
the things that freeze it are all things a splice can introduce: timestamps that
jump or run backwards, a picture that changes size, a program table that changes
under it. `services.splice` uses these helpers to make every seam invisible -
re-stamping timestamps so they run on, keeping one set of PIDs and one program
table for the whole stream, and continuity counters that never skip.

No decoding and no encoding happens here. A Twitch segment's own bytes go out
unchanged apart from header fields, and the only media this module ever makes up
is a frozen copy of a frame the stream already sent (see `pes_packet`).
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field

PACKET_SIZE = 188
SYNC_BYTE = 0x47
PAT_PID = 0x0000
NULL_PID = 0x1FFF
CLOCK_HZ = 90_000
PTS_WRAP = 1 << 33

# Header bytes reduced to one flag each, for `_marked_packets`.
_UNIT_START = bytes(1 if byte & 0x40 else 0 for byte in range(256))
_ADAPTATION = bytes(1 if byte & 0x20 else 0 for byte in range(256))

VIDEO_STREAM_TYPES = frozenset({0x01, 0x02, 0x10, 0x1B, 0x24})
AUDIO_STREAM_TYPES = frozenset({0x03, 0x04, 0x0F, 0x11, 0x81})

# H.264 nal_unit_type of an IDR slice: a frame decodable with nothing before it.
_NAL_IDR = 5

ADTS_SAMPLE_RATES = (
    96000, 88200, 64000, 48000, 44100, 32000, 24000, 22050, 16000, 12000, 11025, 8000, 7350,
)


def wrap(ticks: int) -> int:
    return ticks % PTS_WRAP


def signed_delta(later: int, earlier: int) -> int:
    """`later - earlier` on the 33-bit clock, as the shortest signed distance."""
    delta = (later - earlier) % PTS_WRAP
    return delta - PTS_WRAP if delta >= PTS_WRAP // 2 else delta


# ------------------------------------------------------------------ packets
def iter_packets(data: bytes | bytearray) -> Iterator[int]:
    """Offsets of every whole packet, re-synchronising past any junk."""
    pos = 0
    end = len(data) - PACKET_SIZE
    while pos <= end:
        if data[pos] == SYNC_BYTE:
            yield pos
            pos += PACKET_SIZE
            continue
        # Lost sync: the next sync byte that is followed by another one a
        # packet later, so a 0x47 inside a payload is not mistaken for one.
        nxt = pos + 1
        while nxt <= end and not (
            data[nxt] == SYNC_BYTE
            and (nxt + PACKET_SIZE > end or data[nxt + PACKET_SIZE] == SYNC_BYTE)
        ):
            nxt += 1
        pos = nxt


def _is_aligned(data: bytes | bytearray) -> bool:
    """Whether the data is whole packets back to back, with no junk to skip.

    True of everything Twitch serves, and checked at C speed. It is what lets
    the functions below read one header byte of every packet as a slice instead
    of stepping through a megabyte and a half of video in Python.
    """
    count = len(data) // PACKET_SIZE
    return data[: count * PACKET_SIZE : PACKET_SIZE].count(SYNC_BYTE) == count


def _whole_packets(data: bytes | bytearray) -> bytes | bytearray:
    """`data` as whole packets back to back, dropping any junk between them."""
    if _is_aligned(data):
        return data
    return b"".join(data[pos : pos + PACKET_SIZE] for pos in iter_packets(data))


def _marked_packets(data: bytes | bytearray) -> list[int]:
    """Offsets of the packets that start a unit or have an adaptation field.

    The only ones that can hold a table, a timestamp or a PCR: a few hundred of
    the nine thousand in a 1080p segment. Expects aligned data.
    """
    end = len(data) // PACKET_SIZE * PACKET_SIZE
    starts = data[1:end:PACKET_SIZE].translate(_UNIT_START)
    adapted = data[3:end:PACKET_SIZE].translate(_ADAPTATION)
    marks = int.from_bytes(starts, "big") | int.from_bytes(adapted, "big")
    flags = marks.to_bytes(len(starts), "big")
    found = []
    at = flags.find(1)
    while at >= 0:
        found.append(at * PACKET_SIZE)
        at = flags.find(1, at + 1)
    return found


def packet_pid(data: bytes | bytearray, pos: int) -> int:
    return ((data[pos + 1] & 0x1F) << 8) | data[pos + 2]


def _payload_start(data: bytes | bytearray, pos: int) -> int | None:
    """Where this packet's payload begins, or None when it has none."""
    control = (data[pos + 3] >> 4) & 0x03
    idx = pos + 4
    if control & 0x02:
        idx += 1 + data[idx]
    if not control & 0x01 or idx >= pos + PACKET_SIZE:
        return None
    return idx


def _read_timestamp(data: bytes | bytearray, pos: int) -> int:
    return (
        ((data[pos] >> 1) & 0x07) << 30
        | data[pos + 1] << 22
        | ((data[pos + 2] >> 1) & 0x7F) << 15
        | data[pos + 3] << 7
        | ((data[pos + 4] >> 1) & 0x7F)
    )


def _write_timestamp(buf: bytearray, pos: int, value: int) -> None:
    """Overwrite a 33-bit PES timestamp in place, keeping its prefix and markers."""
    buf[pos] = (buf[pos] & 0xF1) | ((value >> 29) & 0x0E)
    buf[pos + 1] = (value >> 22) & 0xFF
    buf[pos + 2] = ((value >> 14) & 0xFE) | 0x01
    buf[pos + 3] = (value >> 7) & 0xFF
    buf[pos + 4] = ((value << 1) & 0xFE) | 0x01


def _read_pcr(data: bytes | bytearray, pos: int) -> int:
    """The 33-bit PCR base (90kHz); the 27MHz extension is left alone."""
    return (
        data[pos] << 25 | data[pos + 1] << 17 | data[pos + 2] << 9 | data[pos + 3] << 1
    ) | (data[pos + 4] >> 7)


def _write_pcr(buf: bytearray, pos: int, base: int) -> None:
    buf[pos] = (base >> 25) & 0xFF
    buf[pos + 1] = (base >> 17) & 0xFF
    buf[pos + 2] = (base >> 9) & 0xFF
    buf[pos + 3] = (base >> 1) & 0xFF
    buf[pos + 4] = ((base & 1) << 7) | (buf[pos + 4] & 0x7F)


def _pcr_offset(data: bytes | bytearray, pos: int) -> int | None:
    """Offset of this packet's PCR, when its adaptation field carries one."""
    if not (data[pos + 3] >> 4) & 0x02:
        return None
    length = data[pos + 4]
    if length and data[pos + 5] & 0x10:
        return pos + 6
    return None


def _pes_timestamps(data: bytes | bytearray, idx: int, end: int) -> tuple[int | None, int | None]:
    """(PTS offset, DTS offset) of the PES header starting at `idx`, if present."""
    if idx + 14 > end or data[idx : idx + 3] != b"\x00\x00\x01":
        return None, None
    flags = (data[idx + 7] >> 6) & 0x03
    pts = idx + 9 if flags & 0x02 else None
    dts = idx + 14 if flags == 0x03 and idx + 19 <= end else None
    return pts, dts


def video_pes_pts(data: bytes | bytearray, pos: int) -> int | None:
    """The PTS of the video PES starting in this packet, if one does."""
    idx = _payload_start(data, pos)
    if idx is None or idx + 3 >= pos + PACKET_SIZE or not 0xE0 <= data[idx + 3] <= 0xEF:
        return None
    pts, _dts = _pes_timestamps(data, idx, pos + PACKET_SIZE)
    return None if pts is None else _read_timestamp(data, pts)


def shift_timestamps(data: bytes, ticks: int) -> bytes:
    """Shift every PTS, DTS and PCR in a transport stream by `ticks` (90kHz)."""
    out = bytearray(data)
    for pos in iter_packets(out):
        pcr = _pcr_offset(out, pos)
        if pcr is not None:
            _write_pcr(out, pcr, wrap(_read_pcr(out, pcr) + ticks))
        if not out[pos + 1] & 0x40:
            continue
        idx = _payload_start(out, pos)
        if idx is None:
            continue
        pts, dts = _pes_timestamps(out, idx, pos + PACKET_SIZE)
        if pts is not None:
            _write_timestamp(out, pts, wrap(_read_timestamp(out, pts) + ticks))
        if dts is not None:
            _write_timestamp(out, dts, wrap(_read_timestamp(out, dts) + ticks))
    return bytes(out)


# ---------------------------------------------------------------- programs
@dataclass(frozen=True, slots=True)
class Program:
    """The one program in a stream: its tables and its elementary streams."""

    pmt_pid: int
    pcr_pid: int
    # (stream_type, pid), in PMT order.
    streams: tuple[tuple[int, int], ...]
    pat_packet: bytes
    pmt_packet: bytes

    def pid_of(self, kinds: frozenset[int]) -> int | None:
        return next((pid for stream_type, pid in self.streams if stream_type in kinds), None)

    @property
    def video_pid(self) -> int | None:
        return self.pid_of(VIDEO_STREAM_TYPES)

    @property
    def audio_pid(self) -> int | None:
        return self.pid_of(AUDIO_STREAM_TYPES)


def _section(data: bytes | bytearray, pos: int) -> bytes | None:
    """The PSI section starting in this packet (single-packet tables only)."""
    if not data[pos + 1] & 0x40:
        return None
    idx = _payload_start(data, pos)
    if idx is None:
        return None
    start = idx + 1 + data[idx]
    end = pos + PACKET_SIZE
    if start + 3 > end:
        return None
    length = ((data[start + 1] & 0x0F) << 8) | data[start + 2]
    return bytes(data[start : min(start + 3 + length, end)])


def _parse_pat(section: bytes) -> int | None:
    if not section or section[0] != 0x00:
        return None
    for entry in range(8, len(section) - 4 - 3, 4):
        program_number = section[entry] << 8 | section[entry + 1]
        if program_number:
            return ((section[entry + 2] & 0x1F) << 8) | section[entry + 3]
    return None


def _parse_pmt(section: bytes) -> tuple[int, tuple[tuple[int, int], ...]] | None:
    if len(section) < 16 or section[0] != 0x02:
        return None
    pcr_pid = ((section[8] & 0x1F) << 8) | section[9]
    info_length = ((section[10] & 0x0F) << 8) | section[11]
    streams = []
    pos = 12 + info_length
    end = len(section) - 4
    while pos + 5 <= end:
        stream_type = section[pos]
        pid = ((section[pos + 1] & 0x1F) << 8) | section[pos + 2]
        es_info = ((section[pos + 3] & 0x0F) << 8) | section[pos + 4]
        streams.append((stream_type, pid))
        pos += 5 + es_info
    return pcr_pid, tuple(streams)


# ------------------------------------------------------------------ scanning
@dataclass(slots=True)
class SegmentScan:
    """What one source segment holds, as far as splicing it needs to know."""

    program: Program | None = None
    # Earliest presentation time of anything in the segment.
    first_pts: int | None = None
    # Earliest presentation time of its video, and of its audio. Not the same:
    # with B-frames a segment's first picture is shown a frame or two after its
    # audio starts, and a splice has to line up each stream with itself.
    video_pts: int | None = None
    audio_pts: int | None = None
    # The elementary-stream bytes of its first IDR access unit: a picture that
    # decodes on its own, which a hold can show for as long as it has to.
    keyframe: bytes | None = None
    # The first ADTS header on the audio stream (sample rate, channels).
    adts_header: bytes | None = None
    pcr_values: list[int] = field(default_factory=list)


def _has_idr(es: bytes) -> bool:
    pos = es.find(b"\x00\x00\x01")
    while pos >= 0 and pos + 3 < len(es):
        if es[pos + 3] & 0x1F == _NAL_IDR:
            return True
        pos = es.find(b"\x00\x00\x01", pos + 3)
    return False


# NAL units that open an access unit ahead of its slices: SEI, SPS, PPS and
# the access unit delimiter.
_AU_PREFIX_NALS = frozenset({6, 7, 8, 9})
_SLICE_NALS = frozenset({1, _NAL_IDR})


def _nal_units(es: bytes | bytearray) -> list[tuple[int, int]]:
    """(where its start code begins, where its header byte is) for each NAL unit."""
    units = []
    pos = es.find(b"\x00\x00\x01")
    while pos >= 0 and pos + 3 < len(es):
        start = pos - 1 if pos > 0 and es[pos - 1] == 0 else pos
        units.append((start, pos + 3))
        pos = es.find(b"\x00\x00\x01", pos + 3)
    return units


def keyframe_access_unit(es: bytes | bytearray, *, complete: bool) -> bytes | None:
    """The first access unit holding an IDR picture, cut on H.264's own boundaries.

    Not on PES boundaries: Twitch's muxer does not align the two, and the last
    bytes of a frame routinely travel at the head of the next frame's PES. A
    keyframe cut at the PES boundary is short by those bytes, and decodes with
    its bottom rows missing.

    `complete` says `es` runs to the end of the stream, so an access unit with
    nothing after it ends there. Otherwise None until the next one has started.
    """
    units = _nal_units(es)
    idr = next((i for i, (_s, h) in enumerate(units) if es[h] & 0x1F == _NAL_IDR), None)
    if idr is None:
        return None
    first = idr
    while first > 0 and es[units[first - 1][1]] & 0x1F in _AU_PREFIX_NALS:
        first -= 1
    end = None
    for start, header in units[idr + 1 :]:
        kind = es[header] & 0x1F
        # A slice whose first_mb_in_slice is 0 (its first bit set) is a new
        # picture; any delimiter, SPS, PPS or SEI after the slices opens one.
        if kind in _AU_PREFIX_NALS or (
            kind in _SLICE_NALS and header + 1 < len(es) and es[header + 1] & 0x80
        ):
            end = start
            break
    if end is None:
        if not complete:
            return None
        end = len(es)
    return bytes(es[units[first][0] : end])


def _pes_payload(pes: bytes) -> bytes:
    if len(pes) < 9 or pes[:3] != b"\x00\x00\x01":
        return b""
    return pes[9 + pes[8] :]


def _scan_order(data: bytes | bytearray, scan: SegmentScan) -> Iterator[int]:
    """Offsets of the packets `scan` still has something to learn from.

    Every one until its keyframe is whole. After that the middle of a frame has
    nothing more to say, and that is nearly all of them.
    """
    pos = 0
    end = len(data) - PACKET_SIZE
    while pos <= end and scan.keyframe is None:
        yield pos
        pos += PACKET_SIZE
    if pos <= end:
        for marked in _marked_packets(data):
            if marked >= pos:
                yield marked


def scan_segment(data: bytes) -> SegmentScan:
    """Read a segment's program, first timestamp, first keyframe and audio format."""
    scan = SegmentScan()
    pmt_pid: int | None = None
    pat_packet: bytes | None = None
    reference: int | None = None
    # Earliest timestamps as signed distances from `reference`, so a segment
    # that straddles the 33-bit wrap still has a meaningful minimum.
    earliest: dict[str, int] = {}
    video_pid: int | None = None
    audio_pid: int | None = None
    # The video elementary stream, gathered only until the first keyframe's
    # access unit is known to be whole.
    video_es = bytearray()

    data = _whole_packets(data)
    for pos in _scan_order(data, scan):
        pid = packet_pid(data, pos)
        if pid == PAT_PID:
            section = _section(data, pos)
            found = _parse_pat(section) if section else None
            if found is not None:
                pmt_pid = found
                pat_packet = bytes(data[pos : pos + PACKET_SIZE])
            continue
        if pid == pmt_pid and scan.program is None:
            section = _section(data, pos)
            parsed = _parse_pmt(section) if section else None
            if parsed is not None and pat_packet is not None:
                scan.program = Program(
                    pmt_pid=pmt_pid,
                    pcr_pid=parsed[0],
                    streams=parsed[1],
                    pat_packet=pat_packet,
                    pmt_packet=bytes(data[pos : pos + PACKET_SIZE]),
                )
                video_pid = scan.program.video_pid
                audio_pid = scan.program.audio_pid
            continue

        pcr = _pcr_offset(data, pos)
        if pcr is not None:
            scan.pcr_values.append(_read_pcr(data, pcr))

        idx = _payload_start(data, pos)
        if idx is None:
            continue
        unit_start = bool(data[pos + 1] & 0x40)
        if unit_start:
            pts, _dts = _pes_timestamps(data, idx, pos + PACKET_SIZE)
            if pts is not None:
                value = _read_timestamp(data, pts)
                if reference is None:
                    reference = value
                delta = signed_delta(value, reference)
                kind = "video" if pid == video_pid else "audio" if pid == audio_pid else "other"
                for name in ("any", kind):
                    earliest[name] = min(earliest.get(name, delta), delta)
            if pid == audio_pid and scan.adts_header is None:
                es = _pes_payload(bytes(data[idx : pos + PACKET_SIZE]))
                if len(es) >= 7 and es[0] == 0xFF and es[1] & 0xF0 == 0xF0:
                    scan.adts_header = es[:7]
        if pid == video_pid and scan.keyframe is None:
            if unit_start:
                # Each new PES can be the one carrying the next picture's
                # start, which is what closes the keyframe's access unit.
                if video_es:
                    scan.keyframe = keyframe_access_unit(video_es, complete=False)
                if data[idx : idx + 3] == b"\x00\x00\x01" and idx + 9 <= pos + PACKET_SIZE:
                    idx += 9 + data[idx + 8]
            if scan.keyframe is None and idx < pos + PACKET_SIZE:
                video_es += data[idx : pos + PACKET_SIZE]
    if scan.keyframe is None and video_es:
        scan.keyframe = keyframe_access_unit(video_es, complete=True)

    if reference is not None:
        scan.first_pts = wrap(reference + earliest["any"])
        if "video" in earliest:
            scan.video_pts = wrap(reference + earliest["video"])
        if "audio" in earliest:
            scan.audio_pts = wrap(reference + earliest["audio"])
    return scan


# ------------------------------------------------------------------ writing
def _encode_timestamp(prefix: int, value: int) -> bytes:
    return bytes(
        (
            (prefix << 4) | (((value >> 30) & 0x07) << 1) | 0x01,
            (value >> 22) & 0xFF,
            (((value >> 15) & 0x7F) << 1) | 0x01,
            (value >> 7) & 0xFF,
            ((value & 0x7F) << 1) | 0x01,
        )
    )


def pes_packet(stream_id: int, payload: bytes, pts: int, dts: int | None = None) -> bytes:
    """A complete PES packet carrying `payload` at the given timestamps."""
    if dts is None:
        header_data = _encode_timestamp(0x2, pts)
        flags = 0x80
    else:
        header_data = _encode_timestamp(0x3, pts) + _encode_timestamp(0x1, dts)
        flags = 0xC0
    length = 3 + len(header_data) + len(payload)
    # Zero means "unbounded", which only video may use, for a frame too big for
    # the 16-bit field.
    declared = length if length <= 0xFFFF else 0
    return (
        b"\x00\x00\x01"
        + bytes((stream_id, declared >> 8, declared & 0xFF, 0x84, flags, len(header_data)))
        + header_data
        + payload
    )


def _encode_pcr(base: int) -> bytes:
    return bytes(
        (
            (base >> 25) & 0xFF,
            (base >> 17) & 0xFF,
            (base >> 9) & 0xFF,
            (base >> 1) & 0xFF,
            ((base & 1) << 7) | 0x7E,
            0x00,
        )
    )


def packetize(pid: int, pes: bytes, *, pcr: int | None = None, random_access: bool = False) -> bytes:
    """Split a PES packet into transport packets on `pid`.

    Continuity counters are left at zero: whoever assembles the output stream
    numbers every packet in one place (see `ContinuityCounter`). An empty `pes`
    makes one adaptation-only packet, for carrying a PCR on a PID of its own.
    """
    if not pes:
        adaptation = bytearray((0x10 if pcr is not None else 0x00,))
        if pcr is not None:
            adaptation += _encode_pcr(pcr)
        adaptation += b"\xff" * (PACKET_SIZE - 5 - len(adaptation))
        return bytes((SYNC_BYTE, (pid >> 8) & 0x1F, pid & 0xFF, 0x20, len(adaptation))) + adaptation
    out = bytearray()
    pos = 0
    first = True
    while first or pos < len(pes):
        adaptation: bytearray | None = None
        if first and (pcr is not None or random_access):
            flags = (0x40 if random_access else 0x00) | (0x10 if pcr is not None else 0x00)
            adaptation = bytearray((flags,))
            if pcr is not None:
                adaptation += _encode_pcr(pcr)
        room = PACKET_SIZE - 4 - (1 + len(adaptation) if adaptation is not None else 0)
        chunk = pes[pos : pos + room]
        if len(chunk) < room:
            stuffing = room - len(chunk)
            if adaptation is None:
                # A one-byte adaptation field is just its own (zero) length.
                adaptation = bytearray() if stuffing == 1 else bytearray((0x00,)) + b"\xff" * (stuffing - 2)
            else:
                adaptation += b"\xff" * stuffing
        control = 0x30 if adaptation is not None else 0x10
        out += bytes((SYNC_BYTE, (0x40 if first else 0x00) | (pid >> 8) & 0x1F, pid & 0xFF, control))
        if adaptation is not None:
            out.append(len(adaptation))
            out += adaptation
        out += chunk
        pos += len(chunk)
        first = False
    return bytes(out)


class ContinuityCounter:
    """Number every packet of the output stream, per PID, without a gap.

    Each source numbers its own packets, so the first packet after a splice
    would otherwise skip or repeat a count - which ffmpeg reports as lost data
    and may discard.
    """

    def __init__(self) -> None:
        self._next: dict[int, int] = {}

    def apply(self, buf: bytearray) -> None:
        if _is_aligned(buf):
            self._apply_aligned(buf)
            return
        for pos in iter_packets(buf):
            pid = packet_pid(buf, pos)
            if pid == NULL_PID:
                continue
            has_payload = bool((buf[pos + 3] >> 4) & 0x01)
            nxt = self._next.get(pid, 0)
            # A packet without payload repeats the previous count.
            counter = nxt if has_payload else (nxt - 1) & 0x0F
            buf[pos + 3] = (buf[pos + 3] & 0xF0) | counter
            if has_payload:
                self._next[pid] = (nxt + 1) & 0x0F

    def _apply_aligned(self, buf: bytearray) -> None:
        """The same numbering, over one header byte of every packet at a time."""
        end = len(buf) // PACKET_SIZE * PACKET_SIZE
        controls = bytearray(buf[3:end:PACKET_SIZE])
        upcoming = self._next
        current = NULL_PID
        nxt = 0
        for i, (high, low, control) in enumerate(
            zip(buf[1:end:PACKET_SIZE], buf[2:end:PACKET_SIZE], controls, strict=True)
        ):
            pid = (high & 0x1F) << 8 | low
            if pid != current:
                # Packets of one stream come in long runs: look its count up
                # once for each rather than once a packet.
                if current != NULL_PID:
                    upcoming[current] = nxt
                current = pid
                nxt = upcoming.get(pid, 0)
            if pid == NULL_PID:
                continue
            if control & 0x10:
                controls[i] = control & 0xF0 | nxt
                nxt = nxt + 1 & 0x0F
            else:
                controls[i] = control & 0xF0 | nxt - 1 & 0x0F
        if current != NULL_PID:
            upcoming[current] = nxt
        buf[3:end:PACKET_SIZE] = controls


def remux(
    data: bytes,
    *,
    program_pids: frozenset[int],
    pid_map: dict[int, int],
    ticks: int,
) -> tuple[bytearray, int | None]:
    """Re-stamp a source segment onto the output stream's PIDs and clock.

    Drops the segment's own PAT and PMT (`program_pids`) - the output carries
    one table of its own - and any stream the output does not have. Returns
    the packets and the last PCR they carry, re-stamped.
    """
    data = _whole_packets(data)
    end = len(data) // PACKET_SIZE * PACKET_SIZE
    targets = {pid: to for pid, to in pid_map.items() if pid not in program_pids}
    pids = [
        (high & 0x1F) << 8 | low
        for high, low in zip(data[1:end:PACKET_SIZE], data[2:end:PACKET_SIZE], strict=True)
    ]

    # Copied in runs of packets to keep, which is the whole segment bar a few
    # tables, rather than one packet at a time.
    out = bytearray()
    run: int | None = None
    for i, pid in enumerate(pids):
        if pid in targets:
            if run is None:
                run = i
        elif run is not None:
            out += data[run * PACKET_SIZE : i * PACKET_SIZE]
            run = None
    if run is not None:
        out += data[run * PACKET_SIZE : end]

    if any(pid != to for pid, to in targets.items()):
        mapped = [targets[pid] for pid in pids if pid in targets]
        out[1::PACKET_SIZE] = bytes(
            (high & 0xE0) | (to >> 8) & 0x1F
            for high, to in zip(out[1::PACKET_SIZE], mapped, strict=True)
        )
        out[2::PACKET_SIZE] = bytes(to & 0xFF for to in mapped)

    last_pcr: int | None = None
    # Only a packet that starts a frame or has an adaptation field can carry a
    # timestamp or a PCR.
    for pos in _marked_packets(out):
        pcr = _pcr_offset(out, pos)
        if pcr is not None:
            value = wrap(_read_pcr(out, pcr) + ticks)
            if ticks:
                _write_pcr(out, pcr, value)
            last_pcr = value
        if ticks and out[pos + 1] & 0x40:
            idx = _payload_start(out, pos)
            if idx is not None:
                pts, dts = _pes_timestamps(out, idx, pos + PACKET_SIZE)
                if pts is not None:
                    _write_timestamp(out, pts, wrap(_read_timestamp(out, pts) + ticks))
                if dts is not None:
                    _write_timestamp(out, dts, wrap(_read_timestamp(out, dts) + ticks))
    return out, last_pcr


# --------------------------------------------------------------------- audio
def adts_frames(es: bytes) -> list[bytes]:
    """Split an ADTS elementary stream into whole frames."""
    frames = []
    pos = 0
    while pos + 7 <= len(es):
        if es[pos] != 0xFF or es[pos + 1] & 0xF0 != 0xF0:
            break
        length = ((es[pos + 3] & 0x03) << 11) | (es[pos + 4] << 3) | (es[pos + 5] >> 5)
        if length < 7 or pos + length > len(es):
            break
        frames.append(es[pos : pos + length])
        pos += length
    return frames


def adts_sample_rate(header: bytes) -> int | None:
    index = (header[2] >> 2) & 0x0F
    return ADTS_SAMPLE_RATES[index] if index < len(ADTS_SAMPLE_RATES) else None


def adts_channels(header: bytes) -> int:
    return ((header[2] & 0x01) << 2) | (header[3] >> 6)


def with_sample_rate(frame: bytes, header: bytes) -> bytes:
    """`frame` with its ADTS sample rate set to the one in `header`."""
    patched = bytearray(frame)
    patched[2] = (patched[2] & 0xC3) | (header[2] & 0x3C)
    return bytes(patched)


def elementary_stream(data: bytes, pid: int) -> list[bytes]:
    """The PES payloads carried on one PID, in order."""
    payloads: list[bytes] = []
    current: bytearray | None = None
    for pos in iter_packets(data):
        if packet_pid(data, pos) != pid:
            continue
        idx = _payload_start(data, pos)
        if idx is None:
            continue
        if data[pos + 1] & 0x40:
            if current is not None:
                payloads.append(_pes_payload(bytes(current)))
            current = bytearray()
        if current is not None:
            current += data[idx : pos + PACKET_SIZE]
    if current is not None:
        payloads.append(_pes_payload(bytes(current)))
    return payloads
