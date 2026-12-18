"""A picture that stops while the sound goes on.

The media is real: FFmpeg writes a fragmented MP4 whose picture ends after 2 s and whose sound runs
to 6 s. The reading of the picture's progress, the publication window and the recorder's restart
are checked on it. Nothing here needs a camera.
"""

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
from picket_storage import fmp4, media, publish  # noqa: E402

INSTANCE = "3f6c0e0a-7c1e-4a55-9a43-1c2c9d8a5b10"
CLOSED = datetime(2026, 12, 18, 6, 0, 0, tzinfo=timezone.utc)


class PictureProgress(unittest.TestCase):
    def setUp(self) -> None:
        synthetic.require_ffmpeg(self)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.stalled = synthetic.make_stalled_picture_mp4(self.base / "stalled.mp4")

    def test_the_picture_reaches_its_end_and_the_sound_reaches_further(self) -> None:
        reached = fmp4.written_seconds(self.stalled)
        self.assertAlmostEqual(reached["video"], 2.0, delta=0.3)
        self.assertAlmostEqual(reached["audio"], 6.0, delta=0.3)

    def test_a_file_cut_short_while_written_counts_only_its_complete_boxes(self) -> None:
        data = self.stalled.read_bytes()
        cut = self.base / "cut.mp4"
        last_moof = data.rindex(b"moof") - 4
        cut.write_bytes(data[: last_moof + 12])   # the last fragment header is cut short
        reached = fmp4.written_seconds(cut)
        full = fmp4.written_seconds(self.stalled)
        self.assertLess(sum(reached.values()), sum(full.values()), "the cut file reaches as far as the whole one")

    def test_a_file_with_only_its_initialization_reaches_nothing(self) -> None:
        data = self.stalled.read_bytes()
        init = self.base / "init.mp4"
        moov = data.index(b"moov") - 4
        moof = data.index(b"moof") - 4
        init.write_bytes(data[:moof])
        self.assertLess(moov, moof)
        self.assertEqual(fmp4.written_seconds(init).get("video"), None)

    def test_a_missing_or_unreadable_file_raises_media_error(self) -> None:
        bad = self.base / "bad.mp4"
        bad.write_bytes(b"\x00\x00\x00\x02junk")   # a box size smaller than its own header
        with self.assertRaises(media.MediaError):
            fmp4.written_seconds(bad)


class PublishedWindow(unittest.TestCase):
    def setUp(self) -> None:
        synthetic.require_ffmpeg(self)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.root = self.base / "root"
        self.root.mkdir()
        (self.root / ".picket-media.toml").write_text(
            f'version = 1\ncomponent = "storage"\ninstance_id = "{INSTANCE}"\ncreation_release = "0.1.0"\n')

    def test_the_window_is_the_picture_and_the_sound_tail_stays_outside_it(self) -> None:
        staging = self.root / ".staging" / "cam01"
        staging.mkdir(parents=True)
        staged = staging / "stalled.mp4"
        shutil.copyfile(synthetic.make_stalled_picture_mp4(self.base / "src.mp4"), staged)
        sidecar = publish.publish_segment(root=self.root, staged=staged, camera_id="cam01",
                                          instance_id=INSTANCE, node_id="storage-node", closed_utc=CLOSED)
        start = datetime.fromisoformat(sidecar["start_utc"].replace("Z", "+00:00"))
        end = datetime.fromisoformat(sidecar["end_utc"].replace("Z", "+00:00"))
        self.assertAlmostEqual((start - (CLOSED - timedelta(seconds=6))).total_seconds(), 0.0, delta=0.3)
        self.assertAlmostEqual((end - start).total_seconds(), 2.0, delta=0.3)
        self.assertAlmostEqual(sidecar["duration_ms"] / 1000, 2.0, delta=0.3)


if __name__ == "__main__":
    unittest.main()
