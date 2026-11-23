"""The service creates nothing that other users can read."""

from __future__ import annotations

import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from harness.node import FS_UUID, INSTANCE  # noqa: E402
from watchpost_storage import service as service_module  # noqa: E402


class ServiceUmask(unittest.TestCase):
    def test_main_sets_umask_027_and_state_files_are_not_world_readable(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            media = base / "media"
            media.mkdir()
            (media / ".watchpost-media.toml").write_text(
                f'version = 1\ncomponent = "storage"\ninstance_id = "{INSTANCE}"\ncreation_release = "0.1.0"\n')
            text = (ROOT / "tests/fixtures/contracts/full-example.toml").read_text()
            text = text.replace('root = "/srv/watchpost/media"', f'root = "{media}"')
            text = text.replace("reserve_bytes = 21474836480", "reserve_bytes = 0")
            (base / "storage.toml").write_text(text)
            state = base / "state" / "nested"

            def one_tick(self_, _tick=None) -> int:   # prepare and one maintenance tick, as run() would, without waiting
                self_.uuid_of = lambda _path: FS_UUID
                self_.prepare()
                self_.maintenance()
                self_.index.close()
                self_.state.close()
                return 0

            previous = os.umask(0)   # start from a permissive umask: the service must tighten it
            try:
                with mock.patch.object(service_module.Service, "run", one_tick):
                    code = service_module.main(["--config", str(base / "storage.toml"), "--state-dir", str(state),
                                                "--restreamer-binary", "none"])
                self.assertEqual(os.umask(previous), 0o027)
            finally:
                os.umask(previous)
            self.assertEqual(code, 0)
            made = [state, *state.iterdir()]
            self.assertGreaterEqual(len(made), 3, "databases and a status file exist")
            for path in made:
                self.assertEqual(stat.S_IMODE(path.stat().st_mode) & 0o007, 0, f"{path.name} is world accessible")
            self.assertEqual(stat.S_IMODE((state / "status.json").stat().st_mode), 0o640)


if __name__ == "__main__":
    unittest.main()
