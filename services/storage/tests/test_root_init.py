"""Creating and showing the media marker."""

from __future__ import annotations

import io
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from watchpost_storage import root as media_root  # noqa: E402

INSTANCE = "3f6c0e0a-7c1e-4a55-9a43-1c2c9d8a5b10"


class RootInit(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "media"
        self.root.mkdir()

    def test_init_writes_a_verifiable_marker_with_mode_0640(self) -> None:
        old = os.umask(0o077)   # the mode must not depend on the umask
        try:
            marker = media_root.init(self.root, INSTANCE, "0.2.0-beta.1")
        finally:
            os.umask(old)
        self.assertEqual((marker.instance_id, marker.creation_release), (INSTANCE, "0.2.0-beta.1"))
        self.assertEqual(stat.S_IMODE(os.stat(self.root / media_root.MARKER).st_mode), 0o640)
        self.assertEqual(media_root.verify(self.root, INSTANCE).instance_id, INSTANCE)
        self.assertEqual([p.name for p in self.root.iterdir()], [media_root.MARKER], "no temporary file left")

    def test_refuses_a_non_empty_directory_and_leaves_it_alone(self) -> None:
        (self.root / "camera-a").mkdir()
        with self.assertRaisesRegex(media_root.RootRefused, "not empty"):
            media_root.init(self.root, INSTANCE)
        self.assertEqual([p.name for p in self.root.iterdir()], ["camera-a"])

    def test_refuses_to_overwrite_an_existing_marker(self) -> None:
        media_root.init(self.root, INSTANCE)
        before = (self.root / media_root.MARKER).read_text()
        with self.assertRaisesRegex(media_root.RootRefused, "already exists"):
            media_root.init(self.root, "00000000-0000-4000-8000-000000000000")
        self.assertEqual((self.root / media_root.MARKER).read_text(), before)

    def test_refuses_bad_inputs(self) -> None:
        with self.assertRaises(media_root.RootRefused):
            media_root.init(self.root, "NOT-A-UUID")
        with self.assertRaises(media_root.RootRefused):
            media_root.init(self.root, INSTANCE, "latest")
        with self.assertRaises(media_root.RootRefused):
            media_root.init(self.root / "missing", INSTANCE)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_command_line_init_then_show(self) -> None:
        out = io.StringIO()
        self.assertEqual(media_root.main(["init", "--root", str(self.root), "--instance-id", INSTANCE], out), 0)
        shown = io.StringIO()
        self.assertEqual(media_root.main(["show", "--root", str(self.root)], shown), 0)
        self.assertIn(f"instance_id={INSTANCE}", shown.getvalue())
        self.assertEqual(media_root.main(["init", "--root", str(self.root), "--instance-id", INSTANCE], out), 2)

    def test_show_refuses_without_a_marker(self) -> None:
        self.assertEqual(media_root.main(["show", "--root", str(self.root)], io.StringIO()), 2)


if __name__ == "__main__":
    unittest.main()
