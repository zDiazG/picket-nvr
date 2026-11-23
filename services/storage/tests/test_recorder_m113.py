"""M1.13 recorder behavior: audio is recorded when the camera has it, and a segment's
time window comes from the media and the moment the file closed, not from when the
recorder process started."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from harness import synthetic  # noqa: E402
from watchpost_storage import media, publish  # noqa: E402
from watchpost_storage.recorder import CameraRecorder  # noqa: E402

INSTANCE = "3f6c0e0a-7c1e-4a55-9a43-1c2c9d8a5b10"


def prepare_root(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / ".watchpost-media.toml").write_text(
        f'version = 1\ncomponent = "storage"\ninstance_id = "{INSTANCE}"\ncreation_release = "0.1.0"\n',
        encoding="utf-8")
    return root


def sidecars(root: Path) -> list[dict]:
    paths = sorted((root / "continuous").rglob("*.json"))
    return sorted((json.loads(p.read_text()) for p in paths), key=lambda d: d["start_utc"])


def parse(stamp: str) -> datetime:
    return datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=timezone.utc)


class RecordedAudio(unittest.TestCase):
    def setUp(self) -> None:
        synthetic.require_ffmpeg(self)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)

    def record(self, source: Path, seconds: float = 11.0) -> list[dict]:
        root = prepare_root(self.base / "root")
        recorder = CameraRecorder(root=root, camera_id="cam01", source_url=f"file:{source}",
                                  instance_id=INSTANCE, segment_seconds=3)
        recorder.run(seconds)
        self.assertEqual(recorder.stats.quarantined, 0, recorder.stats.last_error)
        return sidecars(root)

    def test_g711_audio_is_recorded_as_aac(self) -> None:
        source = synthetic.make_camera_like_source(self.base / "with-audio.mkv", audio=True)
        records = self.record(source)
        self.assertGreaterEqual(len(records), 2)
        for record in records:
            self.assertEqual(record["audio_codec"], "aac")
            self.assertEqual(record["video_codec"], "h264")
            found = synthetic.probe(self.base / "root" / record["relative_path"])
            self.assertIn(("audio", "aac"), found["streams"])

    def test_a_camera_without_audio_still_records(self) -> None:
        source = synthetic.make_camera_like_source(self.base / "silent.mkv", audio=False)
        records = self.record(source)
        self.assertGreaterEqual(len(records), 2)
        for record in records:
            self.assertNotIn("audio_codec", record)


class WindowFromTheMedia(unittest.TestCase):
    def setUp(self) -> None:
        synthetic.require_ffmpeg(self)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)

    def test_window_is_the_close_time_minus_the_measured_duration(self) -> None:
        root = prepare_root(self.base / "root")
        staged_dir = root / ".staging" / "cam01"
        staged_dir.mkdir(parents=True)
        staged = synthetic.make_fragmented_mp4(staged_dir / "a.mp4", seconds=3.0)
        closed = datetime(2026, 11, 14, 12, 0, 10, tzinfo=timezone.utc)
        sidecar = publish.publish_segment(
            root=root, staged=staged, camera_id="cam01", instance_id=INSTANCE,
            node_id="storage-node", closed_utc=closed)
        self.assertEqual(sidecar["end_utc"], "2026-11-14T12:00:10.000Z")
        start, end = parse(sidecar["start_utc"]), parse(sidecar["end_utc"])
        self.assertAlmostEqual((end - start).total_seconds(), sidecar["duration_ms"] / 1000, delta=0.002)

    def test_one_run_leaves_no_gap_larger_than_a_second_between_segments(self) -> None:
        source = synthetic.make_camera_like_source(self.base / "src.mkv", audio=True)
        root = prepare_root(self.base / "root")
        recorder = CameraRecorder(root=root, camera_id="cam01", source_url=f"file:{source}",
                                  instance_id=INSTANCE, segment_seconds=3)
        before = datetime.now(timezone.utc)
        recorder.run(12.0)
        after = datetime.now(timezone.utc)
        records = sidecars(root)
        self.assertGreaterEqual(len(records), 3)
        for earlier, later in zip(records, records[1:]):
            gap = (parse(later["start_utc"]) - parse(earlier["end_utc"])).total_seconds()
            self.assertLess(abs(gap), 1.0, f"unexpected gap {gap:.2f}s")
        self.assertGreaterEqual(parse(records[0]["start_utc"]), before - timedelta(seconds=2))
        self.assertLessEqual(parse(records[-1]["end_utc"]), after + timedelta(seconds=1))

    def test_publish_requires_a_window_or_a_close_time(self) -> None:
        root = prepare_root(self.base / "root")
        with self.assertRaises(ValueError):
            publish.publish_segment(root=root, staged=self.base / "x.mp4", camera_id="cam01",
                                    instance_id=INSTANCE, node_id="n")


if __name__ == "__main__":
    unittest.main()
