"""M1.13: the quarantine folder has a size bound and an operator command."""

from __future__ import annotations

import io
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from watchpost_storage import quarantined  # noqa: E402


class Quarantine(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / ".quarantine").mkdir()

    def put(self, name: str, size: int, age_days: float = 0, reason: str = "test reason") -> Path:
        path = self.root / ".quarantine" / name
        path.write_bytes(b"e" * size)
        path.with_name(name + ".reason.txt").write_text(reason + "\n")
        moment = path.stat().st_mtime - age_days * 86400
        os.utime(path, (moment, moment))
        return path

    def test_the_bound_removes_the_oldest_first_and_keeps_the_newest(self) -> None:
        old = self.put("a.mp4", 600, age_days=3)
        mid = self.put("b.mp4", 600, age_days=2)
        new = self.put("c.mp4", 600, age_days=1)
        removed = quarantined.enforce_bound(self.root, max_bytes=1500)
        self.assertEqual(removed, [old])
        self.assertTrue(mid.exists() and new.exists())
        self.assertFalse(old.with_name("a.mp4.reason.txt").exists(), "the reason goes with its item")

    def test_under_the_bound_nothing_is_removed(self) -> None:
        self.put("a.mp4", 100)
        self.assertEqual(quarantined.enforce_bound(self.root, max_bytes=10_000), [])

    def test_purge_by_age(self) -> None:
        old = self.put("a.mp4", 10, age_days=10)
        new = self.put("b.mp4", 10, age_days=1)
        quarantined.purge(self.root, older_than_days=7)
        self.assertFalse(old.exists())
        self.assertTrue(new.exists())

    def test_cli_lists_and_refuses_to_purge_without_yes(self) -> None:
        self.put("a.mp4", 10, reason="media without a sidecar")
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(quarantined.main(["--root", str(self.root), "list"]), 0)
        self.assertIn("media without a sidecar", out.getvalue())
        self.assertIn("total=", out.getvalue())
        self.assertEqual(quarantined.main(["--root", str(self.root), "purge"]), 2)
        self.assertTrue((self.root / ".quarantine" / "a.mp4").exists())
        self.assertEqual(quarantined.main(["--root", str(self.root), "purge", "--yes"]), 0)
        self.assertEqual(quarantined.items(self.root), [])

    def test_no_folder_is_not_an_error(self) -> None:
        other = self.root / "elsewhere"
        other.mkdir()
        self.assertEqual(quarantined.items(other), [])
        self.assertEqual(quarantined.enforce_bound(other), [])


if __name__ == "__main__":
    unittest.main()
