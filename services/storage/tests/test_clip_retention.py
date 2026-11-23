"""Clip retention: age and total bytes, the same tombstone path as continuous footage, pins honored."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from harness.node import NodeFixture  # noqa: E402
from watchpost_storage import pins, retention  # noqa: E402
from watchpost_storage.ids import uuid7  # noqa: E402
from watchpost_storage.index import Index  # noqa: E402

NOW = datetime(2026, 11, 13, 12, 0, 0, tzinfo=timezone.utc)
SIZE = 1000


class ClipRetention(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "root"
        self.root.mkdir()
        self.index = Index(Path(self.tmp.name) / "index.sqlite3")
        self.addCleanup(self.index.close)

    def add(self, kind: str, age_days: float, camera: str = "cam01") -> tuple[str, Path]:
        """Write a media file and its sidecar, and index it. Returns (segment id, media path)."""
        segment_id = uuid7()
        start = NOW - timedelta(days=age_days)
        relative = (f"{'clips' if kind == 'clip' else 'continuous'}/{camera}/{start:%Y/%m/%d}/{segment_id}.mp4")
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x" * SIZE)
        sidecar = {"segment_id": segment_id, "camera_id": camera, "kind": kind, "relative_path": relative,
                   "start_utc": start.strftime("%Y-%m-%dT%H:%M:%SZ"),
                   "end_utc": (start + timedelta(seconds=10)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                   "duration_ms": 10000, "byte_length": SIZE, "sha256": "0" * 64}
        path.with_suffix(".json").write_text(json.dumps(sidecar))
        self.index.add_sidecar(sidecar)
        return segment_id, path

    def apply(self, **policy) -> retention.Outcome:
        with self.index.lock:
            return retention.apply(self.root, self.index,
                                   retention.Policy(3650, 10**12, 0, **policy), NOW)

    def test_age_removes_old_clips_only_and_leaves_continuous_footage_alone(self) -> None:
        old, old_path = self.add("clip", 40)
        _new, new_path = self.add("clip", 5)
        _seg, seg_path = self.add("continuous", 40)
        outcome = self.apply(clips_max_age_days=30)
        self.assertEqual(outcome.removed, [(old, "clip-age")])
        self.assertFalse(old_path.exists() or old_path.with_suffix(".json").exists())
        self.assertTrue(new_path.exists() and seg_path.exists())
        self.assertEqual(list((self.root / ".tombstones").glob("*")), [], "tombstones are finished")

    def test_byte_limit_removes_the_oldest_clips_across_cameras(self) -> None:
        ids = [self.add("clip", age, camera)[0] for age, camera in ((9, "cam01"), (8, "cam02"), (7, "cam01"), (6, "cam02"))]
        outcome = self.apply(clips_max_bytes=2 * SIZE + 500)
        self.assertEqual(outcome.removed, [(ids[0], "clip-quota"), (ids[1], "clip-quota")])
        self.assertEqual(len(self.index.clips_oldest_first()), 2)

    def test_a_pinned_clip_is_kept_and_still_counts(self) -> None:
        oldest, path = self.add("clip", 9)
        second, second_path = self.add("clip", 8)
        third, _ = self.add("clip", 7)
        pins.add(self.root, "backup-1", [(oldest, str(path.relative_to(self.root)), SIZE)], now=NOW)
        outcome = self.apply(clips_max_bytes=SIZE)
        self.assertEqual(outcome.removed, [(second, "clip-quota"), (third, "clip-quota")],
                         "the pin skips the oldest, counts toward the total, and the quota is still met")
        self.assertEqual(outcome.pinned_skipped, [oldest])
        self.assertTrue(path.exists() and path.with_suffix(".json").exists())
        self.assertFalse(second_path.exists())
        self.assertEqual([row[0] for row in self.index.clips_oldest_first()], [oldest])

    def test_a_pinned_clip_is_kept_by_age_too(self) -> None:
        clip, path = self.add("clip", 100)
        pins.add(self.root, "backup-1", [(clip, str(path.relative_to(self.root)), SIZE)], now=NOW)
        self.assertEqual(self.apply(clips_max_age_days=30).removed, [])
        self.assertTrue(path.exists())

    def test_no_clip_limits_means_clips_are_kept(self) -> None:
        _clip, path = self.add("clip", 4000)
        self.assertEqual(self.apply().removed, [])
        self.assertTrue(path.exists())

    def test_the_service_tick_applies_the_configured_clip_limits(self) -> None:
        node = NodeFixture(self)   # retention.clips in the fixture: 90 days, 50 GiB
        root = node.media
        segment_id = uuid7()
        start = NOW - timedelta(days=120)
        relative = f"clips/cam01/{start:%Y/%m/%d}/{segment_id}.mp4"
        (root / relative).parent.mkdir(parents=True)
        (root / relative).write_bytes(b"x" * SIZE)
        sidecar = {"segment_id": segment_id, "camera_id": "cam01", "kind": "clip", "relative_path": relative,
                   "start_utc": start.strftime("%Y-%m-%dT%H:%M:%SZ"), "end_utc": start.strftime("%Y-%m-%dT%H:%M:%SZ"),
                   "duration_ms": 1000, "byte_length": SIZE, "sha256": "0" * 64}
        (root / relative).with_suffix(".json").write_text(json.dumps(sidecar))
        node.service.index.add_sidecar(sidecar)
        status = node.service.maintenance(NOW)
        self.assertEqual(status["removed_this_tick"], 1)
        self.assertFalse((root / relative).exists())


if __name__ == "__main__":
    unittest.main()
