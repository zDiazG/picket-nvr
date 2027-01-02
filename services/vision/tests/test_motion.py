"""Motion detection: synthetic pictures with a known answer, real files, and the worker beside the recorder."""

from __future__ import annotations

import contextlib
import io
import subprocess
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from harness import synthetic  # noqa: E402
from picket_vision import config, motion, service  # noqa: E402
from picket_vision.motion import BLOCKS, COLUMNS, RATE, Detector, MotionSettings  # noqa: E402
from test_service import Base, configuration, wait_for  # noqa: E402

T0 = datetime(2026, 11, 14, 10, 0, tzinfo=timezone.utc)


def pictures(seconds: float, *, block: tuple[float, float] | None = None, base=lambda second: 100, size: int = 4) -> bytes:
    """Flat pictures with a little noise; a bright square moves right while ``block`` (start, end) lasts."""
    out = bytearray()
    for number in range(round(seconds * RATE)):
        second = number / RATE
        picture = bytearray(min(255, base(second) + (i * 7 + number * 3) % 3) for i in range(BLOCKS))
        if block and block[0] <= second < block[1]:
            left = number % (COLUMNS - size)
            for row in range(8, 8 + size):
                for column in range(left, left + size):
                    picture[row * COLUMNS + column] = 200
        out += picture
    return bytes(out)


class DetectorTest(unittest.TestCase):
    def test_a_moving_square_is_one_window_at_the_right_time(self) -> None:
        found = Detector(MotionSettings()).feed(pictures(30, block=(10, 15)))
        self.assertEqual(len(found), 1, found)
        self.assertAlmostEqual(found[0].start_s, 10, delta=1)
        self.assertGreaterEqual(found[0].end_s, 14.8)
        self.assertLess(found[0].end_s, 20)            # the trail in the average fades
        self.assertGreaterEqual(found[0].score, 16 / BLOCKS)

    def test_noise_a_slow_and_a_sudden_change_of_light_are_not_motion(self) -> None:
        for name, base in (("noise", lambda s: 100), ("dusk", lambda s: 180 - int(s * 3)),
                           ("lamp", lambda s: 60 if s < 15 else 140)):
            self.assertEqual(Detector(MotionSettings()).feed(pictures(30, base=base)), [], name)

    def test_a_camera_move_is_not_motion_and_motion_after_it_is_found(self) -> None:
        def scene(shift: int, seconds: int) -> bytes:
            return bytes(40 + 30 * ((i % COLUMNS + shift) // 3 % 5) for i in range(BLOCKS)) * (seconds * RATE)
        detector = Detector(MotionSettings())
        self.assertEqual(detector.feed(scene(0, 10) + scene(4, 10)), [])
        moved = bytearray(scene(4, 5))
        for number in range(10, 20):
            for column in range(6):
                moved[number * BLOCKS + 10 * COLUMNS + (number + column) % COLUMNS] = 255
        self.assertEqual(len(detector.feed(bytes(moved))), 1)

    def test_a_mask_hides_its_part_only(self) -> None:
        top = ((0.0, 0.0), (1.0, 0.0), (1.0, 0.6), (0.0, 0.6))
        bottom = ((0.0, 0.6), (1.0, 0.6), (1.0, 1.0), (0.0, 1.0))
        film = pictures(20, block=(5, 10))             # the square is in the rows 8 to 11 of 22
        self.assertEqual(Detector(MotionSettings(masks=(top,))).feed(film), [])
        self.assertEqual(len(Detector(MotionSettings(masks=(bottom,))).feed(film)), 1)

    def test_sensitivity_and_minimum_area(self) -> None:
        faint = bytearray(pictures(20))
        for number in range(50, 75):
            for i in range(300, 312):
                faint[number * BLOCKS + i] += 9
        self.assertEqual(Detector(MotionSettings(sensitivity=30)).feed(bytes(faint)), [])
        self.assertEqual(len(Detector(MotionSettings(sensitivity=80)).feed(bytes(faint))), 1)
        self.assertEqual(Detector(MotionSettings(min_area=0.1)).feed(pictures(20, block=(5, 10))), [])

    def test_near_windows_join_and_far_ones_do_not(self) -> None:
        def two(gap: int) -> bytes:
            return pictures(8, block=(4, 6)) + pictures(gap) + pictures(8, block=(4, 6))
        self.assertEqual(len(Detector(MotionSettings()).feed(two(1))), 1)
        self.assertEqual(len(Detector(MotionSettings()).feed(two(20))), 2)

    def test_settings_come_from_the_camera_table_and_are_off_by_default(self) -> None:
        self.assertIsNone(motion.settings_of({}))
        self.assertIsNone(motion.settings_of({"sensitivity": 80}))
        data = configuration(Path("/x"))
        data["camera"][0]["motion"] = {"enabled": True, "min_area": 0.02, "masks": [[[0, 0], [1, 0], [1, 0.5]]]}
        found = motion.settings_of(config.parse(data).cameras[0].raw["motion"])
        self.assertEqual(found, MotionSettings(50, 0.02, (((0, 0), (1, 0), (1, 0.5)),)))


def film(path: Path, moving: bool) -> Path:
    """12 s of a gray picture; a white box crosses it from second 5 to 8."""
    draw = "color=gray:size=320x180:rate=10"
    graph = f"{draw}[a];color=white:size=40x40:rate=10[b];[a][b]overlay=x='(t-5)*80':y=70:enable='between(t,5,8)'" if moving else draw
    subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-y", "-f", "lavfi", "-i", graph, "-t", "12", "-c:v", "libx264",
                    "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(path)], check=True, timeout=60)
    return path


class WorkerTest(unittest.TestCase):
    def setUp(self) -> None:
        synthetic.require_ffmpeg(self)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.found: list[tuple] = []

    def worker(self, **options) -> motion.MotionWorker:
        worker = motion.MotionWorker({"cam01": MotionSettings()}, lambda *window: self.found.append(window), **options)
        self.addCleanup(worker.stop)
        return worker

    def test_a_file_removed_after_its_upload_is_still_analysed(self) -> None:
        path = film(self.base / "a.mp4", True)
        media = path.open("rb")
        path.unlink()
        worker = self.worker()
        worker.start()
        worker.submit("cam01", media, T0, T0 + timedelta(seconds=12))
        self.assertTrue(wait_for(lambda: worker.state("cam01")["analysed"] == 1))
        self.assertTrue(media.closed)
        (camera, start, end, score), = self.found
        self.assertEqual(camera, "cam01")
        self.assertAlmostEqual((start - T0).total_seconds(), 5, delta=1)
        self.assertTrue(8 - 1 <= (end - T0).total_seconds() <= 12)
        self.assertTrue(0 < score <= 1)

    def test_motion_across_two_segments_touches(self) -> None:
        worker = self.worker()
        first, second = pictures(10, block=(6, 10)), pictures(10, block=(0, 4))
        with mock.patch.object(motion, "pictures_of", side_effect=[first, second]):
            worker.start()
            for number in range(2):
                start = T0 + timedelta(seconds=10 * number)
                worker.submit("cam01", film(self.base / f"{number}.mp4", False).open("rb"), start, start + timedelta(seconds=10))
            self.assertTrue(wait_for(lambda: worker.state("cam01")["analysed"] == 2))
        self.assertEqual(len(self.found), 2)
        self.assertEqual(self.found[1][1], self.found[0][2], "the second window starts where the first ended")

    def test_a_broken_file_is_counted_and_the_next_one_is_analysed(self) -> None:
        worker = self.worker()
        worker.start()
        broken = self.base / "broken.mp4"
        broken.write_bytes(b"not a film")
        with self.assertLogs("picket_vision.motion", "WARNING"):
            worker.submit("cam01", broken.open("rb"), T0, T0 + timedelta(seconds=1))
            self.assertTrue(wait_for(lambda: worker.state("cam01")["failed"] == 1))
        worker.submit("cam01", film(self.base / "a.mp4", True).open("rb"), T0, T0 + timedelta(seconds=12))
        self.assertTrue(wait_for(lambda: worker.state("cam01")["analysed"] == 1))
        self.assertEqual(len(self.found), 1)

    def test_a_full_queue_skips_without_waiting_and_closes_every_file(self) -> None:
        release, files = threading.Event(), []
        worker = self.worker()

        def slow(*_args) -> bytes:
            release.wait(10)
            return pictures(3)
        with mock.patch.object(motion, "pictures_of", side_effect=slow):
            worker.start()
            for _ in range(motion.QUEUE_SEGMENTS + 5):
                files.append(open(__file__, "rb"))
                worker.submit("cam01", files[-1], T0, T0 + timedelta(seconds=3))
            self.assertGreaterEqual(worker.state("cam01")["skipped"], 4)
            stopping = threading.Thread(target=worker.stop)
            stopping.start()
            release.set()
            stopping.join(15)
        self.assertFalse(worker.thread.is_alive())
        self.assertTrue(all(media.closed for media in files))

    def test_the_command_prints_windows_and_fails_for_an_unreadable_file(self) -> None:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(motion.main([str(film(self.base / "a.mp4", True)), str(film(self.base / "b.mp4", False))]), 0)
            self.assertEqual(motion.main([str(self.base / "none.mp4")]), 1)
        lines = out.getvalue().splitlines()
        self.assertRegex(lines[0], r"a\.mp4: [45]\.\d-")
        self.assertTrue(lines[1].endswith("no motion"))
        self.assertIn("cannot be read", lines[2])


class InTheService(Base):
    def running(self, **answer) -> service.Service:
        """A service with motion on, whose analysis gives ``answer``, after it uploaded two segments."""
        data = configuration(self.base)
        data["camera"][0]["motion"] = {"enabled": True}
        patcher = mock.patch.object(motion, "pictures_of", **answer)
        patcher.start()
        self.addCleanup(patcher.stop)
        svc = service.Service(config.parse(data), self.base / "state", credentials_dir=self.creds, uploader=self.fake,
                              segment_seconds=2, source_for=lambda _camera: f"file:{self.source}")
        thread = self.run_in_thread(svc)
        self.addCleanup(self.finish, svc, thread)
        self.assertTrue(wait_for(lambda: len(self.fake.store) >= 2))
        return svc

    def count(self, svc: service.Service, name: str) -> int:
        return svc.last_tick.get("cameras", {}).get("cam01", {}).get("motion", {}).get(name, 0)

    def test_windows_reach_storage(self) -> None:
        svc = self.running(return_value=pictures(6, block=(3, 5)))
        self.assertTrue(wait_for(lambda: self.fake.activity and self.count(svc, "analysed") >= 2))
        for window in self.fake.activity.values():
            self.assertEqual((window["kind"], window["camera_id"]), ("motion", "cam01"))

    def test_a_failing_detector_does_not_stop_recording(self) -> None:
        svc = self.running(side_effect=RuntimeError("fault"))
        self.assertTrue(wait_for(lambda: self.count(svc, "failed") >= 2))
        uploaded = len(self.fake.store)
        self.assertTrue(wait_for(lambda: len(self.fake.store) > uploaded))
        self.assertEqual(self.fake.activity, {})


if __name__ == "__main__":
    unittest.main()
