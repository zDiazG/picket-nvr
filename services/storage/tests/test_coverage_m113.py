"""M1.13: coverage and gaps from the index, the integrity state, the index migration
and age retention over timestamps that carry an offset."""

from __future__ import annotations

import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from watchpost_storage import retention  # noqa: E402
from watchpost_storage.index import SCHEMA_VERSION, Index  # noqa: E402
from watchpost_storage.timeutil import parse_utc  # noqa: E402

T0 = datetime(2026, 11, 14, 10, 0, 0, tzinfo=timezone.utc)


def stamp(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%S.") + f"{moment.microsecond // 1000:03d}Z"


class Fixture(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.root = self.base / "root"
        self.root.mkdir()
        self.index = Index(self.base / "index.sqlite3")
        self.addCleanup(self.index.close)
        self.count = 0

    def add(self, camera: str, start: datetime, seconds: float, *, write_file: bool = True,
            start_text: str | None = None) -> str:
        self.count += 1
        segment_id = f"00000000-0000-7000-8000-{self.count:012d}"
        relative = f"continuous/{camera}/{segment_id}.mp4"
        data = b"x" * 100
        if write_file:
            path = self.root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        end = start + timedelta(seconds=seconds)
        with self.index.db:
            self.index.db.execute(
                "INSERT INTO segments (segment_id, camera_id, kind, relative_path, start_utc, end_utc, "
                "duration_ms, byte_length, sha256) VALUES (?,?,?,?,?,?,?,?,?)",
                (segment_id, camera, "continuous", relative, start_text or stamp(start), stamp(end),
                 int(seconds * 1000), len(data), "0" * 64))
        return segment_id


class Coverage(Fixture):
    def test_contiguous_segments_form_one_interval_and_no_gap(self) -> None:
        for n in range(4):
            self.add("cam01", T0 + timedelta(seconds=300 * n), 300)
        covered, gaps = self.index.coverage("cam01")
        self.assertEqual(len(covered), 1)
        self.assertEqual(covered[0].seconds, 1200)
        self.assertEqual(gaps, [])

    def test_a_missing_segment_is_reported_as_a_gap(self) -> None:
        self.add("cam01", T0, 300)
        self.add("cam01", T0 + timedelta(seconds=600), 300)
        covered, gaps = self.index.coverage("cam01")
        self.assertEqual(len(covered), 2)
        self.assertEqual([g.seconds for g in gaps], [300])
        self.assertEqual(gaps[0].start, T0 + timedelta(seconds=300))

    def test_a_small_overlap_or_seam_is_not_a_gap(self) -> None:
        self.add("cam01", T0, 300)
        self.add("cam01", T0 + timedelta(seconds=300.8), 300)   # 0.8 s seam
        self.add("cam01", T0 + timedelta(seconds=599.5), 300)   # 1.3 s overlap
        covered, gaps = self.index.coverage("cam01")
        self.assertEqual(len(covered), 1)
        self.assertEqual(gaps, [])

    def test_cameras_are_independent(self) -> None:
        self.add("cam01", T0, 300)
        self.add("cam02", T0 + timedelta(hours=1), 300)
        self.assertEqual(len(self.index.coverage("cam01")[0]), 1)
        self.assertEqual(self.index.coverage("cam03"), ([], []))

    def test_damaged_segments_are_not_playable_coverage(self) -> None:
        self.add("cam01", T0, 300)
        middle = self.add("cam01", T0 + timedelta(seconds=300), 300)
        self.add("cam01", T0 + timedelta(seconds=600), 300)
        (self.root / f"continuous/cam01/{middle}.mp4").unlink()
        counts = self.index.check_files(self.root)
        self.assertEqual(counts, {"verified": 2, "missing": 1, "corrupt": 0})
        covered, gaps = self.index.coverage("cam01")
        self.assertEqual(len(covered), 2)
        self.assertEqual([g.seconds for g in gaps], [300])

    def test_a_size_change_is_corrupt_and_a_digest_change_needs_the_deep_check(self) -> None:
        one = self.add("cam01", T0, 300)
        two = self.add("cam01", T0 + timedelta(seconds=300), 300)
        (self.root / f"continuous/cam01/{one}.mp4").write_bytes(b"short")
        (self.root / f"continuous/cam01/{two}.mp4").write_bytes(b"y" * 100)   # same size, other bytes
        self.assertEqual(self.index.check_files(self.root), {"verified": 1, "missing": 0, "corrupt": 1})
        self.assertEqual(self.index.check_files(self.root, deep=True), {"verified": 0, "missing": 0, "corrupt": 2})

    def test_window_filter(self) -> None:
        for n in range(4):
            self.add("cam01", T0 + timedelta(seconds=600 * n), 300)
        covered, gaps = self.index.coverage("cam01", since=T0 + timedelta(seconds=700),
                                            until=T0 + timedelta(seconds=1300))
        self.assertEqual(len(covered), 2)
        self.assertEqual(len(gaps), 1)


class Migration(unittest.TestCase):
    def test_a_version_one_index_gains_the_integrity_column_and_keeps_its_rows(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "old.sqlite3"
            db = sqlite3.connect(path)
            db.executescript("""
                CREATE TABLE segments (segment_id TEXT PRIMARY KEY, camera_id TEXT NOT NULL, kind TEXT NOT NULL,
                  relative_path TEXT NOT NULL UNIQUE, start_utc TEXT NOT NULL, end_utc TEXT NOT NULL,
                  duration_ms INTEGER NOT NULL, byte_length INTEGER NOT NULL, sha256 TEXT NOT NULL);
                INSERT INTO segments VALUES ('a','cam01','continuous','continuous/cam01/a.mp4',
                  '2026-11-14T10:00:00.000Z','2026-11-14T10:05:00.000Z',300000,10,'00');
            """)
            db.commit()
            db.close()
            index = Index(path)
            try:
                self.assertEqual(index.db.execute("SELECT integrity FROM segments").fetchone()[0], "verified")
                self.assertEqual(index.db.execute("PRAGMA user_version").fetchone()[0], SCHEMA_VERSION)
                self.assertEqual(index.db.execute("SELECT origin, source_node FROM segments").fetchone(), (None, None))
            finally:
                index.close()
            again = Index(path)    # opening twice is harmless
            again.close()


class AgeWithOffsets(Fixture):
    def test_a_stamp_with_an_offset_is_compared_as_the_instant_it_names(self) -> None:
        # 2026-11-12T01:00:00+02:00 is 2026-11-11T23:00:00Z: older than a 2-day limit at 2026-11-14T00:00Z.
        old = self.add("cam01", T0, 300, start_text="2026-11-12T01:00:00.000+02:00")
        # 2026-11-13T23:30:00-03:00 is 2026-11-14T02:30:00Z: newer than the cutoff.
        new = self.add("cam01", T0 + timedelta(seconds=300), 300, start_text="2026-11-13T23:30:00.000-03:00")
        now = datetime(2026, 11, 14, 0, 0, 0, tzinfo=timezone.utc) + timedelta(days=0)
        outcome = retention.apply(self.root, self.index, retention.Policy(2, 10**12, 0), now)
        self.assertEqual([segment for segment, _reason in outcome.removed], [old])
        self.assertIsNotNone(self.index.db.execute("SELECT 1 FROM segments WHERE segment_id=?", (new,)).fetchone())

    def test_parse_refuses_a_stamp_without_a_zone(self) -> None:
        with self.assertRaises(ValueError):
            parse_utc("2026-11-14T10:00:00")


if __name__ == "__main__":
    unittest.main()
