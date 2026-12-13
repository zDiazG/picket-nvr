"""Hand-made fragmented MP4 segments with real sample bytes, for the rewrite tests.

Each segment has the box structure of a storage segment: `ftyp`, a `moov` with a video track
(ID 1) and an audio track (ID 2) and an `mvex` with a `trex` per track, then one `moof` and one
`mdat` per fragment. A fragment's `moof` holds a `traf` per track with a `tfdt`, a `trun` with
sample durations and sizes, and data offsets that point into its `mdat`, where the audio samples
come first and the video samples follow. Video sample `i` holds `bytes([VIDEO_BYTE + i])`, so a
test can find each sample in the output by its content.
"""

from __future__ import annotations

import struct

VIDEO_TIMESCALE = 1000
AUDIO_TIMESCALE = 48000
VIDEO_BYTE = 0x40


def box(kind: bytes, *parts: bytes) -> bytes:
    body = b"".join(parts)
    return struct.pack(">I4s", 8 + len(body), kind) + body


def full_box(kind: bytes, flags: int, payload: bytes, version: int = 0) -> bytes:
    return box(kind, struct.pack(">I", (version << 24) | flags), payload)


def trak(track_id: int, handler: bytes, sample_entry: bytes, timescale: int) -> bytes:
    tkhd = full_box(b"tkhd", 3, struct.pack(">IIII", 0, 0, track_id, 0) + b"\0" * 68)
    mdhd = full_box(b"mdhd", 0, struct.pack(">IIII", 0, 0, timescale, 0) + b"\0" * 4)
    hdlr = full_box(b"hdlr", 0, struct.pack(">I4s", 0, handler) + b"\0" * 13)
    stsd = full_box(b"stsd", 0, struct.pack(">I", 1) + box(sample_entry, b"\0" * 40))
    return box(b"trak", tkhd, box(b"mdia", mdhd, hdlr, box(b"minf", box(b"stbl", stsd))))


def trex(track_id: int) -> bytes:
    return full_box(b"trex", 0, struct.pack(">IIIII", track_id, 1, 0, 0, 0))


def init_segment(audio: bool = True) -> bytes:
    traks = [trak(1, b"vide", b"avc1", VIDEO_TIMESCALE)]
    trexes = [trex(1)]
    if audio:
        traks.append(trak(2, b"soun", b"mp4a", AUDIO_TIMESCALE))
        trexes.append(trex(2))
    ftyp = box(b"ftyp", b"isom", struct.pack(">I", 512), b"isomiso5mp41")
    return ftyp + box(b"moov", full_box(b"mvhd", 0, b"\0" * 96), *traks, box(b"mvex", *trexes))


def _traf(track_id: int, base: int, durations: list[int], sizes: list[int], data_offset: int) -> bytes:
    tfhd = full_box(b"tfhd", 0x020000, struct.pack(">I", track_id))
    tfdt = full_box(b"tfdt", 0, struct.pack(">Q", base), version=1)
    entries = b"".join(struct.pack(">II", d, s) for d, s in zip(durations, sizes))
    trun = full_box(b"trun", 0x000301, struct.pack(">Ii", len(durations), data_offset) + entries)
    return box(b"traf", tfhd, tfdt, trun)


def fragment(video: list[int], audio: list[int] | None, video_base: int = 0, audio_base: int = 0,
             video_durations: list[int] | None = None, audio_durations: list[int] | None = None,
             audio_first: bool = True, video_first: int = 0) -> bytes:
    """One moof and its mdat. `video` and `audio` are the sample sizes; the bytes of video sample
    `video_first + index` are `bytes([VIDEO_BYTE + video_first + index])`, and audio samples are b"a".
    `audio=None` leaves the audio traf out. Durations default to 100 ticks of video and 1024 ticks of
    audio per sample."""
    video_durations = video_durations or [100] * len(video)
    audio_durations = audio_durations or [1024] * len(audio or [])
    audio_bytes = b"".join(b"a" * size for size in (audio or []))
    video_bytes = b"".join(bytes([VIDEO_BYTE + video_first + index]) * size for index, size in enumerate(video))
    payload = audio_bytes + video_bytes

    def moof(audio_offset: int, video_offset: int) -> bytes:
        trafs = []
        if audio is not None and audio_first:
            trafs.append(_traf(2, audio_base, audio_durations, audio, audio_offset))
        trafs.append(_traf(1, video_base, video_durations, video, video_offset))
        if audio is not None and not audio_first:
            trafs.append(_traf(2, audio_base, audio_durations, audio, audio_offset))
        return box(b"moof", full_box(b"mfhd", 0, struct.pack(">I", 1)), *trafs)

    size = len(moof(0, 0))
    audio_total = len(audio_bytes)
    # the mdat body starts after the moof and its 8-byte header
    frag = moof(size + 8, size + 8 + audio_total)
    return frag + box(b"mdat", payload)


def segment(fragments: list[dict], audio: bool = True) -> bytes:
    """A whole segment: the initialization part, then the fragments, each a `fragment` call's keyword
    arguments (video and audio sizes, bases and durations). Without audio the initialization has no
    audio track and the fragments carry no audio traf, as a recorder without audio writes them."""
    parts = [fragment(**(kwargs if audio else {**kwargs, "audio": None})) for kwargs in fragments]
    return init_segment(audio=audio) + b"".join(parts)
