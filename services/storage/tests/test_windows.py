"""Repair of continuous sidecars whose window was taken from the container length.

The media is synthetic: a picture that ends after 2 s while its sound runs to 6 s. Each sidecar is
written the way the old publication wrote it: end_utc and duration_ms from the container.
"""

import contextlib
import io
import json
import os
import shutil
import stat
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from harness import synthetic  # noqa: E402
from picket_storage import media, windows  # noqa: E402
from picket_storage.publish import utc_text  # noqa: E402

INSTANCE = "3f6c0e0a-7c1e-4a55-9a43-1c2c9d8a5b10"
START = datetime(2026, 12, 14, 7, 0, 0, tzinfo=timezone.utc)
SEGMENTS = {
    "long": "0190a000-0000-7000-8000-000000000001",
    "right": "0190a000-0000-7000-8000-000000000002",
    "missing": "0190a000-0000-7000-8000-000000000003",
    "garbage": "0190a000-0000-7000-8000-000000000004",
}


class WindowRepair(unittest.TestCase):
    def setUp(self) -> None:
        synthetic.require_ffmpeg(self)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "media"
        self.source = synthetic.make_stalled_picture_mp4(Path(self.tmp.name) / "source" / "stalled.mp4")

    def relative(self, segment: str, kind: str = "continuous") -> Path:
        folder = "continuous" if kind == "continuous" else "clips"
        return Path(folder) / "cam01" / "2026" / "12" / "14" / f"{segment}.mp4"

    def write_segment(self, segment: str, *, end_s: float, duration_ms: int, kind: str = "continuous",
                      start: datetime = START, keep_media: bool = True, media_bytes: bytes | None = None) -> Path:
        """A media file and sidecar at the old publication's positions. end_s is the window's length."""
        media_path = self.root / self.relative(segment, kind)
        media_path.parent.mkdir(parents=True, exist_ok=True)
        if keep_media:
            if media_bytes is None:
                shutil.copyfile(self.source, media_path)
            else:
                media_path.write_bytes(media_bytes)
        sidecar = {
            "version": 1,
            "instance_id": INSTANCE,
            "camera_id": "cam01",
            "segment_id": segment,
            "kind": kind,
            "relative_path": str(self.relative(segment, kind)),
            "start_utc": utc_text(start),
            "end_utc": utc_text(start + timedelta(seconds=end_s)),
            "precision": "millisecond",
            "duration_ms": duration_ms,
            "byte_length": media_path.stat().st_size if keep_media else 1234,
            "init_byte_length": 800,
            "sha256": "ab" * 32,
            "container": "mp4",
            "video_codec": "h264",
            "audio_codec": "aac",
            "audio_complete": True,
            "created_utc": utc_text(start),
            "source": {"node_id": "node-a", "profile": "secondary"},
        }
        json_path = media_path.with_suffix(".json")
        json_path.write_text(json.dumps(sidecar, sort_keys=True, indent=2) + "\n", encoding="utf-8")
        return json_path

    def run_tool(self, *args: str) -> tuple[int, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = windows.main(["--root", str(self.root), *args])
        return code, out.getvalue()

    def test_a_window_longer_than_the_picture_is_shortened_and_nothing_else_changes(self) -> None:
        path = self.write_segment(SEGMENTS["long"], end_s=6.0, duration_ms=6000)
        before = json.loads(path.read_text(encoding="utf-8"))

        code, out = self.run_tool("check")
        self.assertEqual(code, 0)
        self.assertIn("long=1", out)

        code, out = self.run_tool("apply", "--yes")
        self.assertEqual(code, 0)
        self.assertIn("rewritten=1", out)
        after = json.loads(path.read_text(encoding="utf-8"))

        self.assertEqual(after["start_utc"], before["start_utc"])
        self.assertEqual(after["sha256"], before["sha256"])
        self.assertEqual(after["byte_length"], before["byte_length"])
        picture = media.probe(path.with_suffix(".mp4")).video_duration_s
        self.assertGreater(picture, 1.5)
        self.assertLess(picture, 2.5)
        self.assertEqual(after["end_utc"], utc_text(START + timedelta(seconds=picture)))
        self.assertEqual(after["duration_ms"], round(picture * 1000))
        changed = {key for key in before if before[key] != after[key]}
        self.assertEqual(changed, {"end_utc", "duration_ms"})

    def test_a_window_that_already_matches_the_picture_is_not_touched(self) -> None:
        path = self.write_segment(SEGMENTS["right"], end_s=2.0, duration_ms=2000)
        before = path.read_bytes()
        code, out = self.run_tool("check")
        self.assertIn("long=0", out)
        self.assertIn("ok=1", out)
        code, out = self.run_tool("apply", "--yes")
        self.assertIn("rewritten=0", out)
        self.assertEqual(path.read_bytes(), before)

    def test_a_window_within_the_tolerance_is_left_alone(self) -> None:
        path = self.write_segment(SEGMENTS["right"], end_s=2.5, duration_ms=2500)
        before = path.read_bytes()
        code, out = self.run_tool("apply", "--yes")
        self.assertIn("rewritten=0", out)
        self.assertEqual(path.read_bytes(), before)

    def test_a_clip_is_not_scanned_or_changed(self) -> None:
        clip = self.write_segment("0190a000-0000-7000-8000-000000000009", end_s=6.0, duration_ms=6000,
                                  kind="clip")
        before = clip.read_bytes()
        code, out = self.run_tool("check")
        self.assertIn("sidecars=0", out)
        code, out = self.run_tool("apply", "--yes")
        self.assertIn("sidecars=0", out)
        self.assertEqual(clip.read_bytes(), before)

    def test_missing_media_is_reported_and_its_sidecar_is_kept(self) -> None:
        path = self.write_segment(SEGMENTS["missing"], end_s=6.0, duration_ms=6000, keep_media=False)
        before = path.read_bytes()
        code, out = self.run_tool("check")
        self.assertIn(f"missing   continuous/cam01/2026/12/14/{SEGMENTS['missing']}.json", out)
        self.assertIn("missing=1", out)
        code, out = self.run_tool("apply", "--yes")
        self.assertIn("missing=1", out)
        self.assertEqual(path.read_bytes(), before)
        self.assertFalse(path.with_suffix(".mp4").exists())

    def test_unreadable_media_is_reported_and_its_sidecar_is_kept(self) -> None:
        path = self.write_segment(SEGMENTS["garbage"], end_s=6.0, duration_ms=6000,
                                  media_bytes=b"not an mp4 file at all")
        before = path.read_bytes()
        code, out = self.run_tool("check")
        self.assertIn("unreadable=1", out)
        code, out = self.run_tool("apply", "--yes")
        self.assertIn("unreadable=1", out)
        self.assertEqual(path.read_bytes(), before)

    def test_a_second_apply_changes_nothing(self) -> None:
        path = self.write_segment(SEGMENTS["long"], end_s=6.0, duration_ms=6000)
        self.run_tool("apply", "--yes")
        first = path.read_bytes()
        code, out = self.run_tool("apply", "--yes")
        self.assertEqual(code, 0)
        self.assertIn("rewritten=0", out)
        self.assertEqual(path.read_bytes(), first)
        code, out = self.run_tool("check")
        self.assertIn("long=0", out)

    def test_the_mode_is_kept_and_no_temporary_file_is_left(self) -> None:
        path = self.write_segment(SEGMENTS["long"], end_s=6.0, duration_ms=6000)
        os.chmod(path, 0o640)
        self.run_tool("apply", "--yes")
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o640)
        leftovers = [p.name for p in path.parent.iterdir() if p.name.startswith(".")]
        self.assertEqual(leftovers, [])

    def test_apply_refuses_without_yes_and_writes_nothing(self) -> None:
        path = self.write_segment(SEGMENTS["long"], end_s=6.0, duration_ms=6000)
        before = path.read_bytes()
        code, _ = self.run_tool("apply")
        self.assertEqual(code, 2)
        self.assertEqual(path.read_bytes(), before)

    def test_a_missing_media_root_has_no_sidecars(self) -> None:
        self.assertEqual(windows.examine(Path(self.tmp.name) / "absent"), [])


if __name__ == "__main__":
    unittest.main()
