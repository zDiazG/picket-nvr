"""A published recording is never replaced by a later upload with the same identifier."""

from __future__ import annotations

import shutil
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from harness import synthetic  # noqa: E402
from picket_storage import media, root as media_root  # noqa: E402
from picket_storage.publish import MediaConflict, publish_segment  # noqa: E402

INSTANCE = "3f6c0e0a-7c1e-4a55-9a43-1c2c9d8a5b10"
START = datetime(2026, 11, 1, 12, 0, tzinfo=timezone.utc)
SEGMENT = "11111111-1111-4111-8111-111111111111"


class NoOverwriteTests(unittest.TestCase):
    def setUp(self) -> None:
        synthetic.require_ffmpeg(self)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.root = self.base / "root"
        self.root.mkdir()
        (self.root / media_root.MARKER).write_text(
            f'version = 1\ncomponent = "storage"\ninstance_id = "{INSTANCE}"\ncreation_release = "0.1.0"\n',
            encoding="utf-8")
        self.source = synthetic.make_fragmented_mp4(self.base / "src.mp4", seconds=2.0)

    def upload(self, name: str) -> dict:
        staging = self.root / ".staging" / "cam01"
        staging.mkdir(parents=True, exist_ok=True)
        staged = staging / name
        shutil.copyfile(self.source, staged)
        return publish_segment(root=self.root, staged=staged, camera_id="cam01", instance_id=INSTANCE,
                               node_id="storage-node", start_utc=START, end_utc=START + timedelta(seconds=2.0),
                               segment_id=SEGMENT)

    def test_second_upload_with_the_same_identifier_is_refused(self) -> None:
        first = self.upload("first.mp4")
        media_path = self.root / first["relative_path"]
        before = media_path.read_bytes()
        with self.assertRaises(MediaConflict):
            self.upload("second.mp4")
        self.assertEqual(media_path.read_bytes(), before, "the recorded footage must be unchanged")
        self.assertTrue(any(p.is_file() for p in (self.root / ".quarantine").rglob("*")),
                        "the refused upload is kept as evidence")

    def test_a_clip_without_its_clip_id_is_refused_and_kept_as_evidence(self) -> None:
        staging = self.root / ".staging" / "cam01"
        staging.mkdir(parents=True, exist_ok=True)
        staged = staging / "clip.mp4"
        shutil.copyfile(self.source, staged)
        with self.assertRaises(media.MediaError):
            publish_segment(root=self.root, staged=staged, camera_id="cam01", instance_id=INSTANCE,
                            node_id="storage-node", kind="clip", start_utc=START,
                            end_utc=START + timedelta(seconds=2.0), segment_id=SEGMENT)
        self.assertFalse((self.root / "clips").exists())
        self.assertTrue(any(p.is_file() for p in (self.root / ".quarantine").rglob("*")))


if __name__ == "__main__":
    unittest.main()
