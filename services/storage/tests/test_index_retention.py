"""M1.5 acceptance on real media: reindexing reproduces the index, age, camera quota
and reserve each remove the oldest segments, removals stay inside the root, and a
wrong root or instance refuses to write.

The reserve test runs inside a 16 MiB tmpfs, so the reserve is real free space.
"""

from __future__ import annotations

import shutil
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = str(ROOT / "src")
sys.path.insert(0, SRC)
sys.path.insert(0, str(ROOT / "tests"))

from harness import small_fs, synthetic  # noqa: E402
from watchpost_storage import retention, root as media_root  # noqa: E402
from watchpost_storage.index import Index  # noqa: E402
from watchpost_storage.publish import publish_segment  # noqa: E402

INSTANCE = "3f6c0e0a-7c1e-4a55-9a43-1c2c9d8a5b10"
START = datetime(2026, 11, 13, 12, 0, 0, tzinfo=timezone.utc)


def write_marker(root: Path, instance: str = INSTANCE) -> None:
    (root / media_root.MARKER).write_text(
        f'version = 1\ncomponent = "storage"\ninstance_id = "{instance}"\ncreation_release = "0.1.0"\n',
        encoding="utf-8")


def publish_many(root: Path, source: Path, camera: str, count: int, first: datetime, seconds: float = 2.0) -> None:
    staging = root / ".staging" / camera
    staging.mkdir(parents=True, exist_ok=True)
    for i in range(count):
        staged = staging / f"s{i:04d}.mp4"
        shutil.copyfile(source, staged)
        start = first + timedelta(seconds=i * seconds)
        publish_segment(root=root, staged=staged, camera_id=camera, instance_id=INSTANCE,
                        node_id="storage-node", start_utc=start, end_utc=start + timedelta(seconds=seconds))


class IndexAndRetention(unittest.TestCase):
    def setUp(self) -> None:
        synthetic.require_ffmpeg(self)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.root = self.base / "root"
        self.root.mkdir()
        write_marker(self.root)
        self.source = synthetic.make_fragmented_mp4(self.base / "src.mp4", seconds=2.0)
        publish_many(self.root, self.source, "cam01", 6, START)

    def index(self, name: str = "index.sqlite3") -> Index:
        idx = Index(self.base / name)
        self.addCleanup(idx.close)
        return idx

    def media_count(self) -> int:
        return len(list((self.root / "continuous").rglob("*.mp4")))

    def test_reindex_reproduces_the_same_rows(self) -> None:
        first = self.index("a.sqlite3")
        count = first.rebuild(self.root, INSTANCE)
        self.assertEqual(count, 6)
        again = self.index("b.sqlite3")
        again.rebuild(self.root, INSTANCE)
        self.assertEqual(first.snapshot(), again.snapshot())
        self.assertEqual(self.media_count(), 6, "a rebuild deletes nothing")

    def test_deleted_index_is_rebuilt_from_sidecars(self) -> None:
        before = self.index("before.sqlite3")
        before.rebuild(self.root, INSTANCE)
        expected = before.snapshot()
        (self.base / "before.sqlite3").unlink()
        after = self.index("after.sqlite3")
        after.rebuild(self.root, INSTANCE)
        self.assertEqual(after.snapshot(), expected)

    def test_age_removes_only_the_old_segments(self) -> None:
        idx = self.index()
        idx.rebuild(self.root, INSTANCE)
        # Everything started at START; pretend "now" is 3 days later with a 2-day limit.
        outcome = retention.apply(self.root, idx, retention.Policy(2, 10**12, 0), START + timedelta(days=3))
        self.assertEqual(len(outcome.removed), 6)
        self.assertTrue(all(reason == "age" for _id, reason in outcome.removed))
        self.assertEqual(self.media_count(), 0)

    def test_age_keeps_recent_segments(self) -> None:
        idx = self.index()
        idx.rebuild(self.root, INSTANCE)
        outcome = retention.apply(self.root, idx, retention.Policy(2, 10**12, 0), START + timedelta(days=2, hours=0))
        self.assertEqual(outcome.removed, [])

    def test_camera_quota_removes_the_oldest_until_under_the_limit(self) -> None:
        idx = self.index()
        idx.rebuild(self.root, INSTANCE)
        sizes = [size for _id, _rel, size in idx.continuous_oldest_first()]
        limit = sum(sizes) - sizes[0] - sizes[1]          # the two oldest must go
        outcome = retention.apply(self.root, idx, retention.Policy(3650, limit, 0), START)
        removed = [segment for segment, reason in outcome.removed if reason == "camera-quota"]
        self.assertEqual(len(removed), 2)
        remaining = sum(size for _id, _rel, size in idx.continuous_oldest_first("cam01"))
        self.assertLessEqual(remaining, limit)
        self.assertEqual(self.media_count(), 4)

    def test_removal_never_leaves_the_media_root(self) -> None:
        outside = self.base / "outside.mp4"
        outside.write_bytes(b"not ours")
        idx = self.index()
        idx.rebuild(self.root, INSTANCE)
        idx.db.execute("UPDATE segments SET relative_path='../outside.mp4' WHERE segment_id="
                       "(SELECT segment_id FROM segments ORDER BY start_utc LIMIT 1)")
        idx.db.commit()
        with self.assertRaises(RuntimeError):
            retention.apply(self.root, idx, retention.Policy(1, 10**12, 0), START + timedelta(days=9))
        self.assertTrue(outside.exists())


class WrongRoot(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "root"
        self.root.mkdir()

    def test_missing_marker_refuses(self) -> None:
        with self.assertRaisesRegex(media_root.RootRefused, "marker is missing"):
            media_root.verify(self.root, INSTANCE)

    def test_other_instance_refuses(self) -> None:
        write_marker(self.root, instance="11111111-2222-4333-8444-555555555555")
        with self.assertRaisesRegex(media_root.RootRefused, "another instance"):
            media_root.verify(self.root, INSTANCE)

    def test_other_filesystem_refuses(self) -> None:
        write_marker(self.root)
        import os
        with self.assertRaisesRegex(media_root.RootRefused, "configured filesystem"):
            media_root.verify(self.root, INSTANCE, expected_device=os.stat(self.root).st_dev + 1)

    def test_correct_root_is_accepted(self) -> None:
        import os
        write_marker(self.root)
        marker = media_root.verify(self.root, INSTANCE, expected_device=os.stat(self.root).st_dev)
        self.assertEqual(marker.instance_id, INSTANCE)


class ReserveOnASmallFilesystem(unittest.TestCase):
    def setUp(self) -> None:
        small_fs.require_small_filesystem(self)
        synthetic.require_ffmpeg(self)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.source = synthetic.make_fragmented_mp4(Path(self.tmp.name) / "src.mp4", seconds=2.0, size="640x480")

    def run_case(self, reserve_bytes: int) -> dict:
        script = f"""
import sys, json, shutil, os
sys.path.insert(0, {SRC!r})
from pathlib import Path
from datetime import datetime, timedelta, timezone
from watchpost_storage import retention, root as media_root
from watchpost_storage.index import Index
from watchpost_storage.publish import publish_segment
root = Path(mount) / "root"
root.mkdir()
(root / media_root.MARKER).write_text('version = 1\\ncomponent = "storage"\\ninstance_id = "{INSTANCE}"\\ncreation_release = "0.1.0"\\n')
start = datetime(2026, 11, 13, 12, 0, 0, tzinfo=timezone.utc)
staging = root / ".staging" / "cam01"
staging.mkdir(parents=True)
for i in range(6):
    staged = staging / f"s{{i}}.mp4"
    shutil.copyfile({str(self.source)!r}, staged)
    s = start + timedelta(seconds=i * 2)
    publish_segment(root=root, staged=staged, camera_id="cam01", instance_id="{INSTANCE}",
                    node_id="storage-node", start_utc=s, end_utc=s + timedelta(seconds=2))
idx = Index(Path(mount) / "index.sqlite3")
idx.rebuild(root, "{INSTANCE}")
rows_before = len(idx.snapshot())
outcome = retention.apply(root, idx, retention.Policy(3650, 10**12, {reserve_bytes}), start)
report["rows_before"] = rows_before
report["free_after_publish"] = retention.free_bytes(root)
report["removed"] = [reason for _id, reason in outcome.removed]
report["pressure"] = outcome.pressure
report["free_after"] = outcome.free_bytes_after
report["left"] = len(idx.snapshot())
"""
        return small_fs.run_in_small_filesystem(16, script)

    def test_reserve_removes_the_oldest_until_free_space_is_back(self) -> None:
        measured = self.run_case(0)
        # Ask for a little more free space than is left after publishing, so at least
        # one removal is needed and the removal can satisfy the reserve.
        reserve = measured["free_after_publish"] + 16 * 1024
        report = self.run_case(reserve)
        self.assertEqual(report["rows_before"], 6)
        self.assertIn("reserve", report["removed"])
        self.assertFalse(report["pressure"])
        self.assertGreaterEqual(report["free_after"], reserve)

    def test_unreachable_reserve_reports_pressure(self) -> None:
        report = self.run_case(10 ** 12)
        self.assertTrue(report["pressure"])
        self.assertEqual(report["left"], 0)


if __name__ == "__main__":
    unittest.main()
