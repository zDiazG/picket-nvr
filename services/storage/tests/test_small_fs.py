"""Tests for the size-limited test filesystem. Later retention and reserve tests
depend on the limit being real: a write past it must fail with ENOSPC."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from harness import small_fs  # noqa: E402

MIB = 1024 * 1024


class SmallFilesystem(unittest.TestCase):
    def setUp(self) -> None:
        small_fs.require_small_filesystem(self)

    def test_total_size_matches_the_mount_option(self) -> None:
        report = small_fs.run_in_small_filesystem(4, "")
        self.assertAlmostEqual(report["total_bytes"], 4 * MIB, delta=MIB // 2)

    def test_write_past_the_limit_fails_with_no_space(self) -> None:
        script = r"""
import errno, os
path = os.path.join(mount, "fill.bin")
chunk = b"x" * (1024 * 1024)
written = 0
refused = None
with open(path, "wb") as f:
    for _ in range(8):
        try:
            f.write(chunk); f.flush(); os.fsync(f.fileno())
            written += 1
        except OSError as exc:
            refused = exc.errno
            break
report["written_mib"] = written
report["refused_errno"] = refused
report["enospc"] = errno.ENOSPC
"""
        report = small_fs.run_in_small_filesystem(4, script)
        self.assertEqual(report["refused_errno"], report["enospc"])
        self.assertLessEqual(report["written_mib"], 4)
        self.assertGreaterEqual(report["written_mib"], 2)

    def test_space_returns_after_a_file_is_removed(self) -> None:
        script = r"""
import os
first = os.path.join(mount, "first.bin")
second = os.path.join(mount, "second.bin")
with open(first, "wb") as f:
    f.write(b"x" * (3 * 1024 * 1024)); f.flush(); os.fsync(f.fileno())
try:
    with open(second, "wb") as f:
        f.write(b"x" * (3 * 1024 * 1024)); f.flush(); os.fsync(f.fileno())
    report["second_before_delete"] = "ok"
except OSError:
    report["second_before_delete"] = "refused"
os.remove(first)
with open(second, "wb") as f:
    f.write(b"x" * (3 * 1024 * 1024)); f.flush(); os.fsync(f.fileno())
report["second_after_delete"] = "ok"
"""
        report = small_fs.run_in_small_filesystem(4, script)
        self.assertEqual(report["second_before_delete"], "refused")
        self.assertEqual(report["second_after_delete"], "ok")


if __name__ == "__main__":
    unittest.main()
