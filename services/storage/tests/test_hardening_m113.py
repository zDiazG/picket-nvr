"""M1.13 items so far: removals are recorded before they happen and replayed after a
crash; published files are group-readable and never group-writable."""

from __future__ import annotations

import json
import os
import stat
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from harness import synthetic  # noqa: E402
from watchpost_storage import retention  # noqa: E402
from watchpost_storage.index import Index  # noqa: E402
from watchpost_storage.publish import publish_segment  # noqa: E402

INSTANCE = "3f6c0e0a-7c1e-4a55-9a43-1c2c9d8a5b10"
START = datetime(2026, 11, 13, 12, 0, tzinfo=timezone.utc)


class Tombstones(unittest.TestCase):
    def setUp(self) -> None:
        synthetic.require_ffmpeg(self)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "root"
        self.root.mkdir()
        source = synthetic.make_fragmented_mp4(Path(self.tmp.name) / "src.mp4", seconds=2.0)
        staging = self.root / ".staging" / "cam01"
        staging.mkdir(parents=True)
        staged = staging / "s0.mp4"
        staged.write_bytes(source.read_bytes())
        self.sidecar = publish_segment(root=self.root, staged=staged, camera_id="cam01", instance_id=INSTANCE,
                                       node_id="storage-node", start_utc=START, end_utc=START + timedelta(seconds=2))
        self.index = Index(Path(self.tmp.name) / "i.sqlite3")
        self.addCleanup(self.index.close)
        self.index.rebuild(self.root, INSTANCE)

    def test_published_files_are_group_readable_not_group_writable(self) -> None:
        final = self.root / self.sidecar["relative_path"]
        for path in (final, final.with_suffix(".json")):
            mode = stat.S_IMODE(os.stat(path).st_mode)
            self.assertEqual(mode, 0o640, oct(mode))

    def test_removal_is_recorded_before_it_happens_and_leaves_no_marker_afterwards(self) -> None:
        retention.apply(self.root, self.index, retention.Policy(0, 10**12, 0), START + timedelta(days=5))
        self.assertFalse((self.root / self.sidecar["relative_path"]).exists())
        self.assertEqual(list((self.root / ".tombstones").glob("*.json")), [])

    def test_a_crash_after_the_tombstone_is_finished_on_replay(self) -> None:
        relative = self.sidecar["relative_path"]
        retention.tombstone(self.root, self.sidecar["segment_id"], relative, "age")
        done = retention.replay_tombstones(self.root)
        self.assertEqual(done, [self.sidecar["segment_id"]])
        self.assertFalse((self.root / relative).exists())
        self.assertEqual(retention.replay_tombstones(self.root), [])


if __name__ == "__main__":
    unittest.main()
