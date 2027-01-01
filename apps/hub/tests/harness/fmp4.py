"""Hand-made fragmented MP4 segments with a video and an audio track, for box-level tests.

They are not playable; they have the box structure of a storage segment: `ftyp`, `moov` (tracks,
`mvex` with a `trex` per track), then one `moof` with a `traf` per track and an `mdat`. The audio
track of a segment can carry samples, carry a `traf` with zero samples, or have no `traf` at all.
"""

from __future__ import annotations

import struct


def box(kind: bytes, *parts: bytes) -> bytes:
    body = b"".join(parts)
    return struct.pack(">I4s", 8 + len(body), kind) + body


def full_box(kind: bytes, flags: int, payload: bytes, version: int = 0) -> bytes:
    return box(kind, struct.pack(">I", (version << 24) | flags), payload)


def trak(track_id: int, handler: bytes, sample_entry: bytes) -> bytes:
    tkhd = full_box(b"tkhd", 3, struct.pack(">IIII", 0, 0, track_id, 0) + b"\0" * 68)
    mdhd = full_box(b"mdhd", 0, b"\0" * 16)
    hdlr = full_box(b"hdlr", 0, struct.pack(">I4s", 0, handler) + b"\0" * 13)
    stsd = full_box(b"stsd", 0, struct.pack(">I", 1) + box(sample_entry, b"\0" * 40))
    return box(b"trak", tkhd, box(b"mdia", mdhd, hdlr, box(b"minf", box(b"stbl", stsd))))


def trex(track_id: int) -> bytes:
    return full_box(b"trex", 0, struct.pack(">IIIII", track_id, 1, 0, 0, 0))


def init_segment(audio: bool = True) -> bytes:
    """`ftyp` and a `moov` with a video track (id 1) and, optionally, an audio track (id 2)."""
    traks = [trak(1, b"vide", b"avc1")]
    trexes = [trex(1)]
    if audio:
        traks.append(trak(2, b"soun", b"mp4a"))
        trexes.append(trex(2))
    mvhd = full_box(b"mvhd", 0, b"\0" * 96)
    ftyp = box(b"ftyp", b"isom", struct.pack(">I", 512), b"isomiso5mp41")
    return ftyp + box(b"moov", mvhd, *traks, box(b"mvex", *trexes))


def traf(track_id: int, samples: int, sizes: bool = False) -> bytes:
    tfhd = full_box(b"tfhd", 0x020000, struct.pack(">I", track_id))
    flags = 0x000201 if sizes else 0x000001   # data offset, plus one size per sample when asked
    body = struct.pack(">Ii", samples, 0)
    if sizes:
        body += b"".join(struct.pack(">I", 4) for _ in range(samples))
    return box(b"traf", tfhd, full_box(b"trun", flags, body))


def moof(*trafs: bytes) -> bytes:
    return box(b"moof", full_box(b"mfhd", 0, struct.pack(">I", 1)), *trafs)


def segment(video_samples: int = 30, audio_samples: int | None = 40, *, audio: bool = True,
            video_sizes: bool = False) -> bytes:
    """One segment. `audio_samples` None leaves the audio `traf` out; 0 writes it with no samples."""
    trafs = [traf(1, video_samples, sizes=video_sizes)]
    if audio and audio_samples is not None:
        trafs.append(traf(2, audio_samples))
    payload = box(b"mdat", b"\0" * 64)
    return init_segment(audio=audio) + moof(*trafs) + payload
