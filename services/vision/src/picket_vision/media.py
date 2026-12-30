"""Reading finished media: container probe, byte-level facts and digests.

Nothing here writes. Copied and adapted from the storage node.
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
    duration_s: float
    video_codec: str
    audio_codec: str | None
    audio_duration_s: float | None = None

    @property
    def has_sound(self) -> bool | None:
        """Whether sound covers at least half of the segment. The sound of a run starts up to a few
        seconds after its picture while the encoder opens, so a short track is not a lost one; a
        source that stopped sending sound leaves the next whole segment without any."""
        if self.audio_codec is None:
            return False
        if self.audio_duration_s is None:
            return None
        return self.audio_duration_s >= self.duration_s / 2


def probe(path: Path, timeout: float = 60.0) -> Probe:
    """Container duration and codecs from ffprobe. Raises MediaError on any failure."""
    try:
        out = subprocess.run(
            ["ffprobe", "-v", "error",
             "-show_entries", "format=duration:stream=codec_type,codec_name,duration",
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
    try:
        audio_duration = float(audio[0]["duration"]) if audio and audio[0].get("duration") is not None else None
    except (TypeError, ValueError):
        audio_duration = None
    return Probe(
        duration_s=duration,
        video_codec=str(video[0].get("codec_name", "")),
        audio_codec=str(audio[0]["codec_name"]) if audio else None,
        audio_duration_s=audio_duration,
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


def fsync_dir(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
