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


def samples_per_track(moof: bytes) -> dict[int, int]:
    """Sample count of every track that has a fragment (traf) in one `moof` box."""
    counts: dict[int, int] = {}
    moof_box = box_at(moof, 0)
    if moof_box is None or moof_box.kind != b"moof" or moof_box.size != len(moof):
        raise BoxError("the fragment is not one complete moof box")
    for traf in find(moof_box, b"traf"):
        tfhd = find(traf, b"tfhd")
        if len(tfhd) != 1 or len(tfhd[0].payload) < 8:
            raise BoxError("a fragment needs exactly one tfhd")
        track = struct.unpack(">I", tfhd[0].payload[4:8])[0]
        total = counts.get(track, 0)
        for trun in find(traf, b"trun"):
            if len(trun.payload) < 8:
                raise BoxError("trun is too short")
            total += struct.unpack(">I", trun.payload[4:8])[0]
        counts[track] = total
    return counts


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


def init_without_silent_audio(init: bytes, fragment: bytes) -> bytes | None:
    """The initialization part without the audio tracks that have no sample in `fragment`, the first
    `moof` of the segment, or None when every audio track has samples or nothing would remain.
    A segment recorded while its audio input stalled declares an audio track that carries nothing;
    players then wait for audio data that never comes. Removing the track from `moov` (and `trex`)
    describes the media as it is. The fragments themselves are not changed."""
    all_tracks = tracks(init)
    audio = {track for track, kind in all_tracks.items() if kind == b"soun"}
    if not audio:
        return None
    counts = samples_per_track(fragment)
    silent = {track for track in audio if counts.get(track, 0) == 0}
    if not silent or len(silent) == len(all_tracks):
        return None
    return without_tracks(init, silent)
