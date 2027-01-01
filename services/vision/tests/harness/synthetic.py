"""Deterministic synthetic video for tests: a fragmented MP4 made by FFmpeg.

Tests that need a file on disk call make_fragmented_mp4(). Tests that need
ffmpeg skip when it is absent, unless PICKET_REQUIRE_FFMPEG=1 is set (CI sets
it), in which case a missing ffmpeg is a failure, not a skip.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import unittest
from pathlib import Path


def ffmpeg_available() -> bool:
    return shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None


def require_ffmpeg(test: unittest.TestCase) -> None:
    if ffmpeg_available():
        return
    if os.environ.get("PICKET_REQUIRE_FFMPEG") == "1":
        test.fail("ffmpeg and ffprobe are required here (PICKET_REQUIRE_FFMPEG=1)")
    test.skipTest("ffmpeg and ffprobe are not installed")


def make_fragmented_mp4(path: Path, seconds: float = 3.0, fps: int = 10, size: str = "320x240") -> Path:
    """Write a fragmented H.264 MP4: an empty initialization part, then one fragment
    per keyframe. Keyframes come once per second, so a boundary falls every second."""
    path.parent.mkdir(parents=True, exist_ok=True)
    command = [
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
        "-f", "lavfi", "-i", f"testsrc=size={size}:rate={fps}",
        "-t", f"{seconds:.3f}",
        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
        "-g", str(fps),
        "-movflags", "empty_moov+default_base_moof+frag_keyframe",
        "-f", "mp4", str(path),
    ]
    subprocess.run(command, check=True, timeout=120)
    return path


def make_camera_like_source(path: Path, seconds: float = 12.0, audio: bool = True, fps: int = 10,
                            audio_offset: float = 0.0, audio_seconds: float | None = None) -> Path:
    """A Matroska file shaped like the cameras: H.264 video and, optionally, G.711 mu-law
    audio at 8 kHz mono. Used as a looped real-time source for recorder tests. ``audio_offset`` moves the
    audio timestamps ahead of the video by that many seconds, as an unsynchronised RTP clock does."""
    path.parent.mkdir(parents=True, exist_ok=True)
    command = [
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
        "-f", "lavfi", "-i", f"testsrc=size=320x240:rate={fps}",
    ]
    if audio:
        command += ["-f", "lavfi", "-i", "sine=frequency=440:sample_rate=8000"]
    command += ["-t", f"{seconds:.3f}", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-g", str(fps)]
    if audio:
        command += ["-c:a", "pcm_mulaw", "-ar", "8000", "-ac", "1"]
        if audio_seconds is not None:
            command += ["-af", f"atrim=duration={audio_seconds:g},asetpts=PTS-STARTPTS"]
        if audio_offset:
            # max_interleave_delta 1 keeps the packets in the order they were made, so the early audio
            # stays beside its video in the file instead of being held back until its timestamp
            command += ["-bsf:a", f"setts=pts=PTS+{audio_offset}/TB:dts=DTS+{audio_offset}/TB",
                        "-max_interleave_delta", "1"]
    command += [str(path)]
    subprocess.run(command, check=True, timeout=120)
    return path


def packet_times(path: Path, kind: str) -> list[float]:
    """Presentation time of each packet of the first track of that kind."""
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", f"{kind[0]}:0", "-show_entries",
                          "packet=pts_time", "-of", "json", str(path)],
                         check=True, capture_output=True, text=True, timeout=60).stdout
    return [float(packet["pts_time"]) for packet in json.loads(out)["packets"]]


def track_spans(path: Path) -> dict[str, float]:
    """Seconds covered by the packets of each track (first timestamp to the end of the last packet)."""
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "packet=codec_type,pts_time,duration_time", "-of", "json",
         str(path)], check=True, capture_output=True, text=True, timeout=60).stdout
    spans: dict[str, tuple[float, float]] = {}
    for packet in json.loads(out)["packets"]:
        start = float(packet["pts_time"])
        end = start + float(packet.get("duration_time") or 0)
        low, high = spans.get(packet["codec_type"], (start, end))
        spans[packet["codec_type"]] = (min(low, start), max(high, end))
    return {kind: high - low for kind, (low, high) in spans.items()}


def probe(path: Path) -> dict:
    """Container duration in seconds and the codec of each stream, from ffprobe."""
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration:stream=codec_name,codec_type",
         "-of", "json", str(path)],
        check=True, capture_output=True, text=True, timeout=60,
    ).stdout
    data = json.loads(out)
    return {
        "duration": float(data["format"]["duration"]),
        "streams": [(s["codec_type"], s["codec_name"]) for s in data.get("streams", [])],
    }


def box_offsets(data: bytes, kinds: tuple[bytes, ...]) -> dict[bytes, list[int]]:
    """Byte offsets of top-level MP4 boxes of the given four-character kinds."""
    found: dict[bytes, list[int]] = {kind: [] for kind in kinds}
    position = 0
    while position + 8 <= len(data):
        size = int.from_bytes(data[position:position + 4], "big")
        kind = data[position + 4:position + 8]
        if size < 8:
            break
        if kind in found:
            found[kind].append(position)
        position += size
    return found
