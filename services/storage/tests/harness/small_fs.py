"""A size-limited filesystem for tests, without root.

On Linux a tmpfs with a size option refuses writes past its limit with ENOSPC,
which is the failure the retention and reserve logic must handle. An unprivileged
user namespace can mount one. The mount exists only inside the namespace, so the
work runs in a child process: run_in_small_filesystem() starts that child, passes
it the mount point, and returns what it reported.

Tests that need it skip when the namespace cannot mount, unless
WATCHPOST_REQUIRE_FS=1 is set (CI sets it), in which case that is a failure.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

CHILD = r"""
import json, os, sys
mount = sys.argv[1]
report = {}
try:
    st = os.statvfs(mount)
    report["total_bytes"] = st.f_blocks * st.f_frsize
except OSError as exc:
    report["error"] = f"statvfs: {exc}"
exec(open(sys.argv[2], encoding="utf-8").read(), {"mount": mount, "report": report})
print(json.dumps(report))
"""


def unshare_available() -> bool:
    if shutil.which("unshare") is None:
        return False
    with tempfile.TemporaryDirectory() as probe:
        result = subprocess.run(
            ["unshare", "-rm", "sh", "-c", f"mount -t tmpfs -o size=1m tmpfs {probe} && true"],
            capture_output=True, text=True, timeout=30,
        )
    return result.returncode == 0


def require_small_filesystem(test: unittest.TestCase) -> None:
    if unshare_available():
        return
    if os.environ.get("WATCHPOST_REQUIRE_FS") == "1":
        test.fail("a user namespace that mounts tmpfs is required here (WATCHPOST_REQUIRE_FS=1)")
    test.skipTest("cannot mount a size-limited tmpfs in a user namespace")


def run_in_small_filesystem(size_mb: int, script: str) -> dict:
    """Mount a tmpfs of size_mb, run `script` with `mount` and `report` in scope,
    and return the report dictionary the script filled in."""
    with tempfile.TemporaryDirectory() as tmp:
        script_path = Path(tmp) / "script.py"
        script_path.write_text(script, encoding="utf-8")
        mount_point = Path(tmp) / "mnt"
        mount_point.mkdir()
        child_path = Path(tmp) / "child.py"
        child_path.write_text(CHILD, encoding="utf-8")
        command = (
            f"mount -t tmpfs -o size={size_mb}m tmpfs {mount_point} && "
            f"exec {sys.executable} {child_path} {mount_point} {script_path}"
        )
        result = subprocess.run(
            ["unshare", "-rm", "sh", "-c", command],
            capture_output=True, text=True, timeout=120,
        )
        if result.returncode != 0:
            raise RuntimeError(f"child failed: {result.stderr.strip()[-400:]}")
        return json.loads(result.stdout.strip().splitlines()[-1])
