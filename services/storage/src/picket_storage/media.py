"""Reading finished media: container probe, byte-level facts and digests.

Nothing here writes. The publish path calls these before it commits a segment.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path


class MediaError(RuntimeError):
    """The file is not a playable segment; it must be quarantined, not published."""


@dataclass(frozen=True)
class Probe:
    duration_s: float          # the container: the longer of its tracks
    video_codec: str
    audio_codec: str | None
    video_duration_s: float    # the picture: when the video track ends; the container's when unknown


def probe(path: Path, timeout: float = 60.0) -> Probe:
    """Container duration and codecs from ffprobe. Raises MediaError on any failure."""
    try:
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration:stream=codec_type,codec_name,duration",
             "-of", "json", str(path)],
            capture_output=True, text=True, timeout=timeout, check=True,
        ).stdout
        data = json.loads(out)
    except (subprocess.SubprocessError, OSError, json.JSONDecodeError) as exc:
        raise MediaError(f"probe failed: {type(exc).__name__}") from exc
    streams = data.get("streams", [])
    video = [s for s in streams if s.get("codec_type") == "video"]
    audio = [s for s in streams if s.get("codec_type") == "audio"]
    if not video:
        raise MediaError("no video stream")
    try:
        duration = float(data["format"]["duration"])
    except (KeyError, TypeError, ValueError) as exc:
        raise MediaError("no duration") from exc
    if duration <= 0:
        raise MediaError("non-positive duration")
    picture = duration
    try:
        picture = float(video[0]["duration"])
    except (KeyError, TypeError, ValueError):
        pass
    if not picture > 0:
        picture = duration
    return Probe(
        duration_s=duration,
        video_codec=str(video[0].get("codec_name", "")),
        audio_codec=str(audio[0]["codec_name"]) if audio else None,
        video_duration_s=min(picture, duration),
    )


def sha256_and_size(path: Path, chunk: int = 1024 * 1024) -> tuple[str, int]:
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as stream:
        while True:
            block = stream.read(chunk)
            if not block:
                break
            digest.update(block)
            size += len(block)
    return digest.hexdigest(), size


def init_length(path: Path, limit: int = 1 << 20) -> int:
    """Byte length of the initialization part: everything before the first moof box.

    A fragmented MP4 written with an empty moov has its initialization first and
    its fragments after it. A file without a moof is not fragmented and raises.
    """
    position = 0
    with path.open("rb") as stream:
        while position < limit:
            header = stream.read(8)
            if len(header) < 8:
                break
            size = int.from_bytes(header[:4], "big")
            kind = header[4:8]
            if size == 1:
                large = stream.read(8)
                size = int.from_bytes(large, "big")
            if size < 8:
                break
            if kind == b"moof":
                return position
            position += size
            stream.seek(position)
    raise MediaError("no fragment found in the first part of the file")


def make_writable_directory(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True, mode=0o750)
    fsync_dir(path)


def fsync_dir(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
