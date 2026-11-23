"""Review finding 10: a recorder killed while it reads a live RTSP source.

The source is real H.264 over RTSP (tests/harness/rtsp_live.py). The recorder process
group gets SIGKILL with a segment open, as a power cut would; a new recorder starts on
the same root. Only valid, hash-matching segments may remain, and what the crash left
must be in quarantine.
"""

from __future__ import annotations

import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from harness import synthetic  # noqa: E402
from harness.rtsp_live import LiveRtspSource  # noqa: E402
from test_recorder_m14 import INSTANCE, recorder_command, start, stop_group  # noqa: E402
from watchpost_storage import media, recovery  # noqa: E402


def sidecars(root: Path) -> list[Path]:
    base = root / "continuous"
    return sorted(base.rglob("*.json")) if base.is_dir() else []


class KillWhileReadingLiveRtsp(unittest.TestCase):
    def setUp(self) -> None:
        synthetic.require_ffmpeg(self)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.source = LiveRtspSource().start()
        self.addCleanup(self.source.close)
        self.root = self.base / "root"

    def test_a_killed_recorder_leaves_only_valid_segments_and_quarantines_the_rest(self) -> None:
        proc = start(recorder_command(self.root, "cam01", self.source.url, 120), self.base / "first.log")
        try:
            end = time.monotonic() + 60
            while time.monotonic() < end and not sidecars(self.root):
                time.sleep(0.2)
            self.assertTrue(sidecars(self.root), (self.base / "first.log").read_text(errors="replace")[-500:])
            time.sleep(1.5)   # a new segment is open now
            staging = self.root / ".staging" / "cam01"
            self.assertTrue(list(staging.glob("*.mp4")), "a segment should be open when the kill lands")
            self.assertEqual(self.source.sessions, 1, "the recorder read the live source")
        finally:
            stop_group(proc)
        before = len(sidecars(self.root))

        second = start(recorder_command(self.root, "cam01", self.source.url, 8), self.base / "second.log")
        try:
            second.wait(timeout=90)
        finally:
            stop_group(second)
        log = (self.base / "second.log").read_text(errors="replace")
        self.assertEqual(second.returncode, 0, log[-500:])
        self.assertRegex(log, r"reconcile: valid=[1-9][0-9]* quarantined=[1-9]")
        self.assertEqual(self.source.sessions, 2, "the restarted recorder joined the live source again")

        quarantine = self.root / ".quarantine"
        self.assertTrue(list(quarantine.glob("*.mp4")), "the interrupted segment is kept as evidence")
        report = recovery.reconcile(self.root, INSTANCE, camera_id="cam01")
        self.assertEqual(report.quarantined, [], "a second reconciliation finds nothing wrong")
        self.assertGreater(len(sidecars(self.root)), before, "recording resumed after the restart")
        for sidecar in sidecars(self.root):
            data = sidecar.read_text()
            path = sidecar.with_suffix(".mp4")
            digest, size = media.sha256_and_size(path)
            self.assertIn(digest, data)
            self.assertGreater(size, 0)
            self.assertGreater(media.probe(path).duration_s, 0)
        orphans = [p for p in (self.root / "continuous").rglob("*.mp4") if not p.with_suffix(".json").exists()]
        self.assertEqual(orphans, [])


if __name__ == "__main__":
    unittest.main()
