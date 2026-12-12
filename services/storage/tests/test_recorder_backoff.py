"""Restart backoff of CameraRecorder.run() with a scripted child and a fake clock.

No FFmpeg runs here. Each scripted child advances the fake clock by its lifetime and
returns, and time.sleep records the wait the recorder chose."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from picket_storage import recorder as recorder_module  # noqa: E402
from picket_storage.recorder import CameraRecorder  # noqa: E402

INSTANCE = "3f6c0e0a-7c1e-4a55-9a43-1c2c9d8a5b10"
SOURCE = "rtsp://127.0.0.1:9/cam01_sub"


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class ScriptEnded(Exception):
    """Raised by the scripted child when the script runs out, which ends run()."""


class RestartBackoff(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "root"
        self.root.mkdir()
        self.clock = FakeClock()

    def waits_after(self, lifetimes: list[float]) -> list[float]:
        """Each entry is how long one child lives before it exits. Returns the recorded waits."""
        script = iter(lifetimes)
        waits: list[float] = []

        def child(run_id, listing, halted):
            try:
                lived = next(script)
            except StopIteration:
                raise ScriptEnded() from None
            self.clock.now += lived
            return 1, "exited"

        rec = CameraRecorder(root=self.root, camera_id="cam01", source_url=SOURCE,
                             instance_id=INSTANCE, clock=self.clock)
        with mock.patch.object(rec, "_run_child", side_effect=child), \
                mock.patch.object(recorder_module.time, "sleep", side_effect=waits.append), \
                self.assertRaises(ScriptEnded):
            rec.run(run_seconds=10**9)
        return waits

    def test_consecutive_short_children_double_the_wait_up_to_the_cap(self) -> None:
        waits = self.waits_after([0.0] * 8)
        self.assertEqual(waits, [1.0, 2.0, 4.0, 8.0, 16.0, 30.0, 30.0, 30.0])

    def test_a_child_that_ran_a_healthy_period_resets_the_wait(self) -> None:
        waits = self.waits_after([0.0, 0.0, recorder_module.SUPERVISE_RESET_S + 60.0, 0.0])
        self.assertEqual(waits, [1.0, 2.0, 1.0, 2.0])

    def test_a_child_just_below_the_healthy_period_does_not_reset(self) -> None:
        waits = self.waits_after([0.0, 0.0, recorder_module.SUPERVISE_RESET_S - 1.0, 0.0])
        self.assertEqual(waits, [1.0, 2.0, 4.0, 8.0])

    def test_the_cap_still_holds_after_a_reset(self) -> None:
        healthy = recorder_module.SUPERVISE_RESET_S + 60.0
        waits = self.waits_after([0.0] * 6 + [healthy] + [0.0] * 7)
        self.assertEqual(waits, [1.0, 2.0, 4.0, 8.0, 16.0, 30.0, 1.0, 2.0, 4.0, 8.0, 16.0, 30.0, 30.0, 30.0])

    def supervised_waits(self, lifetimes: list[float]) -> list[float]:
        """run_supervised() with runs that fail after each lifetime; a run after the script ends returns."""
        script = iter(lifetimes)
        waits: list[float] = []
        rec = CameraRecorder(root=self.root, camera_id="cam01", source_url=SOURCE,
                             instance_id=INSTANCE, clock=self.clock)

        def run(run_seconds, stop=None):
            try:
                lived = next(script)
            except StopIteration:
                return rec.stats
            self.clock.now += lived
            raise RuntimeError("publication fault")

        class Stop:
            def is_set(self) -> bool:
                return False

            def wait(self, seconds: float) -> None:
                waits.append(seconds)

        with mock.patch.object(rec, "run", side_effect=run):
            rec.run_supervised(Stop())
        return waits

    def test_a_supervised_run_that_lived_the_healthy_period_resets_the_wait(self) -> None:
        waits = self.supervised_waits([0.0, 0.0, recorder_module.SUPERVISE_RESET_S])
        self.assertEqual(waits, [1.0, 2.0, 1.0])

    def test_a_supervised_run_just_below_the_healthy_period_does_not_reset(self) -> None:
        waits = self.supervised_waits([0.0, 0.0, recorder_module.SUPERVISE_RESET_S - 1.0])
        self.assertEqual(waits, [1.0, 2.0, 4.0])


if __name__ == "__main__":
    unittest.main()
