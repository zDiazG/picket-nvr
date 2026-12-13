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

from picket_storage import media, recorder  # noqa: E402

SUB = "rtsp://127.0.0.1:8554/cam01_sub"
MAIN = "rtsp://127.0.0.1:8554/cam01_main"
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


class Counts(Fixtures):
    def test_packet_counts_tell_a_track_with_samples_from_an_empty_one(self) -> None:
        sound = media.packet_counts(self.with_sound)
        self.assertGreater(sound["audio"], 0)
        self.assertEqual(sound["video"], 30)
        empty = media.packet_counts(self.without_sound)
        self.assertEqual(empty.get("audio", 0), 0)
        self.assertEqual(empty["video"], 30)
        self.assertIsNotNone(media.probe(self.without_sound).audio_codec,
                             "the container probe still reports the audio track: the packet count is needed")

    def test_an_unreadable_file_is_a_media_error(self) -> None:
        with self.assertRaises(media.MediaError):
            media.packet_counts(Path(self.tmp.name) / "missing.mp4")


class Recorder(Fixtures):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, True)
        (self.root / ".staging" / "cam01").mkdir(parents=True)

    def rec(self, **kw) -> recorder.CameraRecorder:
        return recorder.CameraRecorder(root=self.root, camera_id="cam01", source_url=SUB, instance_id=INSTANCE,
                                       audio_source_url=MAIN, probe_audio=lambda url: True, **kw)

    def publish(self, source: Path, name: str, segment_id: str) -> dict:
        """Place a fixture where a published segment lives and return its sidecar fields."""
        relative = f"continuous/cam01/2026/12/13/{name}.mp4"
        target = self.root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(source, target)
        return {"segment_id": segment_id, "relative_path": relative, "audio_codec": "aac", "end_utc": "2026-12-13T00:00:00.000Z"}

    def test_a_segment_without_samples_in_its_audio_track_logs_a_warning_and_asks_for_a_restart(self) -> None:
        rec = self.rec()
        sidecar = self.publish(self.without_sound, "empty", "seg-empty")
        with self.assertLogs("picket_storage.recorder", level="WARNING") as logs:
            rec._check_audio(sidecar)
        self.assertTrue(rec.audio_stalled)
        self.assertEqual(rec.audio_stall_restarts, 1)
        self.assertIn("camera cam01", logs.output[0])
        self.assertIn("seg-empty", logs.output[0])
        self.assertTrue(any("audio track without samples" in e for e in rec.stats.events))

    def test_a_segment_with_sound_changes_nothing(self) -> None:
        rec = self.rec()
        rec.audio_stall_restarts = 2
        sidecar = self.publish(self.with_sound, "sound", "seg-sound")
        with mock.patch.object(recorder.LOG, "warning") as warning:
            rec._check_audio(sidecar)
        warning.assert_not_called()
        self.assertFalse(rec.audio_stalled)
        self.assertEqual(rec.audio_stall_restarts, 0, "a segment with sound ends the run of stalls")

    def test_a_segment_without_an_audio_track_is_not_probed(self) -> None:
        rec = self.rec()
        sidecar = {"segment_id": "seg-video", "relative_path": "continuous/cam01/none.mp4", "audio_codec": None}
        with mock.patch.object(recorder.media, "packet_counts") as counts:
            rec._check_audio(sidecar)
        counts.assert_not_called()
        self.assertFalse(rec.audio_stalled)

    def test_restarts_in_a_row_are_bounded_while_the_input_stays_dead(self) -> None:
        rec = self.rec()
        rec.audio_stall_restarts = recorder.AUDIO_STALL_RESTARTS
        sidecar = self.publish(self.without_sound, "again", "seg-again")
        with self.assertLogs("picket_storage.recorder", level="WARNING") as logs:
            rec._check_audio(sidecar)
        self.assertFalse(rec.audio_stalled, "no further restart")
        self.assertIn("not restarting again", logs.output[0])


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


class Restart(Fixtures):
    def test_the_recorder_restarts_its_child_after_an_empty_audio_segment(self) -> None:
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, True)
        (root / ".staging" / "cam01").mkdir(parents=True)
        stop = threading.Event()
        children = Children(root, stop)
        rec = recorder.CameraRecorder(root=root, camera_id="cam01", source_url=SUB, instance_id=INSTANCE,
                                      audio_source_url=MAIN, probe_audio=lambda url: True)
        published = {"segment_id": "seg-first", "relative_path": "continuous/cam01/2026/12/13/first.mp4",
                     "audio_codec": "aac", "end_utc": "2026-12-13T00:00:00.000Z"}
        target = root / published["relative_path"]
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(self.without_sound, target)
        rec._terminate = lambda proc: None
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


if __name__ == "__main__":
    unittest.main()
