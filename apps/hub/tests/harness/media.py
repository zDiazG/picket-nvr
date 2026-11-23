"""Synthetic media made with FFmpeg."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path


def ffmpeg_available() -> bool:
    return shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None


def make_fragmented_mp4(path: Path, seconds: float = 3.0, fps: int = 10, size: str = "320x240") -> Path:
    """A fragmented H.264 MP4 shaped like a storage segment: an empty `moov` first, then one
    fragment per keyframe (a keyframe every second)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
                    "-f", "lavfi", "-i", f"testsrc=size={size}:rate={fps}", "-t", f"{seconds:.3f}",
                    "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-g", str(fps),
                    "-movflags", "empty_moov+default_base_moof+frag_keyframe", "-f", "mp4", str(path)],
                   check=True, timeout=120)
    return path


def probe(path: Path) -> dict:
    """Codec, frame count and duration of the first video stream, by decoding the whole file."""
    import json
    out = subprocess.run(["ffprobe", "-v", "error", "-count_frames", "-select_streams", "v:0",
                          "-show_entries", "stream=codec_name,nb_read_frames,duration,width,height",
                          "-show_entries", "format=duration", "-of", "json", str(path)],
                         capture_output=True, text=True, check=True, timeout=60).stdout
    data = json.loads(out)
    stream = data["streams"][0]
    return {"codec": stream["codec_name"], "frames": int(stream["nb_read_frames"]),
            "width": stream["width"], "duration": float(data["format"]["duration"])}
