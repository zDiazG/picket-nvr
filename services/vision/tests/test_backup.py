"""Vision backup archive: small state and configuration only; spool and cache stay out."""

import io
import json
import sys
import tarfile
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from picket_vision import backup  # noqa: E402


class VisionBackupTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.config = root / "etc" / "vision.toml"
        self.config.parent.mkdir()
        self.config.write_text('node_id = "vision-1"\n', encoding="utf-8")
        self.state = root / "state"
        (self.state / "cache").mkdir(parents=True)
        (self.state / "cache" / "clip.mp4").write_bytes(b"\x00" * 64)
        (self.state / "alerts.json").write_text('{"open": []}', encoding="utf-8")
        (self.state / "FORMAT").write_text("1\n", encoding="utf-8")
        (self.state / "status.json").write_text("{}", encoding="utf-8")
        (self.state / "restreamer.yaml").write_text("paths: {}\n", encoding="utf-8")
        self.root = root

    def test_round_trip_keeps_alerts_and_layout_and_leaves_the_rest_out(self) -> None:
        archive = self.root / "vision.tar"
        manifest = backup.create(config_path=self.config, state_dir=self.state, output=archive)
        self.assertEqual({f["path"] for f in manifest["files"]},
                         {"state/alerts.json", "state/FORMAT", "config/vision.toml"})
        self.assertEqual(manifest["component"], "vision")
        restored = self.root / "restored"
        report = backup.restore(archive, state_dir=restored, config_dir=self.root / "etc2")
        self.assertEqual(report["warnings"], [])
        self.assertEqual((restored / "alerts.json").read_text(), '{"open": []}')
        self.assertFalse((restored / "cache").exists())

    def test_a_hub_archive_is_refused(self) -> None:
        archive = self.root / "vision.tar"
        backup.create(config_path=self.config, state_dir=self.state, output=archive)
        with tarfile.open(archive) as tar:
            members = {m.name: tar.extractfile(m).read() for m in tar.getmembers()}
        manifest = json.loads(members["manifest.json"])
        manifest["component"] = "hub"
        members["manifest.json"] = json.dumps(manifest).encode()
        forged = self.root / "forged.tar"
        with tarfile.open(forged, "w:") as tar:
            for name, body in members.items():
                info = tarfile.TarInfo(name)
                info.size = len(body)
                tar.addfile(info, io.BytesIO(body))
        with self.assertRaisesRegex(backup.BackupError, "not a vision backup"):
            backup.verify(forged)

    def test_existing_state_needs_replace(self) -> None:
        archive = self.root / "vision.tar"
        backup.create(config_path=self.config, state_dir=self.state, output=archive)
        with self.assertRaisesRegex(backup.BackupError, "not empty"):
            backup.restore(archive, state_dir=self.state, config_dir=self.config.parent)
        self.assertEqual(backup.main(["restore", str(archive), "--state-dir", str(self.state), "--config-dir",
                                      str(self.config.parent), "--replace"]), backup.EXIT_OK)


if __name__ == "__main__":
    unittest.main()
