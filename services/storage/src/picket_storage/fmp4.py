"""Sample timing of a fragmented MP4 segment, read from its boxes.

Each track's samples are placed on the decode timeline from the `tfdt` of their fragment (or the
end of the previous fragment of that track) and the sample durations of the `trun` (or the default
duration of `tfhd` or `trex`). The file is read once, in order; `mdat` bodies are skipped by
seeking, so the cost is the size of the headers. Pure Python, no ffprobe.

`audio_complete` answers whether the audio covers the video span: a segment whose audio input
stalls for longer than GAP_TOLERANCE_S, or starts or ends that much later or earlier than the
video, plays without sound in the hub's browser clients, because the media source buffers only
the ranges that both tracks cover.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field
from pathlib import Path

from .media import MediaError

GAP_TOLERANCE_S = 0.5
MAX_MOOF_BYTES = 64 * 1024 * 1024

_HANDLERS = {b"vide": "video", b"soun": "audio"}


@dataclass
class Track:
    kind: str                  # "video", "audio" or "other"
    timescale: int
    default_duration: int      # in timescale ticks, from trex; 0 when none


@dataclass
class Scan:
    tracks: dict[int, Track] = field(default_factory=dict)
    spans: dict[int, list[tuple[int, int]]] = field(default_factory=dict)   # ticks, decode order
    samples: dict[int, int] = field(default_factory=dict)

    def track_ids(self, kind: str) -> list[int]:
        return [track for track, info in self.tracks.items() if info.kind == kind]

    def sample_count(self, kind: str) -> int:
        return sum(self.samples.get(track, 0) for track in self.track_ids(kind))

    def seconds(self, kind: str) -> list[tuple[float, float]]:
        """The sample intervals of the first track of `kind`, in seconds, sorted by start."""
        ids = self.track_ids(kind)
        if not ids:
            return []
        track = ids[0]
        scale = self.tracks[track].timescale
        return sorted((start / scale, end / scale) for start, end in self.spans.get(track, []))


def _corrupt(reason: str) -> MediaError:
    return MediaError(f"fragmented MP4 unreadable: {reason}")


def _boxes(data: bytes, start: int, end: int) -> list[tuple[bytes, int, int, int]]:
    """(kind, offset, size, header length) of the boxes laid end to end in data[start:end]."""
    found, offset = [], start
    while offset < end:
        if offset + 8 > end:
            raise _corrupt("a box header runs past its parent")
        size, kind = struct.unpack(">I4s", data[offset:offset + 8])
        header = 8
        if size == 1:
            if offset + 16 > end:
                raise _corrupt("a box header runs past its parent")
            size = struct.unpack(">Q", data[offset + 8:offset + 16])[0]
            header = 16
        if size < header or offset + size > end:
            raise _corrupt("a box size is impossible")
        found.append((kind, offset, size, header))
        offset += size
    return found


def _payload(data: bytes, offset: int, size: int, header: int) -> bytes:
    return data[offset + header:offset + size]


def _moov_tracks(moov: bytes) -> dict[int, Track]:
    tracks: dict[int, Track] = {}
    defaults: dict[int, int] = {}
    _, _, size, header = _boxes(moov, 0, len(moov))[0]
    for kind, off, length, head in _boxes(moov, header, len(moov)):
        if kind == b"mvex":
            for child, coff, clen, chead in _boxes(moov, off + head, off + length):
                if child == b"trex":
                    body = _payload(moov, coff, clen, chead)
                    defaults[struct.unpack(">I", body[4:8])[0]] = struct.unpack(">I", body[12:16])[0]
    for kind, off, length, head in _boxes(moov, header, len(moov)):
        if kind != b"trak":
            continue
        trak_kids = _boxes(moov, off + head, off + length)
        track_id = handler = timescale = None
        for child, coff, clen, chead in trak_kids:
            if child == b"tkhd":
                body = _payload(moov, coff, clen, chead)
                at = 20 if body[0] == 1 else 12
                track_id = struct.unpack(">I", body[at:at + 4])[0]
            elif child == b"mdia":
                for grand, goff, glen, ghead in _boxes(moov, coff + chead, coff + clen):
                    body = _payload(moov, goff, glen, ghead)
                    if grand == b"mdhd":
                        at = 20 if body[0] == 1 else 12
                        timescale = struct.unpack(">I", body[at:at + 4])[0]
                    elif grand == b"hdlr":
                        handler = body[8:12]
        if track_id is None or timescale is None or not timescale:
            raise _corrupt("a track has no identity or timescale")
        tracks[track_id] = Track(_HANDLERS.get(handler or b"", "other"), timescale, defaults.get(track_id, 0))
    return tracks


def _fragment(moof: bytes, scan: Scan) -> None:
    for kind, off, size, header in _boxes(moof, 8, len(moof)):
        if kind != b"traf":
            continue
        track = None
        default_duration = None
        base = None
        for child, coff, clen, chead in _boxes(moof, off + header, off + size):
            body = _payload(moof, coff, clen, chead)
            if child == b"tfhd":
                flags = int.from_bytes(body[1:4], "big")
                track = struct.unpack(">I", body[4:8])[0]
                at = 8 + (8 if flags & 0x1 else 0) + (4 if flags & 0x2 else 0)
                if flags & 0x8:
                    default_duration = struct.unpack(">I", body[at:at + 4])[0]
            elif child == b"tfdt":
                base = struct.unpack(">Q", body[4:12])[0] if body[0] == 1 else struct.unpack(">I", body[4:8])[0]
        if track is None:
            raise _corrupt("a fragment has no track")
        if track not in scan.tracks:
            raise _corrupt("a fragment names a track the initialization does not declare")
        info = scan.tracks[track]
        cursor = base if base is not None else (scan.spans[track][-1][1] if scan.spans.get(track) else 0)
        fallback = default_duration if default_duration is not None else info.default_duration
        for child, coff, clen, chead in _boxes(moof, off + header, off + size):
            if child != b"trun":
                continue
            body = _payload(moof, coff, clen, chead)
            flags = int.from_bytes(body[1:4], "big")
            count = struct.unpack(">I", body[4:8])[0]
            at = 8 + (4 if flags & 0x1 else 0) + (4 if flags & 0x4 else 0)
            entry = 4 * sum(1 for bit in (0x100, 0x200, 0x400, 0x800) if flags & bit)
            spans = scan.spans.setdefault(track, [])
            for index in range(count):
                if flags & 0x100:
                    duration = struct.unpack(">I", body[at + index * entry:at + index * entry + 4])[0]
                else:
                    duration = fallback
                spans.append((cursor, cursor + duration))
                cursor += duration
            scan.samples[track] = scan.samples.get(track, 0) + count


def scan(path: Path, partial: bool = False) -> Scan:
    """The timing of a finished segment. Raises MediaError when the file is not a fragmented MP4.

    With ``partial`` the file may still be written: only its complete boxes count, a box cut short
    at the end ends the reading, and a file without an initialization part yields no tracks."""
    result = Scan()
    try:
        total = path.stat().st_size
        with path.open("rb") as stream:
            data_at = 0
            seen_moov = False
            while data_at < total:
                stream.seek(data_at)
                head = stream.read(16)
                if len(head) < 8:
                    if partial:
                        break
                    raise _corrupt("a box header is cut short")
                size, kind = struct.unpack(">I4s", head[:8])
                header = 8
                if size == 1:
                    if len(head) < 16:
                        if partial:
                            break
                        raise _corrupt("a box header is cut short")
                    size = struct.unpack(">Q", head[8:16])[0]
                    header = 16
                elif size == 0:
                    size = total - data_at
                if partial and data_at + size > total:
                    break   # still being written
                if size < header or data_at + size > total:
                    raise _corrupt("a box size is impossible")
                if kind == b"moov":
                    stream.seek(data_at)
                    result.tracks = _moov_tracks(stream.read(size))
                    seen_moov = True
                elif kind == b"moof":
                    if not seen_moov:
                        if partial:
                            break
                        raise _corrupt("a fragment comes before the initialization")
                    if size > MAX_MOOF_BYTES:
                        raise _corrupt("a fragment header is too large")
                    stream.seek(data_at)
                    _fragment(stream.read(size), result)
                data_at += size
    except (OSError, struct.error, IndexError) as exc:
        raise _corrupt(type(exc).__name__) from exc
    if not seen_moov and not partial:
        raise _corrupt("there is no initialization part")
    return result


def written_seconds(path: Path) -> dict[str, float]:
    """Seconds of each kind of track that the complete boxes of a file being written reach, for
    example {"video": 113.0, "audio": 711.3}. A kind without samples yet is absent. Raises
    MediaError when the file cannot be read as a fragmented MP4."""
    found = scan(path, partial=True)
    reached: dict[str, float] = {}
    for track, info in found.tracks.items():
        if info.kind not in ("video", "audio"):
            continue
        ends = [end for _, end in found.spans.get(track, [])]
        if ends:
            reached[info.kind] = max(reached.get(info.kind, 0.0), max(ends) / info.timescale)
    return reached


def audio_complete(found: Scan) -> bool | None:
    """True when the audio covers the video span: no audio gap longer than GAP_TOLERANCE_S inside
    it, and no shortfall longer than GAP_TOLERANCE_S at its start or its end. False when the audio
    track is declared but falls short, is empty, or the video is empty. None when there is no
    audio track."""
    if not found.track_ids("audio"):
        return None
    video = found.seconds("video")
    audio = found.seconds("audio")
    if not video or not audio:
        return False
    video_start = min(start for start, _ in video)
    video_end = max(end for _, end in video)
    if audio[0][0] - video_start > GAP_TOLERANCE_S:
        return False
    reach = audio[0][1]
    for start, end in audio[1:]:
        if start - reach > GAP_TOLERANCE_S and reach < video_end and start > video_start:
            return False
        reach = max(reach, end)
    return video_end - reach <= GAP_TOLERANCE_S
