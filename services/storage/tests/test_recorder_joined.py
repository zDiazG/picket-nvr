"""A recording that changes from the sub stream to the joined stream, on real RTSP media.

The defect this guards against: segments with sound that kept only a few of the camera's pictures
while their length looked right. So the pictures in each segment are counted.
"""

from __future__ import annotations

import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from harness import synthetic  # noqa: E402
from harness.rtsp_live import LiveRtspSource  # noqa: E402
from picket_storage import fmp4, recorder  # noqa: E402

INSTANCE = "3f6c0e0a-7c1e-4a55-9a43-1c2c9d8a5b10"
FPS = 10


class JoinedStream(unittest.TestCase):
    def setUp(self) -> None:
        synthetic.require_ffmpeg(self)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.sub = LiveRtspSource(fps=FPS, fan_out=True).start()
        self.addCleanup(self.sub.close)

    def record(self, joined: LiveRtspSource, seconds: float, done) -> tuple[recorder.CameraRecorder, list[dict]]:
        sidecars: list[dict] = []
        stop = threading.Event()
        rec = recorder.CameraRecorder(root=self.root, camera_id="cam01", source_url=self.sub.url,
                                      joined_source_url=joined.url, instance_id=INSTANCE, segment_seconds=3)

        def published(sidecar: dict) -> None:
            sidecars.append(sidecar)
            if done(sidecars):
                stop.set()

        rec.on_publish = published
        with mock.patch.object(recorder, "AUDIO_WARM_S", 4.0), mock.patch.object(recorder, "MIN_RATE_SEGMENT_S", 1.0):
            rec.run(run_seconds=seconds, stop=stop)
        self.assertIsNone(rec.warmer, "no reader is left behind")
        return rec, sidecars

    def rate(self, sidecar: dict) -> float:
        count = fmp4.scan(self.root / sidecar["relative_path"]).sample_count("video")
        return count / (sidecar["duration_ms"] / 1000)

    def test_segments_with_sound_keep_every_picture(self) -> None:
        joined = LiveRtspSource(fps=FPS, fan_out=True, audio=True).start()
        self.addCleanup(joined.close)
        rec, sidecars = self.record(joined, 60, lambda s: sum(1 for x in s if x.get("audio_codec")) >= 3)
        self.assertFalse(sidecars[0].get("audio_codec"), "the picture is recorded before the sound is ready")
        with_sound = [s for s in sidecars if s.get("audio_codec")]
        self.assertGreaterEqual(len(with_sound), 3, list(rec.stats.events))
        # The first picture after the change stays longer, so the rate counts from the second segment.
        for sidecar in with_sound[1:]:
            self.assertGreater(self.rate(sidecar), 0.9 * FPS)
        self.assertTrue(all(s["audio_complete"] for s in with_sound[:-1]), "the sound covers the picture")

    def test_a_joined_stream_that_loses_pictures_is_left_for_the_picture_alone(self) -> None:
        joined = LiveRtspSource(fps=2, fan_out=True, audio=True).start()
        self.addCleanup(joined.close)

        def back(sidecars: list[dict]) -> bool:
            sound = [i for i, s in enumerate(sidecars) if s.get("audio_codec")]
            return bool(sound) and len(sidecars) > sound[-1] + 1

        rec, sidecars = self.record(joined, 60, back)
        self.assertTrue(any("pictures per second" in e for e in rec.stats.events), list(rec.stats.events))
        self.assertGreater(rec.audio_hold_until, rec.clock(), "the joined stream rests before it is tried again")
        self.assertGreater(self.rate(sidecars[-1]), 0.9 * FPS, "full picture again")


if __name__ == "__main__":
    unittest.main()
