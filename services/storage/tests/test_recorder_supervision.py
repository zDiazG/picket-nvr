"""Recorder supervision with a fake FFmpeg: a flooded stderr pipe, a silent child and a
failing publication each end with a restarted recorder and no orphan or zombie process."""

from __future__ import annotations

import os
import stat
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from harness import synthetic  # noqa: E402
from picket_storage import publish, recorder as recorder_module  # noqa: E402
from picket_storage.recorder import CameraRecorder  # noqa: E402

INSTANCE = "3f6c0e0a-7c1e-4a55-9a43-1c2c9d8a5b10"
SOURCE = "rtsp://127.0.0.1:9/cam01_sub"

FAKE = '''#!{python}
import os, shutil, signal, sys, time
mode = os.environ["FAKE_MODE"]
with open(os.environ["FAKE_PIDFILE"], "a") as handle:
    handle.write(f"{{os.getpid()}}\\n")
args = sys.argv[1:]
listing = args[args.index("-segment_list") + 1]
pattern = args[-1]

def emit(source=None, listed=True) -> None:
    name = os.path.basename(pattern) % 0
    shutil.copy(source or os.environ["FAKE_SEGMENT"], os.path.join(os.path.dirname(pattern), name))
    if listed:
        with open(listing, "a") as out:
            out.write(name + ",0,1\\n")

if mode == "flood":
    line = ("x" * 200 + "\\n").encode()
    for _ in range(10000):          # 2 MB, far over a 64 KiB pipe
        os.write(2, line)
    emit()
elif mode == "stall":
    signal.signal(signal.SIGINT, signal.SIG_IGN)
elif mode == "segment":
    emit()
elif mode == "picture_stall":
    # The picture of this file ends after 2 s; the file stays and is not closed while the child runs.
    emit(os.environ["FAKE_STALLED"], listed=False)   # an open segment is not listed until it closes
while True:
    time.sleep(0.2)
'''


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True   # a zombie still answers: a child that was never waited for counts as alive


class FakeFfmpeg(unittest.TestCase):
    def setUp(self) -> None:
        synthetic.require_ffmpeg(self)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.root = self.base / "root"
        self.root.mkdir()
        (self.root / ".picket-media.toml").write_text(
            f'version = 1\ncomponent = "storage"\ninstance_id = "{INSTANCE}"\ncreation_release = "0.1.0"\n')
        self.fake = self.base / "fake-ffmpeg"
        self.fake.write_text(FAKE.format(python=sys.executable))
        self.fake.chmod(self.fake.stat().st_mode | stat.S_IXUSR)
        self.pidfile = self.base / "pids"
        segment = synthetic.make_fragmented_mp4(self.base / "segment.mp4", seconds=2.0)
        stalled = synthetic.make_stalled_picture_mp4(self.base / "stalled.mp4")
        env = {"FAKE_PIDFILE": str(self.pidfile), "FAKE_SEGMENT": str(segment), "FAKE_STALLED": str(stalled)}
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.reap_stragglers)

    def pids(self) -> list[int]:
        return [int(line) for line in self.pidfile.read_text().split()] if self.pidfile.exists() else []

    def reap_stragglers(self) -> None:
        for pid in self.pids():
            try:
                os.kill(pid, 9)
            except ProcessLookupError:
                pass

    def recorder(self, mode: str, **extra) -> CameraRecorder:
        os.environ["FAKE_MODE"] = mode
        rec = CameraRecorder(root=self.root, camera_id="cam01", source_url=SOURCE, instance_id=INSTANCE,
                             segment_seconds=3, ffmpeg=str(self.fake), **extra)
        rec.terminate_grace = 1.0
        return rec

    def assert_no_survivors(self) -> None:
        pids = self.pids()
        self.assertTrue(pids)
        self.assertEqual([pid for pid in pids if alive(pid)], [], "a child outlived the recorder")

    def test_the_rtsp_socket_timeout_is_passed(self) -> None:
        command = self.recorder("segment")._command("run", self.base / "x.csv")
        position = command.index("-timeout")
        self.assertEqual(command[position + 1], str(recorder_module.RTSP_TIMEOUT_US))
        self.assertLess(position, command.index("-i"), "an input option must precede -i")

    def test_a_flooded_stderr_pipe_does_not_stop_recording(self) -> None:
        rec = self.recorder("flood", stall_seconds=60)
        rec.run(8.0)
        self.assertGreaterEqual(rec.stats.published, 1, "FFmpeg blocked on an undrained stderr pipe")
        self.assertTrue(rec.stats.last_error, "the stderr tail is kept for the status")
        self.assertLessEqual(len(rec.stats.last_error), 200)
        self.assert_no_survivors()

    def test_a_silent_child_is_restarted_by_the_stall_watchdog(self) -> None:
        rec = self.recorder("stall", stall_seconds=1.5)
        rec.run(7.0)
        self.assertGreaterEqual(rec.stats.restarts, 1)
        self.assertTrue(any("stalled" in event for event in rec.stats.events), list(rec.stats.events))
        self.assertGreaterEqual(len(self.pids()), 2, "a new child must replace the stalled one")
        self.assert_no_survivors()

    def test_a_picture_that_stops_while_the_sound_goes_on_is_restarted(self) -> None:
        # The file keeps growing with sound (its bytes change), so only the picture's clock can see it.
        rec = self.recorder("picture_stall", stall_seconds=60)
        rec.video_stall_seconds = 1.5
        rec.run(6.0)
        self.assertGreaterEqual(rec.stats.restarts, 1)
        self.assertTrue(any("video stalled" in event for event in rec.stats.events), list(rec.stats.events))
        self.assertGreaterEqual(len(self.pids()), 2, "a new child must replace the one whose picture stopped")
        self.assert_no_survivors()

    def test_repeated_picture_stalls_with_sound_hold_the_sound_back_for_the_next_run(self) -> None:
        rec = self.recorder("segment", stall_seconds=60)
        rec.clock = lambda: 100.0
        rec.audio_on_run = True
        rec._note_picture_stall("video stalled")
        self.assertEqual(rec.audio_hold_until, 0.0, "one stall restarts with sound as before")
        rec._note_picture_stall("video stalled")
        self.assertGreater(rec.audio_hold_until, 100.0)
        self.assertEqual(rec.video_stalls, 0)
        rec._note_picture_stall("stalled")
        self.assertEqual(rec.video_stalls, 0, "other reasons end the count")

    def test_a_growing_segment_is_not_a_stall(self) -> None:
        rec = self.recorder("segment", stall_seconds=60)
        rec.run(3.0)
        self.assertEqual(rec.stats.restarts, 0)
        self.assert_no_survivors()

    def test_a_failing_publication_restarts_the_recorder_without_an_orphan(self) -> None:
        calls = {"n": 0}
        real = publish.publish_segment

        def flaky(**kwargs):
            calls["n"] += 1
            if calls["n"] == 1:
                raise OSError(28, "No space left on device")
            return real(**kwargs)

        rec = self.recorder("segment", stall_seconds=60)
        stop = threading.Event()
        with mock.patch.object(recorder_module, "publish_segment", flaky):
            thread = threading.Thread(target=rec.run_supervised, args=(stop, 0.2, 0.5))
            thread.start()
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline and not (rec.stats.failures and rec.stats.published):
                time.sleep(0.1)
            stop.set()
            thread.join(30)
        self.assertFalse(thread.is_alive())
        self.assertEqual(rec.stats.failures, 1)
        self.assertGreaterEqual(rec.stats.published, 1)
        self.assertGreaterEqual(len(self.pids()), 2)
        self.assert_no_survivors()
        # The segment staged by the failed run was published by salvage, not left or quarantined.
        self.assertGreaterEqual(len(list((self.root / "continuous").rglob("*.json"))), 2)
        self.assertEqual([p for p in (self.root / ".staging" / "cam01").glob("*.mp4")], [])
        self.assertFalse((self.root / ".quarantine").exists())

    def test_stats_events_stay_bounded(self) -> None:
        rec = self.recorder("segment")
        for number in range(500):
            rec.stats.events.append(f"event {number}")
        self.assertEqual(len(rec.stats.events), recorder_module.MAX_EVENTS)


if __name__ == "__main__":
    unittest.main()
