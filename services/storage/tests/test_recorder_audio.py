"""The 24/7 recording of a sub stream takes its sound from the main stream (the sub has none),
and restarts when that sound stops. The FFmpeg command and the decisions are checked here; a live
camera checks the rest on the runtime."""

import sys
import tempfile
import unittest
from pathlib import Path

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
        self.assertIn("sound stopped from the main stream; restarting", rec.stats.events)

    def test_a_run_without_sound_does_not_restart_for_silence(self) -> None:
        rec = make(Path(self.tmp.name), probe_audio=lambda url: False)
        rec.audio_on_run = False
        rec.silent_segments = 10
        self.assertFalse(rec._sound_changed())


if __name__ == "__main__":
    unittest.main()
