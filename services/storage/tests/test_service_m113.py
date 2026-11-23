"""M1.13: the node service ties the configuration, recorders, index, retention, the
quarantine bound and alerts into one lifecycle."""

from __future__ import annotations

import json
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from harness import synthetic  # noqa: E402
from watchpost_storage import alerts, config, quarantined, retention  # noqa: E402
from watchpost_storage.root import RootRefused  # noqa: E402
from watchpost_storage.service import Service, restream_url  # noqa: E402

INSTANCE = "3f6c0e0a-7c1e-4a55-9a43-1c2c9d8a5b10"
FS_UUID = "0a1b2c3d-0000-4000-8000-000000000001"


class Recording:
    name = "test"

    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []

    def send(self, title: str, message: str) -> None:
        self.sent.append((title, message))


class Lifecycle(unittest.TestCase):
    def setUp(self) -> None:
        synthetic.require_ffmpeg(self)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.media = self.base / "media"
        self.media.mkdir()
        (self.media / ".watchpost-media.toml").write_text(
            f'version = 1\ncomponent = "storage"\ninstance_id = "{INSTANCE}"\ncreation_release = "0.1.0"\n')
        self.state = self.base / "state"
        self.source = synthetic.make_camera_like_source(self.base / "src.mkv", seconds=12.0)
        self.sent = Recording()

    def configuration(self, cameras: str = "cam01") -> config.Config:
        text = (ROOT / "tests/fixtures/contracts/full-example.toml").read_text()
        text = text.replace('root = "/srv/watchpost/media"', f'root = "{self.media}"')
        text = text.replace("segment_seconds = 300", "segment_seconds = 10")
        text = text.replace("reserve_bytes = 21474836480", "reserve_bytes = 0")   # the test disk is small
        if cameras != "cam01":
            text = text.replace('id = "cam01"', f'id = "{cameras}"')
        path = self.base / "storage.toml"
        path.write_text(text)
        return config.load(path)

    def service(self, loaded: config.Config | None = None, **extra) -> Service:
        loaded = loaded or self.configuration()
        extra.setdefault("source_for", lambda camera: f"file:{self.source}")
        extra.setdefault("uuid_of", lambda _path: FS_UUID)
        service = Service(loaded, self.state, channels=[self.sent], segment_seconds=3, **extra)
        self.addCleanup(lambda: service.index and service.shutdown())
        return service

    def test_restream_urls_are_loopback_and_follow_the_profile(self) -> None:
        loaded = self.configuration()
        self.assertEqual(restream_url(8554, loaded.cameras[0]), "rtsp://127.0.0.1:8554/cam01_sub")

    def test_a_wrong_filesystem_stops_the_start_before_anything_is_written(self) -> None:
        service = self.service(uuid_of=lambda _path: "11111111-1111-4111-8111-111111111111")
        with self.assertRaises(RootRefused):
            service.prepare()
        self.assertFalse((self.state / "index.sqlite3").exists())
        self.assertEqual(sorted(p.name for p in self.media.iterdir()), [".watchpost-media.toml"])

    def test_another_instances_root_stops_the_start(self) -> None:
        (self.media / ".watchpost-media.toml").write_text(
            'version = 1\ncomponent = "storage"\ninstance_id = "99999999-9999-4999-8999-999999999999"\n'
            'creation_release = "0.1.0"\n')
        with self.assertRaises(RootRefused):
            self.service().prepare()

    def test_records_indexes_reports_and_stops_cleanly(self) -> None:
        service = self.service()
        self.assertEqual(service.prepare(), {"tombstones_replayed": 0, "indexed": 0})
        service.start_recorders()
        time.sleep(11)
        status = service.maintenance()
        service.shutdown()
        cam = status["cameras"]["cam01"]
        self.assertGreaterEqual(cam["published"], 2)
        self.assertEqual(cam["quarantined"], 0, cam["last_error"])
        self.assertEqual(status["open_alerts"], [])
        written = json.loads((self.state / "status.json").read_text())
        self.assertEqual(written["instance_id"], INSTANCE)
        # The index is closed after shutdown; a fresh one agrees with the sidecars on disk.
        from watchpost_storage.index import Index
        check = Index(self.state / "index.sqlite3")
        try:
            rows = check.db.execute("SELECT COUNT(*) FROM segments").fetchone()[0]
        finally:
            check.close()
        self.assertEqual(rows, len(list((self.media / "continuous").rglob("*.json"))))
        self.assertGreaterEqual(rows, cam["published"])

    def test_a_recorded_removal_is_finished_at_start(self) -> None:
        first = self.service()
        first.prepare()
        first.start_recorders()
        time.sleep(7)
        first.shutdown()
        victim = sorted((self.media / "continuous").rglob("*.json"))[0]
        data = json.loads(victim.read_text())
        retention.tombstone(self.media, data["segment_id"], data["relative_path"], "age")
        second = self.service()
        report = second.prepare()
        self.assertEqual(report["tombstones_replayed"], 1)
        self.assertFalse(victim.exists())
        self.assertFalse(victim.with_suffix(".mp4").exists())
        second.shutdown()

    def test_a_camera_that_never_connects_alerts_once_and_the_other_keeps_recording(self) -> None:
        loaded = self.configuration()
        extra = config.parse({**loaded.raw, "camera": [
            *loaded.raw["camera"],
            {**loaded.raw["camera"][0], "id": "cam02", "name": "Offline", "credential": "camera-cam02"}]})
        urls = {"cam01": f"file:{self.source}", "cam02": "rtsp://127.0.0.1:9/offline"}
        service = self.service(extra, source_for=lambda camera: urls[camera.id])
        service.prepare()
        service.start_recorders()
        time.sleep(8)
        service.started_at = datetime.now(timezone.utc) - timedelta(seconds=600)
        status = service.maintenance()
        service.shutdown()
        self.assertEqual(status["open_alerts"], ["recorder-stopped:cam02"])
        self.assertGreaterEqual(status["cameras"]["cam01"]["published"], 1)
        self.assertEqual(status["cameras"]["cam02"]["published"], 0)
        self.assertEqual(len(self.sent.sent), 1)
        self.assertIn("cam02", self.sent.sent[0][1])

    def test_the_tick_bounds_the_quarantine(self) -> None:
        service = self.service(quarantine_max_bytes=1000)
        service.prepare()
        folder = self.media / ".quarantine"
        folder.mkdir()
        for n in range(4):
            (folder / f"{n}.mp4").write_bytes(b"e" * 600)
        status = service.maintenance()
        service.shutdown()
        self.assertLessEqual(quarantined.total_bytes(self.media), 1000)
        self.assertGreaterEqual(status["quarantine_pruned"], 2)


if __name__ == "__main__":
    unittest.main()
