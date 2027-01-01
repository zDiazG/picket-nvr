"""A published segment whose audio track holds no sample: the recorder logs it and restarts its child.

The media is real: two 3 s fragmented MP4 files made by FFmpeg, one with sound and one whose audio
track is declared in the initialization part but holds no sample (the stalled audio input). The
child process is replaced by a fake, as in test_recorder_audio.py.
"""

import io
import shutil
import subprocess
import sys
import tempfile
import threading
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from picket_storage import fmp4, recorder  # noqa: E402

SUB = "rtsp://127.0.0.1:8554/cam01_sub"
JOINED = "rtsp://127.0.0.1:8554/cam01_live_sd"
INSTANCE = "3f6c0e0a-7c1e-4a55-9a43-1c2c9d8a5b10"
FRAGMENTED = "empty_moov+default_base_moof+frag_keyframe"


def make_fixture(path: Path, empty_audio: bool) -> Path:
    """Three seconds of 10 fps video and AAC. With `empty_audio` the audio is trimmed to nothing, so
    the track is still written to the initialization part and its fragments carry no sample."""
    command = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
               "-f", "lavfi", "-i", "testsrc=size=320x240:rate=10",
               "-f", "lavfi", "-i", "anullsrc=r=48000:cl=mono",
               "-map", "0:v", "-map", "1:a", "-t", "3",
               "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-g", "10",
               "-c:a", "aac", "-b:a", "48k"]
    if empty_audio:
        command += ["-af", "atrim=end=0"]
    command += ["-movflags", FRAGMENTED, "-f", "mp4", str(path)]
    subprocess.run(command, check=True, timeout=120)
    return path


class Fixtures(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        if shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None:
            raise unittest.SkipTest("ffmpeg is not installed")
        cls.tmp = tempfile.TemporaryDirectory()
        cls.with_sound = make_fixture(Path(cls.tmp.name) / "sound.mp4", empty_audio=False)
        cls.without_sound = make_fixture(Path(cls.tmp.name) / "silent-input.mp4", empty_audio=True)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.tmp.cleanup()


class Samples(Fixtures):
    def test_the_scan_tells_a_track_with_samples_from_an_empty_one(self) -> None:
        sound = fmp4.scan(self.with_sound)
        self.assertGreater(sound.sample_count("audio"), 0)
        self.assertEqual(sound.sample_count("video"), 30)
        empty = fmp4.scan(self.without_sound)
        self.assertEqual(empty.sample_count("audio"), 0)
        self.assertEqual(empty.sample_count("video"), 30)
        self.assertIsNotNone(recorder.media.probe(self.without_sound).audio_codec,
                             "the container probe still reports the audio track: the scan is needed")

    def test_an_unreadable_file_is_a_media_error(self) -> None:
        with self.assertRaises(recorder.media.MediaError):
            fmp4.scan(Path(self.tmp.name) / "missing.mp4")


class RecorderCase(Fixtures):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, True)
        (self.root / ".staging" / "cam01").mkdir(parents=True)
        self.now = 1000.0

    def rec(self, probe=lambda url: True, **kw) -> recorder.CameraRecorder:
        return recorder.CameraRecorder(root=self.root, camera_id="cam01", source_url=SUB, instance_id=INSTANCE,
                                       joined_source_url=JOINED, probe_audio=probe, clock=lambda: self.now, **kw)

    def publish(self, source: Path, name: str, segment_id: str, audio_complete) -> dict:
        """Place a fixture where a published segment lives and return its sidecar fields."""
        relative = f"continuous/cam01/2026/12/13/{name}.mp4"
        target = self.root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(source, target)
        return {"segment_id": segment_id, "relative_path": relative, "audio_codec": "aac",
                "audio_complete": audio_complete, "end_utc": "2026-12-13T00:00:00.000Z"}

    def test_a_segment_without_samples_in_its_audio_track_logs_a_warning_and_asks_for_a_restart(self) -> None:
        rec = self.rec()
        sidecar = self.publish(self.without_sound, "empty", "seg-empty", audio_complete=False)
        with self.assertLogs("picket_storage.recorder", level="WARNING") as logs:
            rec._check_audio(sidecar)
        self.assertTrue(rec.audio_stalled)
        self.assertEqual(rec.audio_restarts, 1)
        self.assertIn("camera cam01", logs.output[0])
        self.assertIn("seg-empty", logs.output[0])
        self.assertTrue(any("does not cover its picture" in e for e in rec.stats.events))

    def test_a_segment_with_sound_changes_nothing(self) -> None:
        rec = self.rec()
        rec.audio_restarts = 2
        sidecar = self.publish(self.with_sound, "sound", "seg-sound", audio_complete=True)
        with mock.patch.object(recorder.LOG, "warning") as warning:
            rec._check_audio(sidecar)
        warning.assert_not_called()
        self.assertFalse(rec.audio_stalled)
        self.assertEqual(rec.audio_restarts, 0, "a segment with sound ends the run of restarts")

    def test_a_segment_without_an_audio_track_carries_no_verdict(self) -> None:
        rec = self.rec()
        rec.audio_restarts = 2
        sidecar = {"segment_id": "seg-video", "relative_path": "continuous/cam01/none.mp4",
                   "audio_codec": None, "audio_complete": None}
        rec._check_audio(sidecar)
        self.assertFalse(rec.audio_stalled)
        self.assertEqual(rec.audio_restarts, 2, "no audio track neither restarts nor resets the count")

    def test_at_the_bound_a_child_with_sound_from_the_source_restarts_once_into_video_only_for_a_while(self) -> None:
        rec = self.rec()
        rec.audio_on_run = True
        rec.audio_restarts = recorder.AUDIO_STALL_RESTARTS
        sidecar = self.publish(self.without_sound, "again", "seg-again", audio_complete=False)
        rec._check_audio(sidecar)
        self.assertTrue(rec.audio_stalled, "one restart at the bound, so the next run has no sound")
        self.assertEqual(rec.audio_hold_until, self.now + recorder.AUDIO_RECHECK_S)
        self.now += recorder.AUDIO_RECHECK_S - 1
        self.assertFalse(rec._want_audio(), "the source is held off until the recheck interval has passed")
        self.now += 1
        self.assertTrue(rec._want_audio(), "then the source is asked again")

    def test_at_the_bound_a_child_with_sound_from_the_main_stream_does_not_restart(self) -> None:
        rec = self.rec(probe=lambda url: False)
        rec.audio_on_run = False
        rec.audio_restarts = recorder.AUDIO_STALL_RESTARTS
        sidecar = self.publish(self.without_sound, "main", "seg-main", audio_complete=False)
        with self.assertLogs("picket_storage.recorder", level="WARNING"):
            rec._check_audio(sidecar)
        self.assertFalse(rec.audio_stalled)
        self.assertEqual(rec.audio_hold_until, 0.0)

    def test_a_silent_run_restarts_within_the_bound_and_then_holds_the_source(self) -> None:
        rec = self.rec()
        rec.audio_on_run = True
        rec.silent_segments = recorder.AUDIO_SILENT_SEGMENTS
        self.assertTrue(rec._sound_changed())
        self.assertEqual(rec.audio_restarts, 1, "the silent restart counts toward the bound")
        rec.audio_restarts = recorder.AUDIO_STALL_RESTARTS
        rec.silent_segments = recorder.AUDIO_SILENT_SEGMENTS
        self.assertTrue(rec._sound_changed())
        self.assertGreater(rec.audio_hold_until, self.now)


class Warmer:
    """Stands in for the reader that keeps the joined stream open."""

    def __init__(self) -> None:
        self.code = None

    def poll(self):
        return self.code

    def kill(self) -> None:
        self.code = -9

    def wait(self, timeout=None):
        return self.code


class Churn(RecorderCase):
    """A source that keeps reporting sound while its output stays silent. The children are fakes: each
    publishes two silent segments, and the fake clock moves on with each child start."""

    def run_children(self, probe, starts: int, seconds_per_child: float) -> list[bool]:
        rec = self.rec(probe=probe)
        stop = threading.Event()
        audio_flags: list[bool] = []

        def fake_popen(command, **kwargs):
            audio_flags.append(rec.audio_on_run)
            if len(audio_flags) >= starts:
                stop.set()
            # A plain object, not a Mock: the supervision loop polls it many times and a Mock would
            # record every call. Each poll moves the fake clock on one second; the child exits once
            # it has run seconds_per_child, so every run ends and the next one starts.
            end = self.now + seconds_per_child
            child = types.SimpleNamespace(returncode=None, stderr=io.BytesIO(b""), pid=0)

            def poll():
                self.now += 1.0
                if self.now >= end:
                    child.returncode = 0
                return child.returncode

            child.poll = poll
            return child

        def silent_publish(listing, offset):
            if rec.audio_on_run:
                rec.silent_segments += 1
            return offset

        fake_subprocess = types.SimpleNamespace(Popen=fake_popen, PIPE=subprocess.PIPE, DEVNULL=subprocess.DEVNULL)
        rec._terminate = lambda proc: None
        rec._open_warmer = lambda: Warmer()
        with mock.patch.object(recorder, "subprocess", fake_subprocess), \
                mock.patch.object(recorder, "BACKOFF_START_S", 0.0), \
                mock.patch.object(rec, "_publish_listed", silent_publish), \
                mock.patch.object(recorder.time, "sleep", lambda s: None):
            rec.run(run_seconds=10**9, stop=stop)
        return audio_flags

    def test_a_source_with_sound_and_silent_output_cannot_restart_on_every_segment(self) -> None:
        flags = self.run_children(probe=lambda url: True, starts=60, seconds_per_child=60.0)
        with_audio = sum(flags)
        self.assertGreater(with_audio, 0, "the source is tried")
        elapsed = 60.0 * len(flags)
        self.assertLessEqual(with_audio, recorder.AUDIO_STALL_RESTARTS + 1 + int(elapsed // recorder.AUDIO_RECHECK_S) + 1)
        self.assertFalse(all(flags), "the runs in between go video only")

    def test_a_source_without_sound_runs_video_only_and_asks_on_the_recheck_schedule(self) -> None:
        flags = self.run_children(probe=lambda url: False, starts=20, seconds_per_child=60.0)
        self.assertFalse(any(flags), "no run asks for sound when the source has none")


class Restart(Fixtures):
    def test_the_recorder_restarts_its_child_after_an_empty_audio_segment(self) -> None:
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, True)
        (root / ".staging" / "cam01").mkdir(parents=True)
        stop = threading.Event()
        children = Children(root, stop)
        rec = recorder.CameraRecorder(root=root, camera_id="cam01", source_url=SUB, instance_id=INSTANCE,
                                      joined_source_url=JOINED, probe_audio=lambda url: True)
        published = {"segment_id": "seg-first", "relative_path": "continuous/cam01/2026/12/13/first.mp4",
                     "audio_codec": "aac", "audio_complete": False, "end_utc": "2026-12-13T00:00:00.000Z"}
        target = root / published["relative_path"]
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(self.without_sound, target)
        rec._terminate = lambda proc: None
        rec._open_warmer = lambda: Warmer()
        # Only the recorder's view of subprocess is replaced: ffprobe in media.py still runs for real.
        fake_subprocess = types.SimpleNamespace(Popen=children, PIPE=subprocess.PIPE, DEVNULL=subprocess.DEVNULL)
        with mock.patch.object(recorder, "publish_segment", return_value=published), \
                mock.patch.object(recorder, "subprocess", fake_subprocess), \
                mock.patch.object(recorder, "BACKOFF_START_S", 0.0), \
                mock.patch.object(recorder.time, "sleep", lambda s: None):
            with self.assertLogs("picket_storage.recorder", level="WARNING"):
                rec.run(run_seconds=10**9, stop=stop)
        self.assertEqual(len(children.commands), 2, "the stalled child was replaced by a new one")
        self.assertEqual(rec.stats.restarts, 1)
        self.assertTrue(any(e.startswith("ffmpeg audio stalled") for e in rec.stats.events))


class Children:
    """Replaces subprocess.Popen. The first child publishes one empty-audio segment and then runs
    until it is ended; later children run until the test stops them."""

    def __init__(self, rec_root: Path, stop: threading.Event) -> None:
        self.rec_root, self.stop = rec_root, stop
        self.commands: list[list[str]] = []

    def __call__(self, command, **kwargs):
        self.commands.append(command)
        listing = Path(command[command.index("-segment_list") + 1])
        name = listing.stem + "_00000000.mp4"
        staged = self.rec_root / ".staging" / "cam01" / name
        if len(self.commands) == 1:
            staged.write_bytes(b"segment")
            with listing.open("a") as stream:
                stream.write(f"{name},0,3\n")
        else:
            self.stop.set()
        child = mock.Mock()
        child.poll.return_value = None
        child.returncode = 0
        child.stderr = io.BytesIO(b"")
        return child


if __name__ == "__main__":
    unittest.main()
