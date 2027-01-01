"""Capture: command building, the frame queue, the watchdog and real FFmpeg runs."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from harness import fake_ffmpeg, synthetic  # noqa: E402
from picket_vision import capture, media  # noqa: E402

W, H = 16, 8
SOURCE = "rtsp://127.0.0.1:8554/cam01-main"


def wait_for(predicate, timeout: float = 15.0) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(0.05)
    return False


def fast(**extra) -> capture.CaptureSettings:
    values = dict(width=W, height=H, fps=10, segment_seconds=2, stall_seconds=1.0, backoff_start=0.1,
                  backoff_max=0.3, stable_after=100.0, stop_grace=2.0)
    values.update(extra)
    return capture.CaptureSettings(**values)


class Command(unittest.TestCase):
    def build(self, settings, source=SOURCE) -> list[str]:
        return capture.build_command(source, settings, Path("/seg"), "run1", Path("/seg/run1.csv"))

    def test_software_is_the_default_and_decodes_on_the_cpu(self) -> None:
        command = self.build(capture.CaptureSettings(width=1280, height=720, fps=5))
        self.assertNotIn("-hwaccel", command)
        self.assertIn("fps=5,scale=1280:720:flags=bilinear,format=gray", command)
        self.assertEqual(command[command.index("-i") + 1], SOURCE)
        self.assertIn("copy", command)
        self.assertIn("pipe:1", command)

    def test_vaapi_needs_the_setting_and_a_device(self) -> None:
        with_device = self.build(capture.CaptureSettings(hwaccel="vaapi", device="/dev/dri/renderD128"))
        self.assertIn("-hwaccel", with_device)
        self.assertEqual(with_device[with_device.index("-hwaccel_device") + 1], "/dev/dri/renderD128")
        self.assertTrue(any("scale_vaapi" in part for part in with_device))
        self.assertLess(with_device.index("-hwaccel"), with_device.index("-i"))
        for settings in (capture.CaptureSettings(hwaccel="vaapi"), capture.CaptureSettings(device="/dev/dri/x")):
            self.assertNotIn("-hwaccel", self.build(settings))

    def test_bad_acceleration_and_device_are_refused(self) -> None:
        with self.assertRaises(ValueError):
            capture.choose_preset("cuda", "/dev/dri/renderD128")
        for device in ("renderD128", "/etc/passwd", "/dev/../etc/x", "/dev/dri/a b"):
            with self.subTest(device), self.assertRaises(ValueError):
                capture.choose_preset("vaapi", device)

    def test_without_a_consumer_there_is_no_frame_output(self) -> None:
        command = self.build(capture.CaptureSettings(decode=False))
        self.assertNotIn("pipe:1", command)
        self.assertNotIn("rawvideo", command)

    def test_a_camera_address_is_never_a_source(self) -> None:
        for bad in ("rtsp://192.0.2.21:554/onvif1", "http://127.0.0.1/x"):
            with self.subTest(bad), self.assertRaises(ValueError):
                self.build(capture.CaptureSettings(), bad)

    def test_segments_are_fragmented_and_keyframe_cut(self) -> None:
        command = self.build(capture.CaptureSettings(segment_seconds=7))
        self.assertIn("movflags=empty_moov+default_base_moof+frag_keyframe", command)
        self.assertEqual(command[command.index("-segment_time") + 1], "7")


class Supervision(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)

    def camera(self, camera_id: str, plan, **extra) -> capture.CameraCapture:
        record = self.base / f"rec-{camera_id}"
        directory = self.base / f"bin-{camera_id}"
        directory.mkdir()
        binary = fake_ffmpeg.make(directory, record, plan, W * H)
        cap = capture.CameraCapture(camera_id, SOURCE, fast(ffmpeg=str(binary), **extra),
                                    self.base / f"seg-{camera_id}")
        self.addCleanup(cap.stop)
        cap.record = record
        return cap

    def starts(self, cap) -> int:
        return len(list(cap.record.glob("start-*.json")))

    def test_frames_arrive_with_the_configured_size(self) -> None:
        cap = self.camera("cam01", [("run", 0)])
        cap.start()
        frame = cap.get_frame(timeout=10)
        self.assertIsNotNone(frame)
        self.assertEqual(len(frame.data), W * H)
        self.assertEqual(cap.health()["state"], "running")

    def test_the_queue_is_bounded_and_counts_drops(self) -> None:
        cap = self.camera("cam01", [("run", 0)], queue_frames=3, max_frame_age=60, stall_seconds=60)
        cap.start()
        self.assertTrue(wait_for(lambda: cap.health()["dropped"] >= 5))
        self.assertLessEqual(cap.health()["queue_depth"], 3)
        first = cap.get_frame(timeout=1)
        second = cap.get_frame(timeout=1)
        self.assertLess(first.seq, second.seq)
        self.assertGreater(first.seq, 1, "the oldest frames were the ones dropped")

    def test_old_frames_are_discarded_and_counted(self) -> None:
        cap = self.camera("cam01", [("stall", 3)], queue_frames=10, max_frame_age=0.3, stall_seconds=60)
        cap.start()
        self.assertTrue(wait_for(lambda: cap.health()["frames"] == 3))
        time.sleep(0.5)
        self.assertIsNone(cap.get_frame(timeout=0.2))
        self.assertEqual(cap.health()["dropped_stale"], 3)

    def test_a_stalled_source_restarts_alone(self) -> None:
        stalled = self.camera("cam01", [("stall", 3), ("run", 0)])
        healthy = self.camera("cam02", [("run", 0)], stall_seconds=60)
        healthy.start()
        stalled.start()
        self.assertTrue(wait_for(lambda: stalled.health()["stalls"] >= 1))
        self.assertTrue(wait_for(lambda: self.starts(stalled) >= 2))
        self.assertTrue(wait_for(lambda: stalled.health()["frames"] > 3))
        self.assertEqual(self.starts(healthy), 1, "the other camera's child was not touched")
        self.assertEqual(healthy.health()["restarts"], 0)
        self.assertEqual(stalled.health()["last_exit"], "stalled")

    def test_a_crash_restarts_with_bounded_backoff_and_reports_the_error(self) -> None:
        cap = self.camera("cam01", [("crash", 1), ("crash", 1), ("run", 0)], stall_seconds=60)
        cap.start()
        self.assertTrue(wait_for(lambda: self.starts(cap) >= 3))
        health = cap.health()
        self.assertEqual(health["restarts"], 2)
        self.assertEqual(health["last_exit"], "exited with 5")
        self.assertIn("simulated failure", health["last_error"])

    def test_restarts_are_bounded_then_the_state_is_failed(self) -> None:
        cap = self.camera("cam01", [("crash", 0)], max_consecutive_failures=2, failed_retry=60)
        cap.start()
        self.assertTrue(wait_for(lambda: cap.health()["state"] == "failed"))
        count = self.starts(cap)
        time.sleep(0.8)
        self.assertEqual(self.starts(cap), count, "no fast retries after the bound")

    def test_a_missing_binary_backs_off_and_stays_up(self) -> None:
        cap = capture.CameraCapture("cam01", SOURCE, fast(ffmpeg=str(self.base / "absent")), self.base / "seg")
        self.addCleanup(cap.stop)
        cap.start()
        self.assertTrue(wait_for(lambda: "cannot start" in cap.health()["last_exit"]))

    def test_stop_ends_the_child(self) -> None:
        cap = self.camera("cam01", [("run", 0)], stall_seconds=60)
        cap.start()
        self.assertTrue(wait_for(lambda: cap.health()["frames"] > 0))
        pid = cap._proc.pid
        cap.stop()
        self.assertEqual(cap.health()["state"], "stopped")
        with self.assertRaises(ProcessLookupError):
            os.kill(pid, 0)


class RealFfmpeg(unittest.TestCase):
    def setUp(self) -> None:
        synthetic.require_ffmpeg(self)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.source = synthetic.make_camera_like_source(self.base / "src.mkv", seconds=6, fps=10)

    def run_capture(self, seconds: float, consume: bool, **extra):
        segments: list[capture.SegmentFile] = []
        settings = capture.CaptureSettings(width=160, height=120, fps=5, segment_seconds=2, stop_grace=5.0,
                                           decode=consume, **extra)
        cap = capture.CameraCapture("cam01", f"file:{self.source}", settings, self.base / "seg",
                                    on_segment=segments.append)
        cap.start()
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if consume:
                cap.get_frame(timeout=0.2)
            else:
                time.sleep(0.2)
        cap.stop()
        return cap, segments

    def test_frames_and_playable_segments_from_one_input(self) -> None:
        cap, segments = self.run_capture(7, consume=True)
        health = cap.health()
        self.assertGreaterEqual(health["frames"], 20)
        self.assertLessEqual(health["dropped"], 0.2 * health["frames"], health)  # startup bursts may drop a few
        self.assertGreaterEqual(len(segments), 2)
        self.assertEqual(health["segments"], len(segments))
        for item in segments[:2]:
            info = synthetic.probe(item.path)
            self.assertGreater(info["duration"], 0.5)
            self.assertIn(("video", "h264"), info["streams"])
            self.assertIn(("audio", "aac"), info["streams"])
            audio = json.loads(subprocess.run(
                ["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries",
                 "stream=sample_rate,channels", "-of", "json", str(item.path)],
                check=True, capture_output=True, text=True, timeout=30).stdout)["streams"][0]
            self.assertEqual((audio["sample_rate"], audio["channels"]), ("48000", 1))
            self.assertTrue(item.has_sound)
        self.assertEqual(list((self.base / "seg").glob("*.csv")), [])

    def test_audio_far_ahead_of_the_video_does_not_stretch_a_segment(self) -> None:
        """Regression: G.711 audio whose timestamps start 30 s ahead of the video gave a segment of
        4 s of video and 34 s of audio. The command is the real one, run to the end of a finite file
        without ``-re``: real-time pacing would hold the early audio back by its timestamp and test
        the pacing of one FFmpeg version instead of the timestamps. Checked on FFmpeg 5.1 and 8."""
        source = synthetic.make_camera_like_source(self.base / "ahead.mkv", seconds=6, fps=10, audio_offset=30.0)
        segment_dir = self.base / "ahead-seg"
        segment_dir.mkdir()
        command = capture.build_command(f"file:{source}", capture.CaptureSettings(segment_seconds=2, decode=False),
                                        segment_dir, "run", self.base / "ahead.csv")
        at = command.index("-re")
        del command[at:at + 3]          # -re -stream_loop -1
        subprocess.run(command, check=True, timeout=60, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        files = sorted(segment_dir.glob("*.mp4"))
        self.assertGreaterEqual(len(files), 3)
        for path in files:
            spans = synthetic.track_spans(path)
            self.assertIn("audio", spans, f"{path.name}: the audio is kept, not dropped")
            self.assertLess(abs(spans["audio"] - spans["video"]), 0.6, (path.name, spans))

    def test_lost_sound_does_not_stretch_the_segments(self) -> None:
        """Regression: the camera link lost packets, the sound track fell behind the picture and each
        segment claimed that distance as its own length. FFmpeg hides a lag of up to 10 s. Real time matters here, so ``-re`` stays."""
        clean = synthetic.make_camera_like_source(self.base / "whole.mkv", seconds=24, fps=10)
        source = self.base / "lossy.mkv"
        subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-y", "-i", str(clean), "-c", "copy",
                        "-bsf:a", r"noise=drop=gte(pts*tb\,2)*lt(pts*tb\,16)", str(source)], check=True, timeout=60)
        self.assertLess(len(synthetic.packet_times(source, "audio")), 0.6 * len(synthetic.packet_times(clean, "audio")))
        segment_dir = self.base / "lossy-seg"
        segment_dir.mkdir()
        command = capture.build_command(f"file:{source}", capture.CaptureSettings(segment_seconds=2, decode=False),
                                        segment_dir, "run", self.base / "lossy.csv")
        at = command.index("-stream_loop")
        del command[at:at + 2]
        subprocess.run(command, check=True, timeout=60, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        lengths = [media.probe(path).duration_s for path in sorted(segment_dir.glob("*.mp4"))]
        # Where the gap is cut depends on the FFmpeg version: 26.1 s in total with 9.1 and 27.1 s with
        # 6.1. Without the correction the same source gives 41 s or more, and one segment of 5.8 s.
        self.assertGreater(sum(lengths), 23.0, lengths)
        self.assertLess(sum(lengths), 32.0, lengths)
        self.assertLessEqual(max(lengths), 5.5, lengths)

    def test_a_frame_left_from_an_old_session_does_not_stretch_the_first_segment(self) -> None:
        """Regression: the first frame of an idle camera profile carried the time of the previous
        session, 2588 s behind the next one. The first segment claimed that time and every keyframe
        after it closed a segment."""
        clean = synthetic.make_camera_like_source(self.base / "clean.mkv", seconds=6, fps=10)
        source = self.base / "stale.mkv"
        subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-y", "-i", str(clean), "-map", "0:v", "-c", "copy",
                        "-bsf:v", r"setts=ts=if(eq(N\,0)\,TS\,TS+2588/TB)", str(source)], check=True, timeout=60)
        segment_dir = self.base / "stale-seg"
        segment_dir.mkdir()
        command = capture.build_command(f"file:{source}", capture.CaptureSettings(segment_seconds=2, decode=False),
                                        segment_dir, "run", self.base / "stale.csv")
        at = command.index("-re")
        del command[at:at + 3]          # -re -stream_loop -1
        subprocess.run(command, check=True, timeout=60, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        spans = [synthetic.track_spans(path)["video"] for path in sorted(segment_dir.glob("*.mp4"))]
        self.assertAlmostEqual(sum(spans), 6.0, delta=0.3, msg=str(spans))
        self.assertLessEqual(max(spans), 3.2, spans)      # a cut can wait for the next keyframe, 1 s away
        self.assertLessEqual(len(spans), 3, spans)

    def test_sound_that_starts_a_little_late_still_counts(self) -> None:
        self.assertTrue(media.Probe(16.0, "h264", "aac", 14.0).has_sound)
        self.assertFalse(media.Probe(60.0, "h264", "aac", 5.0).has_sound)
        self.assertFalse(media.Probe(60.0, "h264", None).has_sound)
        self.assertIsNone(media.Probe(60.0, "h264", "aac", None).has_sound)

    def test_the_audio_filter_is_part_of_the_command(self) -> None:
        command = capture.build_command("file:/x.mkv", capture.CaptureSettings(), Path("/s"), "run", Path("/s/l.csv"))
        self.assertEqual(command[command.index("-af") + 1], capture.AUDIO_FILTER)
        self.assertLess(command.index("-af"), command.index("aac"))

    def test_fallback_capture_keeps_audio_optional(self) -> None:
        command = capture.build_command("file:/x.mkv", capture.CaptureSettings(require_audio=False),
                                        Path("/s"), "run", Path("/s/l.csv"))
        self.assertEqual(command[command.index("-map", command.index("-map") + 1) + 1], "0:a:0?")
        self.assertLess(command.index("-af"), command.index("aac"))

    def test_a_source_without_sound_keeps_picture_in_every_segment(self) -> None:
        source = synthetic.make_camera_like_source(self.base / "video-only.mkv", seconds=6, audio=False)
        segments: list[capture.SegmentFile] = []
        cap = capture.CameraCapture("cam01", f"file:{source}",
                                    capture.CaptureSettings(width=160, height=120, segment_seconds=2,
                                                            decode=False, stop_grace=5.0),
                                    self.base / "video-only-segments", on_segment=segments.append)
        cap.start()
        time.sleep(4.5)
        cap.stop()
        self.assertGreaterEqual(len(segments), 2)
        for segment in segments:
            info = synthetic.probe(segment.path)
            self.assertIn(("video", "h264"), info["streams"])
            self.assertNotIn("audio", [kind for kind, _codec in info["streams"]])
            self.assertFalse(segment.has_sound)

    def test_audio_that_stops_early_marks_the_segment_incomplete_but_keeps_video(self) -> None:
        source = synthetic.make_camera_like_source(self.base / "short-audio.mkv", seconds=6, audio_seconds=0.4)
        probe = media.probe(source)
        self.assertFalse(probe.has_sound)
        cap = capture.CameraCapture("cam01", f"file:{source}",
                                    capture.CaptureSettings(width=160, height=120, segment_seconds=2,
                                                            decode=False, stop_grace=5.0),
                                    self.base / "short-audio-segments")
        segments: list[capture.SegmentFile] = []
        cap.on_segment = segments.append
        cap.start()
        time.sleep(4.5)
        cap.stop()
        self.assertGreaterEqual(len(segments), 2)
        self.assertTrue(all("video" in [kind for kind, _codec in synthetic.probe(item.path)["streams"]]
                            for item in segments))
        self.assertTrue(any(item.has_sound is False for item in segments))

    def test_a_slow_consumer_makes_the_queue_drop_and_stay_bounded(self) -> None:
        slow = capture.CameraCapture("cam01", f"file:{self.source}",
                                     capture.CaptureSettings(width=160, height=120, fps=10, queue_frames=2,
                                                             segment_seconds=2, stop_grace=5.0),
                                     self.base / "seg2")
        slow.start()
        time.sleep(4)
        health = slow.health()
        slow.stop()
        self.assertLessEqual(health["queue_depth"], 2)
        self.assertGreater(health["dropped"], 10)

    def test_without_a_consumer_only_segments_are_made(self) -> None:
        cap, segments = self.run_capture(5, consume=False)
        self.assertEqual(cap.health()["frames"], 0)
        self.assertGreaterEqual(len(segments), 1)

    def test_a_real_stalled_source_is_restarted(self) -> None:
        fifo = self.base / "live.fifo"
        os.mkfifo(fifo)
        release = threading.Event()

        def feed() -> None:
            # Real time for three seconds, then the pipe stays open and silent: a stall.
            with open(fifo, "wb") as sink:
                proc = subprocess.Popen(["ffmpeg", "-nostdin", "-v", "error", "-re", "-i", str(self.source),
                                         "-t", "3", "-c", "copy", "-f", "matroska", "pipe:1"], stdout=sink)
                proc.wait()
                release.wait(40)

        thread = threading.Thread(target=feed, daemon=True)
        thread.start()
        cap = capture.CameraCapture(
            "cam01", f"file:{fifo}",
            capture.CaptureSettings(width=160, height=120, fps=5, segment_seconds=2, stall_seconds=3.0,
                                    backoff_start=0.2, stop_grace=3.0, decode=True),
            self.base / "segf")
        self.addCleanup(release.set)
        cap.start()
        try:
            self.assertTrue(wait_for(lambda: cap.health()["frames"] > 0, 15))
            self.assertTrue(wait_for(lambda: cap.health()["restarts"] >= 1, 30))
        finally:
            cap.stop()
            release.set()
            thread.join(10)


if __name__ == "__main__":
    unittest.main()
