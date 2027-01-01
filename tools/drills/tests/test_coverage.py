"""Coverage drill over a synthetic media index built with the storage index schema.

The index is real: Index() creates the table, and rows are inserted with the production
column layout. Nothing here touches a storage state directory or media root.
"""

from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import io
import json
import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

DRILLS = Path(__file__).resolve().parents[1]
ROOT = DRILLS.parents[1]
sys.path.insert(0, str(ROOT / "services" / "storage" / "src"))

from picket_storage.index import Index  # noqa: E402
from picket_storage.timeutil import format_utc  # noqa: E402

_spec = importlib.util.spec_from_file_location("drill_coverage", DRILLS / "coverage.py")
coverage = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = coverage   # dataclasses look the module up by name while it loads
_spec.loader.exec_module(coverage)

T0 = datetime(2026, 11, 21, 10, 0, 0, tzinfo=timezone.utc)
WINDOW_SECONDS = 3600   # every test uses the window [T0, T0 + 1 h)


def at(seconds: float) -> str:
    return format_utc(T0 + timedelta(seconds=seconds))


class IndexFixture(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "index.sqlite3"
        Index(self.path).close()
        self.count = 0

    def add(self, start: float, end: float, *, camera: str = "cam01", integrity: str = "verified") -> None:
        self.count += 1
        segment_id = f"seg-{self.count:04d}"
        with contextlib.closing(sqlite3.connect(self.path)) as db:
            db.execute(
                "INSERT INTO segments (segment_id, camera_id, kind, relative_path, start_utc, end_utc, "
                "duration_ms, byte_length, sha256, integrity) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (segment_id, camera, "continuous", f"continuous/{camera}/{segment_id}.mp4",
                 at(start), at(end), int((end - start) * 1000), 100, "0" * 64, integrity))
            db.commit()

    def run_tool(self, *extra: str, index: Path | None = None) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        argv = ["--index", str(index or self.path), "--camera", "cam01", "--end", at(WINDOW_SECONDS),
                "--hours", "1", *extra]
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = coverage.main(argv)
        return code, out.getvalue(), err.getvalue()

    def run_json(self, *extra: str) -> tuple[int, dict, str]:
        report = Path(self.tmp.name) / "report.json"
        code, out, _err = self.run_tool(*extra, "--json", str(report))
        return code, json.loads(report.read_text(encoding="utf-8")), out


class TwelveSecondGap(IndexFixture):
    def setUp(self) -> None:
        super().setUp()
        self.add(0, 1000)
        self.add(1012, 2000)      # the deliberate 12 s gap from 1000 s to 1012 s
        self.add(2000, 3600)

    def test_the_gap_is_reported_exactly(self) -> None:
        code, report, out = self.run_json()
        self.assertEqual(code, 0)
        expected = {"start_utc": at(1000), "end_utc": at(1012), "seconds": 12.0}
        self.assertEqual(report["gaps"], [expected])
        self.assertEqual(report["largest_gap"], expected)
        self.assertEqual(report["covered_seconds"], 3588.0)
        self.assertEqual(report["segments"], 3)
        self.assertTrue(report["passed"])
        self.assertIn("gaps      1 longer than 5 s", out)

class ThreeSecondGap(IndexFixture):
    def setUp(self) -> None:
        super().setUp()
        self.add(0, 1000)
        self.add(1003, 3600)      # a 3 s gap: counted in the share, not listed at the default 5 s

    def test_a_gap_below_the_threshold_counts_but_is_not_listed(self) -> None:
        code, report, _out = self.run_json("--gap-seconds", "5")
        self.assertEqual(report["gaps"], [])
        self.assertEqual(report["largest_gap"]["seconds"], 3.0)
        self.assertEqual(report["covered_seconds"], 3597.0)
        self.assertEqual(code, 0)


class ShareAndEdges(IndexFixture):
    def test_mostly_gap_window_fails_the_share(self) -> None:
        self.add(0, 360)                       # 10 % of the window
        code, report, out = self.run_json()
        self.assertEqual(code, 1)
        self.assertFalse(report["passed"])
        self.assertEqual(report["covered_share"], 0.1)
        self.assertEqual(report["gaps"], [{"start_utc": at(360), "end_utc": at(3600), "seconds": 3240.0}])
        self.assertIn("result    FAIL", out)

    def test_fully_covered_window_passes(self) -> None:
        self.add(0, 1800)
        self.add(1800, 3600)
        code, report, out = self.run_json()
        self.assertEqual(code, 0)
        self.assertTrue(report["passed"])
        self.assertEqual(report["covered_share"], 1.0)
        self.assertEqual(report["gaps"], [])
        self.assertIsNone(report["largest_gap"])
        self.assertIn("largest   none", out)

    def test_time_missing_at_the_window_edges_is_a_gap(self) -> None:
        self.add(10, 3600)                     # recording starts 10 s into the window
        code, report, _out = self.run_json()
        self.assertEqual(report["gaps"], [{"start_utc": at(0), "end_utc": at(10), "seconds": 10.0}])
        self.assertEqual(code, 0)              # 99.72 % is above the default 0.99

    def test_unverified_and_other_camera_rows_do_not_count(self) -> None:
        self.add(0, 1800)
        self.add(1800, 3600, integrity="corrupt")
        self.add(0, 3600, camera="cam02")      # another camera covers the window and must not count
        code, report, _out = self.run_json()
        self.assertEqual(code, 1)
        self.assertEqual(report["covered_seconds"], 1800.0)
        self.assertEqual(report["gaps"], [{"start_utc": at(1800), "end_utc": at(3600), "seconds": 1800.0}])


class Refusals(IndexFixture):
    def test_missing_index_is_refused_and_not_created(self) -> None:
        missing = Path(self.tmp.name) / "absent.sqlite3"
        code, _out, err = self.run_tool(index=missing)
        self.assertEqual(code, 2)
        self.assertIn("index not found", err)
        self.assertFalse(missing.exists())

    def test_the_index_file_is_not_modified(self) -> None:
        self.add(0, 1000)
        self.add(1012, 3600)
        before = hashlib.sha256(self.path.read_bytes()).hexdigest()
        code, _report, _out = self.run_json()
        self.assertEqual(code, 0)
        self.assertEqual(hashlib.sha256(self.path.read_bytes()).hexdigest(), before)
        self.assertFalse(Path(f"{self.path}-journal").exists())

    def test_out_of_range_share_is_refused(self) -> None:
        self.add(0, 3600)
        code, _out, err = self.run_tool("--min-share", "1.5")
        self.assertEqual(code, 2)
        self.assertIn("--min-share", err)


if __name__ == "__main__":
    unittest.main()
