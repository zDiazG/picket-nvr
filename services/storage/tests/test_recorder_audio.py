"""The 24/7 recording of a sub stream takes its sound from the main stream (the sub has none),
and restarts when that sound stops. The FFmpeg command and the decisions are checked here; a live
camera checks the rest on the runtime."""

import io
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from picket_storage import recorder  # noqa: E402

SUB = "rtsp://127.0.0.1:8554/cam01_sub"
MAIN = "rtsp://127.0.0.1:8554/cam01_main"
INSTANCE = "3f6c0e0a-7c1e-4a55-9a43-1c2c9d8a5b10"


def make(root: Path, **kw) -> recorder.CameraRecorder:
    (root / ".staging").mkdir(parents=True, exist_ok=True)
    options = {"audio_source_url": MAIN, **kw}
    return recorder.CameraRecorder(root=root, camera_id="cam01", source_url=SUB, instance_id=INSTANCE, **options)


class FakeClock:
    """The recorder's injectable clock. Its sleep advances the same clock, so a run of
    several minutes takes no real time."""

    def __init__(self) -> None:
        self.now = 0.0
        self.on_sleep = None

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds
        if self.on_sleep is not None:
            self.on_sleep(self.now)


class FakeChild:
    """Stands in for the FFmpeg child: it runs until the recorder ends it."""

    def __init__(self) -> None:
        self.alive = True
        self.returncode = None
        self.stderr = io.BytesIO(b"")
        self.pid = 0

    def poll(self):
        return None if self.alive else self.returncode

    def wait(self, timeout=None):
        return self.returncode


def end_child(proc: FakeChild) -> None:
    proc.alive, proc.returncode = False, 0


class Children:
    """Replaces subprocess.Popen: it records each command and returns a FakeChild."""

    def __init__(self) -> None:
        self.commands: list[list[str]] = []
        self.children: list[FakeChild] = []
        self.on_start = None

    def __call__(self, command, **kwargs):
        child = FakeChild()
        self.commands.append(command)
        self.children.append(child)
        if self.on_start is not None:
            self.on_start(child)
        return child


class ScriptedProbe:
    """A sound probe that answers from the fake clock and records when it was asked."""

    def __init__(self, clock: FakeClock, answer) -> None:
        self.clock = clock
        self.answer = answer
        self.times: list[float] = []

    def __call__(self, url: str) -> bool:
        self.times.append(self.clock.now)
        return self.answer(self.clock.now)


def inputs_of(command: list[str]) -> list[str]:
    return [command[i + 1] for i, a in enumerate(command) if a == "-i"]


def maps_of(command: list[str]) -> list[str]:
    return [command[i + 1] for i, a in enumerate(command) if a == "-map"]


class Command(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_with_sound_the_main_stream_is_a_second_input_timed_by_arrival(self) -> None:
        rec = make(self.root)
        cmd = rec._command("run1", self.root / "run1.csv", audio=True)
        inputs = [i for i, a in enumerate(cmd) if a == "-i"]
        self.assertEqual([cmd[i + 1] for i in inputs], [SUB, MAIN])
        self.assertEqual(cmd.count("-use_wallclock_as_timestamps"), 2, "both inputs are stamped by arrival")
        maps = [cmd[i + 1] for i, a in enumerate(cmd) if a == "-map"]
        self.assertEqual(maps, ["0:v:0", "1:a:0?"], "video from the sub, sound from the main, the sound optional")
        self.assertIn("aac", cmd)

    def test_without_sound_the_command_is_the_sub_stream_alone(self) -> None:
        rec = make(self.root)
        cmd = rec._command("run1", self.root / "run1.csv", audio=False)
        self.assertEqual([cmd[i + 1] for i, a in enumerate(cmd) if a == "-i"], [SUB])
        self.assertEqual(cmd.count("-use_wallclock_as_timestamps"), 0)
        self.assertEqual([cmd[i + 1] for i, a in enumerate(cmd) if a == "-map"], ["0:v:0", "0:a:0?"])

    def test_a_sound_source_outside_the_loopback_is_refused(self) -> None:
        with self.assertRaises(ValueError):
            make(self.root, audio_source_url="rtsp://192.0.2.1:554/onvif1")


class Probe(unittest.TestCase):
    def test_the_probe_reads_little_and_may_take_longer_than_a_warm_stream_needs(self) -> None:
        from unittest import mock
        done = mock.Mock(returncode=0, stdout="audio\n")
        with mock.patch.object(recorder.subprocess, "run", return_value=done) as run:
            self.assertTrue(recorder._has_audio(MAIN))
        argv = run.call_args.args[0]
        self.assertEqual(argv[argv.index("-analyzeduration") + 1], "1000000")
        self.assertEqual(argv[argv.index("-probesize") + 1], "100000")
        # A main stream that nobody reads opens in about 8 s; the limit leaves room for that.
        self.assertGreaterEqual(run.call_args.kwargs["timeout"], 20)
        self.assertEqual(argv[-1], MAIN)

    def test_a_probe_without_an_audio_track_or_with_an_error_is_false(self) -> None:
        from unittest import mock
        for done in (mock.Mock(returncode=0, stdout=""), mock.Mock(returncode=1, stdout="audio\n")):
            with mock.patch.object(recorder.subprocess, "run", return_value=done):
                self.assertFalse(recorder._has_audio(MAIN))


class Decisions(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def test_sound_is_wanted_when_the_main_stream_has_it_and_a_failed_probe_means_none(self) -> None:
        rec = make(Path(self.tmp.name), probe_audio=lambda url: True)
        self.assertTrue(rec._want_audio())
        rec = make(Path(self.tmp.name), probe_audio=lambda url: False)
        self.assertFalse(rec._want_audio())

        def broken(url):
            raise OSError("no ffprobe")

        rec = make(Path(self.tmp.name), probe_audio=broken)
        self.assertFalse(rec._want_audio(), "a probe that cannot run never costs the picture")

    def test_no_sound_source_means_no_sound_and_no_restart(self) -> None:
        rec = recorder.CameraRecorder(root=Path(self.tmp.name), camera_id="cam01", source_url=SUB, instance_id=INSTANCE)
        self.assertFalse(rec._want_audio())
        rec.audio_on_run, rec.silent_segments = True, 99
        self.assertFalse(rec._sound_changed())

    def test_a_run_with_sound_restarts_after_silent_segments_and_not_before(self) -> None:
        rec = make(Path(self.tmp.name), probe_audio=lambda url: True)
        rec.audio_on_run = True
        rec.silent_segments = recorder.AUDIO_SILENT_SEGMENTS - 1
        self.assertFalse(rec._sound_changed())
        rec.silent_segments = recorder.AUDIO_SILENT_SEGMENTS
        self.assertTrue(rec._sound_changed())
        self.assertTrue(any(e.startswith("sound stopped from the sound source; restart") for e in rec.stats.events))

    def test_a_run_without_sound_does_not_restart_for_silence(self) -> None:
        rec = make(Path(self.tmp.name), probe_audio=lambda url: False)
        rec.audio_on_run = False
        rec.silent_segments = 10
        self.assertFalse(rec._sound_changed())


class Runs(unittest.TestCase):
    """The decisions made inside a live run. FFmpeg is replaced by FakeChild, time by FakeClock."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.clock = FakeClock()
        self.children = Children()
        for patcher in (mock.patch.object(recorder.time, "sleep", self.clock.sleep),
                        mock.patch.object(recorder.subprocess, "Popen", self.children)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def rec(self, probe, **kw) -> recorder.CameraRecorder:
        rec = make(self.root, probe_audio=probe, clock=self.clock, **kw)
        rec._terminate = end_child
        rec.staging.mkdir(parents=True, exist_ok=True)
        return rec

    def test_a_run_with_sound_restarts_after_the_silent_segment_limit(self) -> None:
        rec = self.rec(lambda url: True)
        listing = rec.staging / "run1.csv"
        written = []

        def close_segment(now: float) -> None:
            # FFmpeg closes one 100 s segment at a time; the sound stays off in each of them.
            if len(written) < 5 and now >= 100.0 * (len(written) + 1):
                name = f"run1_{len(written):08d}.mp4"
                (rec.staging / name).write_bytes(b"segment")
                with listing.open("a") as stream:
                    stream.write(f"{name},{len(written) * 100},{(len(written) + 1) * 100}\n")
                written.append(name)

        self.clock.on_sleep = close_segment
        silent = lambda *a, **kw: {"end_utc": "2026-11-24T00:00:00Z", "audio_codec": None}  # noqa: E731
        with mock.patch.object(recorder, "publish_segment", side_effect=silent):
            code, why = rec._run_child("run1", listing, lambda: self.clock.now >= 1000.0)
        self.assertEqual(rec.stats.published, recorder.AUDIO_SILENT_SEGMENTS, "restart right after the limit")
        self.assertLess(self.clock.now, recorder.AUDIO_RECHECK_S, "the restart came from silence, not the recheck")
        self.assertIn(MAIN, inputs_of(self.children.commands[0]), "the run began with sound")
        self.assertTrue(any(e.startswith("sound stopped from the sound source; restart") for e in rec.stats.events))

    def test_after_the_recheck_a_stream_that_gains_audio_is_recorded_with_aac(self) -> None:
        probe = ScriptedProbe(self.clock, lambda now: now >= recorder.AUDIO_RECHECK_S)
        rec = self.rec(probe)
        stop = threading.Event()
        # The second child is the audio run: it starts after the recheck found sound, and ends the test.
        self.children.on_start = lambda child: stop.set() if len(self.children.children) == 2 else None
        with mock.patch.object(recorder, "BACKOFF_START_S", 0.0):
            rec.run(run_seconds=10**9, stop=stop)
        self.assertEqual(len(probe.times), 3, "at the start, at the recheck, and at the audio restart")
        self.assertEqual(probe.times[0], 0.0)
        self.assertTrue(recorder.AUDIO_RECHECK_S <= probe.times[1] < recorder.AUDIO_RECHECK_S + 1.0)
        first, second = self.children.commands
        self.assertNotIn(MAIN, inputs_of(first), "the first run had no sound")
        self.assertEqual(inputs_of(second), [SUB, MAIN])
        self.assertEqual(maps_of(second), ["0:v:0", "1:a:0?"])
        self.assertEqual(second[second.index("-c:a") + 1], "aac", "the sound is recorded as AAC")
        self.assertEqual(rec.stats.restarts, 1)

    def test_no_recheck_before_the_interval_has_passed(self) -> None:
        probe = ScriptedProbe(self.clock, lambda now: False)
        rec = self.rec(probe)
        rec._run_child("run1", rec.staging / "run1.csv", lambda: self.clock.now >= recorder.AUDIO_RECHECK_S - 1.0)
        self.assertEqual(probe.times, [0.0], "one probe at the start and none until the interval is over")

    def test_a_probe_that_times_out_is_no_sound_for_that_run(self) -> None:
        rec = make(self.root)   # the real ffprobe probe
        timeout = subprocess.TimeoutExpired("ffprobe", recorder.AUDIO_PROBE_S)
        with mock.patch.object(recorder.subprocess, "run", side_effect=timeout):
            self.assertFalse(rec._want_audio())

    def test_a_failed_probe_records_the_picture_without_sound_and_the_recorder_keeps_running(self) -> None:
        def broken(now: float) -> bool:
            raise subprocess.TimeoutExpired("ffprobe", recorder.AUDIO_PROBE_S)

        probe = ScriptedProbe(self.clock, broken)
        rec = self.rec(probe)
        code, why = rec._run_child("run1", rec.staging / "run1.csv",
                                   lambda: self.clock.now >= recorder.AUDIO_RECHECK_S + 1.0)
        self.assertEqual(why, "stopped", "no exception, the run ends at its deadline")
        self.assertFalse(rec.audio_on_run)
        self.assertEqual(len(probe.times), 2, "one probe at the start and one at the recheck")
        self.assertEqual(probe.times[0], 0.0)
        self.assertGreaterEqual(probe.times[1], recorder.AUDIO_RECHECK_S)
        self.assertNotIn(MAIN, inputs_of(self.children.commands[0]))


if __name__ == "__main__":
    unittest.main()
