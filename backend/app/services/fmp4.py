"""Just enough fragmented MP4 to serve our own hold clip.

A few Twitch channels are delivered as fragmented MP4 rather than MPEG-TS. A
player cannot change between the two in the middle of a stream, so a hold on
such a channel has to be MP4 as well: an initialization section, named by
`#EXT-X-MAP`, and fragments that each say where on the timeline they start.
"""

from __future__ import annotations

from collections.abc import Iterator

_CONTAINERS = frozenset({b"moov", b"trak", b"mdia", b"moof", b"traf"})


def boxes(data: bytes | bytearray) -> Iterator[tuple[bytes, int, int]]:
    """(type, start of payload, end) of every box, containers before contents."""
    pending = [(0, len(data))]
    while pending:
        pos, end = pending.pop()
        while pos + 8 <= end:
            size = int.from_bytes(data[pos : pos + 4], "big")
            kind = bytes(data[pos + 4 : pos + 8])
            if size < 8 or pos + size > end:
                raise ValueError(f"malformed MP4 box {kind!r} at {pos}")
            yield kind, pos + 8, pos + size
            if kind in _CONTAINERS:
                pending.append((pos + size, end))
                end = pos + size
                pos += 8
            else:
                pos += size


def split(data: bytes) -> tuple[bytes, bytes]:
    """(initialization section, fragments) of a fragmented MP4 file."""
    starts = [at - 8 for kind, at, _end in boxes(data) if kind == b"moof"]
    ends = [end for kind, _at, end in boxes(data) if kind == b"mdat"]
    if not starts or not ends:
        raise ValueError("not a fragmented MP4 file")
    return data[: starts[0]], data[starts[0] : ends[-1]]


def timescales(init: bytes) -> dict[int, int]:
    """Clock rate of each track, by track id."""
    found: dict[int, int] = {}
    track = 0
    for kind, at, _end in boxes(init):
        # Both boxes hold two dates ahead of the field, 8 bytes each in version 1.
        skip = 4 + (16 if init[at] else 8)
        if kind == b"tkhd":
            track = int.from_bytes(init[at + skip : at + skip + 4], "big")
        elif kind == b"mdhd":
            found[track] = int.from_bytes(init[at + skip : at + skip + 4], "big")
    return found


def shift(fragments: bytes, seconds: float, scales: dict[int, int]) -> bytes:
    """`fragments`, starting `seconds` later on every track."""
    out = bytearray(fragments)
    track = 0
    for kind, at, _end in boxes(fragments):
        if kind == b"tfhd":
            track = int.from_bytes(out[at + 4 : at + 8], "big")
        elif kind == b"tfdt":
            width = 8 if out[at] else 4
            field = slice(at + 4, at + 4 + width)
            moved = int.from_bytes(out[field], "big") + round(seconds * scales[track])
            out[field] = (moved % (1 << 8 * width)).to_bytes(width, "big")
    return bytes(out)
