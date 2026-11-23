"""Start-up does not hash the stored files: recorders start first and a rate-limited
background scrub marks integrity in the index."""

from __future__ import annotations

import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from harness import synthetic  # noqa: E402
from watchpost_storage import config, media, recovery  # noqa: E402
from watchpost_storage.index import Index  # noqa: E402
from watchpost_storage.publish import publish_segment  # noqa: E402
from watchpost_storage.service import Service  # noqa: E402

INSTANCE = "3f6c0e0a-7c1e-4a55-9a43-1c2c9d8a5b10"
FS_UUID = "0a1b2c3d-0000-4000-8000-000000000001"
START = datetime(2026, 11, 13, 12, 0, 0, tzinfo=timezone.utc)


class Fixture(unittest.TestCase):
    def setUp(self) -> None:
        synthetic.require_ffmpeg(self)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.root = self.base / "media"
        self.root.mkdir()
        (self.root / ".watchpost-media.toml").write_text(
            f'version = 1\ncomponent = "storage"\ninstance_id = "{INSTANCE}"\ncreation_release = "0.1.0"\n')

    def publish(self, number: int) -> Path:
        staging = self.root / ".staging" / "cam01"
        staged = synthetic.make_fragmented_mp4(staging / f"s{number}.mp4", seconds=2.0)
        begin = START + timedelta(minutes=number)
        sidecar = publish_segment(root=self.root, staged=staged, camera_id="cam01", instance_id=INSTANCE,
                                  node_id="storage-node", start_utc=begin, end_utc=begin + timedelta(seconds=2))
        return self.root / sidecar["relative_path"]


class Reconcile(Fixture):
    def test_a_shallow_rebuild_reads_no_media_bytes(self) -> None:
        for number in range(3):
            self.publish(number)
        index = Index(self.base / "index.sqlite3")
        self.addCleanup(index.close)
        with mock.patch.object(media, "sha256_and_size", side_effect=AssertionError("hashed at start")):
            self.assertEqual(index.rebuild(self.root, INSTANCE, deep=False), 3)

    def test_a_shallow_rebuild_still_refuses_a_file_of_the_wrong_size(self) -> None:
        target = self.publish(0)
        with target.open("ab") as stream:
            stream.write(b"x")
        report = recovery.reconcile(self.root, INSTANCE, deep=False)
        self.assertEqual(report.valid, [])
        self.assertIn("size", report.quarantined[0][1])

    def test_scrub_marks_a_same_size_corruption_and_a_missing_file(self) -> None:
        good, flipped, gone = self.publish(0), self.publish(1), self.publish(2)
        data = bytearray(flipped.read_bytes())
        data[-5] ^= 0xFF
        flipped.write_bytes(bytes(data))
        index = Index(self.base / "index.sqlite3")
        self.addCleanup(index.close)
        self.assertEqual(index.rebuild(self.root, INSTANCE, deep=False), 3)
        gone.unlink()
        progress: dict = {}
        counts = index.scrub(self.root, threading.Event(), progress=progress)
        self.assertEqual((counts["corrupt"], counts["missing"], counts["done"]), (1, 1, 1))
        states = dict(index.db.execute("SELECT relative_path, integrity FROM segments"))
        rel = lambda path: str(path.relative_to(self.root))  # noqa: E731
        self.assertEqual(states[rel(good)], "verified")
        self.assertEqual(states[rel(flipped)], "corrupt")
        self.assertEqual(states[rel(gone)], "missing")
        self.assertEqual(progress["checked"], 3)
        covered, _gaps = index.coverage("cam01")
        self.assertEqual(len(covered), 1, "only the verified segment counts as playable")

    def test_scrub_is_rate_limited_and_stops_on_request(self) -> None:
        self.publish(0)
        index = Index(self.base / "index.sqlite3")
        self.addCleanup(index.close)
        index.rebuild(self.root, INSTANCE, deep=False)
        stop = threading.Event()
        progress: dict = {}
        worker = threading.Thread(target=index.scrub, args=(self.root, stop, 1000, progress))
        began = time.monotonic()
        worker.start()
        time.sleep(0.5)
        self.assertTrue(worker.is_alive(), "a 1 kB/s scrub of a larger file is still running")
        stop.set()
        worker.join(5)
        self.assertFalse(worker.is_alive())
        self.assertLess(time.monotonic() - began, 5)
        self.assertNotEqual(progress.get("done"), 1)


class Ordering(Fixture):
    def test_recorders_run_while_the_scrub_is_still_going(self) -> None:
        for number in range(2):
            self.publish(number)
        source = synthetic.make_camera_like_source(self.base / "src.mkv", seconds=12.0)
        text = (ROOT / "tests/fixtures/contracts/full-example.toml").read_text()
        text = text.replace('root = "/srv/watchpost/media"', f'root = "{self.root}"')
        text = text.replace("segment_seconds = 300", "segment_seconds = 10")
        text = text.replace("reserve_bytes = 21474836480", "reserve_bytes = 0")
        (self.base / "storage.toml").write_text(text)
        service = Service(config.load(self.base / "storage.toml"), self.base / "state", segment_seconds=3,
                          source_for=lambda camera: f"file:{source}", uuid_of=lambda _path: FS_UUID,
                          scrub_bytes_per_second=2000, restream_port=1, api_port=0)
        order: list[str] = []
        real_scrub = Index.scrub

        def tracking_scrub(self_index, *args, **kwargs):
            order.append("scrub")
            return real_scrub(self_index, *args, **kwargs)

        real_start = Service.start_recorders

        def tracking_start(self_service):
            order.append("recorders")
            return real_start(self_service)

        with mock.patch.object(Index, "scrub", tracking_scrub), \
                mock.patch.object(Service, "start_recorders", tracking_start):
            runner = threading.Thread(target=service.run, args=(0.5,), daemon=True)
            runner.start()
            try:
                deadline = time.monotonic() + 30
                while time.monotonic() < deadline and not (service.recorders and service.scrub_progress):
                    time.sleep(0.1)
                self.assertEqual(order, ["recorders", "scrub"])
                deadline = time.monotonic() + 20
                while time.monotonic() < deadline and not any(r.stats.published for r in service.recorders.values()):
                    time.sleep(0.2)
                published = sum(r.stats.published for r in service.recorders.values())
                self.assertGreaterEqual(published, 1, "recording began before the scrub finished")
                self.assertNotEqual(service.scrub_progress.get("done"), 1, "the scrub was still running")
            finally:
                service.stop.set()
                runner.join(90)
        self.assertFalse(runner.is_alive())


if __name__ == "__main__":
    unittest.main()
