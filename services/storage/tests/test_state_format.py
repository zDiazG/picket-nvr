"""The state FORMAT file, the shipped LAYOUT file and the migrate command."""

from __future__ import annotations

import io
import stat
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from harness.node import FS_UUID, INSTANCE, NodeFixture  # noqa: E402
from watchpost_storage import formats, migrate  # noqa: E402
from watchpost_storage.service import Service  # noqa: E402

OTHER = "00000000-0000-4000-8000-000000000000"


class StateFormat(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = Path(self.tmp.name) / "state"

    def test_layout_ships_with_the_code_as_version_1(self) -> None:
        self.assertEqual((ROOT / "src/watchpost_storage/LAYOUT").read_text(), "1\n")
        self.assertEqual(formats.layout_version(), 1)

    def test_first_start_writes_format_once_and_keeps_it(self) -> None:
        node = NodeFixture(self)
        text = (node.state_dir / "FORMAT").read_text()
        self.assertIn("version = 1", text)
        self.assertIn(f'instance_id = "{INSTANCE}"', text)
        self.assertEqual(stat.S_IMODE((node.state_dir / "FORMAT").stat().st_mode), 0o640)
        self.assertEqual([p.name for p in node.state_dir.glob("FORMAT*")], ["FORMAT"])
        again = Service(node.config, node.state_dir, uuid_of=lambda _p: FS_UUID)
        again.prepare()
        self.addCleanup(lambda: (again.index.close(), again.state.close()))
        self.assertEqual((node.state_dir / "FORMAT").read_text(), text)

    def test_the_service_refuses_a_future_or_foreign_format(self) -> None:
        node = NodeFixture(self)
        for content, message in (('version = 2\ncomponent = "storage"\ninstance_id = "%s"\n' % INSTANCE, "newer"),
                                 ('version = 1\ncomponent = "storage"\ninstance_id = "%s"\n' % OTHER, "another instance"),
                                 ("version = [", "unreadable")):
            with self.subTest(message):
                (node.state_dir / "FORMAT").write_text(content)
                refused = Service(node.config, node.state_dir, uuid_of=lambda _p: FS_UUID)
                with self.assertRaisesRegex(formats.FormatRefused, message):
                    refused.prepare()
                self.assertIsNone(refused.index, "nothing was opened")

    def run_migrate(self) -> tuple[int, str]:
        config = Path(self.tmp.name) / "storage.toml"
        text = (ROOT / "tests/fixtures/contracts/full-example.toml").read_text()
        config.write_text(text)
        out = io.StringIO()
        code = migrate.main(["--config", str(config), "--state-dir", str(self.state)], out)
        return code, out.getvalue()

    def test_migrate_is_a_no_op_for_format_1_and_for_a_fresh_directory(self) -> None:
        code, out = self.run_migrate()   # state directory does not exist yet
        self.assertEqual(code, 0, out)
        self.assertFalse(self.state.exists(), "migrate must not create the state directory")
        text = (ROOT / "tests/fixtures/contracts/full-example.toml").read_text()
        instance = [line for line in text.splitlines() if line.startswith("instance_id")][0].split('"')[1]
        formats.ensure_format(self.state, instance)
        before = (self.state / "FORMAT").read_text()
        code, out = self.run_migrate()
        self.assertEqual(code, 0)
        self.assertIn("nothing to do", out)
        self.assertEqual((self.state / "FORMAT").read_text(), before)

    def test_migrate_refuses_a_future_format_without_touching_it(self) -> None:
        self.state.mkdir()
        future = 'version = 2\ncomponent = "storage"\ninstance_id = "%s"\ncreation_release = "9.0.0"\n' % INSTANCE
        (self.state / "FORMAT").write_text(future)
        code, _ = self.run_migrate()
        self.assertEqual(code, 2)
        self.assertEqual((self.state / "FORMAT").read_text(), future)

    def test_migrate_refuses_a_bad_configuration(self) -> None:
        bad = Path(self.tmp.name) / "bad.toml"
        bad.write_text("schema = 9\n")
        self.assertEqual(migrate.main(["--config", str(bad), "--state-dir", str(self.state)], io.StringIO()), 78)


if __name__ == "__main__":
    unittest.main()
