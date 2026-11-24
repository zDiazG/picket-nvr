"""Restore drill over archives made by the real backup module from a synthetic node.

The node has a media root with three published segments (ffmpeg makes the MP4s), a state
directory with an index and a database, and a configuration. Archives come from
backup.create, and the drill restores them into its own temporary directory. The
corruption test flips one byte of a segment inside an archive copy.
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import shutil
import sqlite3
import sys
import tarfile
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

DRILLS = Path(__file__).resolve().parents[1]
ROOT = DRILLS.parents[1]
STORAGE = ROOT / "services" / "storage"
sys.path.insert(0, str(STORAGE / "src"))
sys.path.insert(0, str(STORAGE / "tests"))

from harness import synthetic  # noqa: E402
from picket_storage import backup  # noqa: E402
from picket_storage import root as media_root  # noqa: E402
from picket_storage.index import Index  # noqa: E402
from picket_storage.publish import publish_segment  # noqa: E402

_spec = importlib.util.spec_from_file_location("drill_restore", DRILLS / "restore.py")
restore = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = restore   # dataclasses look the module up by name while it loads
_spec.loader.exec_module(restore)

INSTANCE = "3f6c0e0a-7c1e-4a55-9a43-1c2c9d8a5b10"
START = datetime(2026, 11, 13, 12, 0, 0, tzinfo=timezone.utc)
FIXTURE = STORAGE / "tests" / "fixtures" / "contracts" / "full-example.toml"


def tree(base: Path) -> dict[str, tuple[int, int]]:
    """Every file under base with its size and modification time, for before/after checks."""
    return {p.relative_to(base).as_posix(): (p.stat().st_size, p.stat().st_mtime_ns)
            for p in sorted(base.rglob("*")) if p.is_file()}


def flip_one_byte(archive: Path, member: str) -> None:
    """Change one byte inside a member's data. The manifest and the tar headers stay as they were."""
    with tarfile.open(archive, "r:") as tar:
        info = tar.getmember(member)
        offset, size = info.offset_data, info.size
    with archive.open("r+b") as stream:
        stream.seek(offset + size // 2)
        original = stream.read(1)
        stream.seek(-1, 1)
        stream.write(bytes([original[0] ^ 0xFF]))


class Node(unittest.TestCase):
    def setUp(self) -> None:
        synthetic.require_ffmpeg(self)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)

        self.root = self.base / "media"
        self.root.mkdir()
        media_root.init(self.root, INSTANCE)
        source = synthetic.make_fragmented_mp4(self.base / "src.mp4", seconds=2.0)
        staging = self.root / ".staging" / "cam01"
        staging.mkdir(parents=True)
        self.segment_ids = []
        for number in range(3):
            staged = staging / f"s{number}.mp4"
            shutil.copyfile(source, staged)
            start = START + timedelta(seconds=number * 2)
            sidecar = publish_segment(root=self.root, staged=staged, camera_id="cam01", instance_id=INSTANCE,
                                      node_id="storage-node", start_utc=start, end_utc=start + timedelta(seconds=2))
            self.segment_ids.append(sidecar["segment_id"])

        self.state = self.base / "state"
        self.state.mkdir()
        index = Index(self.state / "index.sqlite3")
        index.rebuild(self.root, INSTANCE)
        index.close()
        with contextlib.closing(sqlite3.connect(self.state / "accounts.sqlite3")) as db:
            db.execute("CREATE TABLE t (v TEXT)")
            db.execute("INSERT INTO t VALUES ('alice')")
            db.commit()

        etc = self.base / "etc"
        etc.mkdir()
        self.config = etc / "storage.toml"
        self.config.write_text(FIXTURE.read_text(encoding="utf-8").replace("/srv/picket/media", str(self.root)))

    def create(self, name: str, **selection) -> Path:
        output = self.base / "out" / name
        backup.create(config_path=self.config, state_dir=self.state, output=output, **selection)
        return output

    def archive_with_media(self) -> Path:
        return self.create("with-media.tar", segment_ids=self.segment_ids)


class RestoreDrill(Node):
    def test_fresh_archive_passes(self) -> None:
        outcome = restore.run_drill(self.archive_with_media())
        self.assertTrue(outcome.passed, outcome.reasons)
        self.assertEqual(outcome.reasons, [])
        self.assertEqual(outcome.facts["snapshot_segments"], 3)
        self.assertEqual(outcome.facts["restored_media"], 3)
        self.assertEqual(outcome.facts["index_rows"], 3)

    def test_the_source_tree_is_not_written(self) -> None:
        archive = self.archive_with_media()
        before = (tree(self.root), tree(self.state))
        outcome = restore.run_drill(archive)
        self.assertTrue(outcome.passed, outcome.reasons)
        self.assertEqual((tree(self.root), tree(self.state)), before)

    def test_a_corrupted_segment_in_the_archive_copy_fails_with_the_reason(self) -> None:
        copy = self.base / "copy.tar"
        shutil.copyfile(self.archive_with_media(), copy)
        with tarfile.open(copy, "r:") as tar:
            member = next(n for n in tar.getnames() if n.startswith("media/") and n.endswith(".mp4"))
        flip_one_byte(copy, member)

        outcome = restore.run_drill(copy)
        self.assertFalse(outcome.passed)
        self.assertEqual(outcome.reasons, [f"archive check failed: checksum mismatch: {member}"])
        self.assertNotIn("restored_media", outcome.facts)

    def test_an_archive_without_media_fails_with_the_reason(self) -> None:
        outcome = restore.run_drill(self.create("state-only.tar"))
        self.assertFalse(outcome.passed)
        self.assertIn("archive holds no media", outcome.reasons[0])

    def test_cli_exit_codes(self) -> None:
        good = self.archive_with_media()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(restore.main([str(good)]), 0)
        self.assertIn("result             PASS", out.getvalue())

        copy = self.base / "copy.tar"
        shutil.copyfile(good, copy)
        with tarfile.open(copy, "r:") as tar:
            member = next(n for n in tar.getnames() if n.startswith("media/") and n.endswith(".mp4"))
        flip_one_byte(copy, member)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(restore.main([str(copy)]), 1)
        self.assertIn("checksum mismatch", out.getvalue())
        self.assertIn("result             FAIL", out.getvalue())

        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(restore.main([str(self.base / "absent.tar")]), 2)
        self.assertIn("archive not found", err.getvalue())


class SnapshotComparison(unittest.TestCase):
    def test_missing_and_extra_ids_are_named(self) -> None:
        reasons = restore.compare_segment_sets(["a", "b", "c"], ["a", "c", "d"])
        self.assertEqual(len(reasons), 2)
        self.assertIn("missing from the restored index: b", reasons[0])
        self.assertIn("not in the snapshot: d", reasons[1])

    def test_a_row_count_difference_is_reported(self) -> None:
        reasons = restore.compare_segment_sets(["a", "b"], ["a"])
        self.assertTrue(any("row count 1 differs from the snapshot count 2" in r for r in reasons))

    def test_identical_sets_have_no_reasons(self) -> None:
        self.assertEqual(restore.compare_segment_sets(["a", "b"], ["b", "a"]), [])


if __name__ == "__main__":
    unittest.main()
