"""Just enough ISO BMFF box parsing to read a fragmented MP4's tracks and to drop tracks from its
initialization part. Pure Python, no dependencies; every function works on bytes it is given.

Box layouts used here (ISO/IEC 14496-12):
- `tkhd`: version and flags (4 bytes), then the creation and modification times (4 or 8 bytes each,
  by version), then `track_ID`: at byte 12 of the payload for version 0, byte 20 for version 1.
- `hdlr`: version and flags, `pre_defined`, then `handler_type` ("vide", "soun", ...).
- `tfhd`: version and flags, then `track_ID`.
- `trun`: version and flags, then `sample_count`.
- `trex`: version and flags, then `track_ID`.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass


class BoxError(ValueError):
    """A box header is malformed or the box does not fit where its parent says."""


@dataclass(frozen=True)
class Box:
    kind: bytes
    offset: int          # where the box starts, in the buffer it was read from
    size: int            # total size, header included
    header: int          # 8 or 16 bytes
    data: bytes          # the whole box, header included

    @property
    def payload(self) -> bytes:
        return self.data[self.header:]

    @property
    def end(self) -> int:
        return self.offset + self.size


def box_header(data: bytes, offset: int) -> tuple[bytes, int, int] | None:
    """(kind, size, header length) of the box starting at `offset`, read from the header alone, or
    None when `data` ends before the header. Its body may still be missing from `data`."""
    if offset + 8 > len(data):
        return None
    size, kind = struct.unpack(">I4s", data[offset:offset + 8])
    header = 8
    if size == 1:
        if offset + 16 > len(data):
            return None
        size = struct.unpack(">Q", data[offset + 8:offset + 16])[0]
        header = 16
    if size < header:
        raise BoxError("a box has an impossible size")
    return kind, size, header


def box_at(data: bytes, offset: int) -> Box | None:
    """The whole box starting at `offset`, or None when `data` ends before its header or its body."""
    header = box_header(data, offset)
    if header is None:
        return None
    kind, size, length = header
    if offset + size > len(data):
        return None
    return Box(kind, offset, size, length, data[offset:offset + size])


def children(data: bytes, start: int = 0, end: int | None = None) -> list[Box]:
    """The boxes laid end to end in data[start:end]. Each must fit completely."""
    end = len(data) if end is None else end
    view = data[:end]
    found, offset = [], start
    while offset < end:
        box = box_at(view, offset)
        if box is None:
            raise BoxError("a box runs past its parent")
        found.append(box)
        offset = box.end
    return found


def find(container: Box, kind: bytes) -> list[Box]:
    return [child for child in children(container.data, container.header) if child.kind == kind]


def _version(payload: bytes) -> int:
    return payload[0]


def track_id(trak: Box) -> int:
    tkhd = find(trak, b"tkhd")
    if len(tkhd) != 1:
        raise BoxError("a track needs exactly one tkhd")
    payload = tkhd[0].payload   # version and flags, then the times, then track_ID
    at = 20 if _version(payload) == 1 else 12
    if len(payload) < at + 4:
        raise BoxError("tkhd is too short")
    return struct.unpack(">I", payload[at:at + 4])[0]


def handler(trak: Box) -> bytes:
    for mdia in find(trak, b"mdia"):
        for hdlr in find(mdia, b"hdlr"):
            if len(hdlr.payload) < 12:
                raise BoxError("hdlr is too short")
            return hdlr.payload[8:12]
    return b""


def moov_of(data: bytes) -> Box | None:
    """The top-level `moov` of an initialization part, or None when it has none."""
    for box in children(data):
        if box.kind == b"moov":
            return box
    return None


def tracks(init: bytes) -> dict[int, bytes]:
    """Track ID to handler type ("vide", "soun", ...) of every track in the initialization part."""
    moov = moov_of(init)
    if moov is None:
        return {}
    return {track_id(trak): handler(trak) for trak in find(moov, b"trak")}


def _pack(kind: bytes, payload: bytes) -> bytes:
    size = 8 + len(payload)
    if size > 0xFFFFFFFF:
        raise BoxError("box too large to rewrite")
    return struct.pack(">I4s", size, kind) + payload


def _without(container: Box, drop: set[int]) -> bytes:
    """Rebuild a `moov` or `mvex` box without the `trak` (in moov) or `trex` (in mvex) children that
    name a dropped track. Other children are copied byte for byte, and the box size is recomputed."""
    kept = []
    for child in children(container.data, container.header):
        if container.kind == b"moov" and child.kind == b"trak" and track_id(child) in drop:
            continue
        if container.kind == b"mvex" and child.kind == b"trex":
            if len(child.payload) < 8:
                raise BoxError("trex is too short")
            if struct.unpack(">I", child.payload[4:8])[0] in drop:
                continue
        if container.kind == b"moov" and child.kind == b"mvex":
            kept.append(_without(child, drop))
            continue
        kept.append(child.data)
    return _pack(container.kind, b"".join(kept))


def without_tracks(init: bytes, drop: set[int]) -> bytes:
    """The initialization part with the tracks in `drop` removed from `moov` (their `trak` and, in
    `mvex`, their `trex`). Box sizes of the rewritten `moov` and `mvex` are recomputed. Everything
    before and after `moov` stays as it is."""
    moov = moov_of(init)
    if moov is None:
        raise BoxError("there is no moov box")
    rebuilt = _without(moov, drop)
    before = init[:moov.offset]
    after = init[moov.end:]
    return before + rebuilt + after


def drop_tracks_from_moof(moof: bytes, drop: set[int]) -> bytes:
    """The `moof` box without the `traf` of the tracks in `drop`, its size corrected. The data of a
    kept fragment stays in the `mdat` that follows, so the `trun` data offsets of the kept fragments
    (relative to the start of the moof, the default base) move back by the bytes removed. A `tfhd`
    with an explicit base data offset is refused: its offsets do not follow the moof."""
    box = box_at(moof, 0)
    if box is None or box.kind != b"moof" or box.size != len(moof):
        raise BoxError("the fragment is not one complete moof box")
    kept, dropping, moof_based = [], False, True
    for child in children(moof, box.header, len(moof)):
        if child.kind == b"traf":
            track, base_is_moof = _traf_head(child)
            moof_based = moof_based and base_is_moof
            if track in drop:
                dropping = True
                continue
        kept.append(child)
    if dropping and not moof_based:
        # Without default-base-is-moof a later fragment is based on the end of the one before it, and
        # removing that fragment would move the base of the next one: such a moof is not rewritten.
        raise BoxError("a fragment whose data offsets do not follow the moof is not rewritten")
    body = b"".join(child.data for child in kept)
    new_size = 8 + len(body)
    removed = len(moof) - new_size
    out = bytearray(struct.pack(">I4s", new_size, b"moof") + body)
    if removed:
        at = 8
        for child in kept:
            if child.kind == b"traf":
                _shift_data_offsets(out, at, child, removed)
            at += child.size
    return bytes(out)


def _traf_head(traf: Box) -> tuple[int, bool]:
    """(track ID, whether the fragment's data offsets are based on the moof) of one traf. A tfhd with
    an explicit base data offset is refused: its offsets do not follow the moof."""
    tfhd = find(traf, b"tfhd")
    if len(tfhd) != 1 or len(tfhd[0].payload) < 8:
        raise BoxError("a fragment needs exactly one tfhd")
    flags = int.from_bytes(tfhd[0].payload[1:4], "big")
    if flags & 0x1:
        raise BoxError("a tfhd with an explicit base data offset is not rewritten")
    return struct.unpack(">I", tfhd[0].payload[4:8])[0], bool(flags & 0x20000)


def _shift_data_offsets(out: bytearray, traf_at: int, traf: Box, removed: int) -> None:
    """Subtract `removed` from the data offset of every trun of one kept fragment. `out` holds the
    rewritten moof; `traf_at` is where this traf starts in it."""
    for child in children(traf.data, traf.header):
        if child.kind != b"trun":
            continue
        flags = int.from_bytes(child.data[9:12], "big")
        if flags & 0x1:
            at = traf_at + child.offset + 16   # box header, version and flags, sample count
            value = struct.unpack(">i", bytes(out[at:at + 4]))[0]
            out[at:at + 4] = struct.pack(">i", value - removed)
