"""Publication and reconciliation rules, tested on real files. No camera, no
restreamer: the synthetic MP4 source from the harness supplies the media."""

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
from watchpost_storage import media, recovery  # noqa: E402
from watchpost_storage.ids import uuid7, valid_uuid  # noqa: E402
from watchpost_storage.publish import publish_segment, quarantine  # noqa: E402

INSTANCE = "3f6c0e0a-7c1e-4a55-9a43-1c2c9d8a5b10"
START = datetime(2026, 11, 13, 12, 0, 0, tzinfo=timezone.utc)


class Ids(unittest.TestCase):
    def test_uuid7_is_version_seven_with_the_rfc_variant(self) -> None:
        value = uuid7()
        self.assertTrue(valid_uuid(value))
        self.assertEqual(value[14], "7")
        self.assertIn(value[19], "89ab")

    def test_uuid7_sorts_by_creation_time(self) -> None:
        earlier = uuid7(now_ms=1_700_000_000_000)
        later = uuid7(now_ms=1_700_000_005_000)
        self.assertLess(earlier, later)


class Publish(unittest.TestCase):
    def setUp(self) -> None:
        synthetic.require_ffmpeg(self)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "root"

    def staged(self, name: str = "seg_00000000.mp4") -> Path:
        staging = self.root / ".staging" / "cam01"
        staging.mkdir(parents=True, exist_ok=True)
        return synthetic.make_fragmented_mp4(staging / name, seconds=2.0)

    def test_publish_commits_a_sidecar_that_matches_the_media(self) -> None:
        staged = self.staged()
        sidecar = publish_segment(
            root=self.root, staged=staged, camera_id="cam01", instance_id=INSTANCE,
            node_id="storage-node", start_utc=START, end_utc=START + timedelta(seconds=2),
        )
        final = self.root / sidecar["relative_path"]
        self.assertTrue(final.exists())
        self.assertFalse(staged.exists(), "the staged file moved, it was not copied")
        self.assertEqual(json.loads(final.with_suffix(".json").read_text())["segment_id"], sidecar["segment_id"])
        digest, size = media.sha256_and_size(final)
        self.assertEqual((digest, size), (sidecar["sha256"], sidecar["byte_length"]))
        self.assertGreater(sidecar["init_byte_length"], 0)
        self.assertLess(sidecar["init_byte_length"], size)
        self.assertEqual(sidecar["relative_path"].split("/")[:2], ["continuous", "cam01"])

    def test_unreadable_staged_file_is_quarantined_and_not_published(self) -> None:
        staging = self.root / ".staging" / "cam01"
        staging.mkdir(parents=True)
        broken = staging / "seg_00000001.mp4"
        broken.write_bytes(b"not a video")
        with self.assertRaises(media.MediaError):
            publish_segment(
                root=self.root, staged=broken, camera_id="cam01", instance_id=INSTANCE,
                node_id="storage-node", start_utc=START, end_utc=START + timedelta(seconds=2),
            )
        self.assertFalse(broken.exists())
        self.assertTrue(any(p.name.endswith(".reason.txt") for p in (self.root / ".quarantine").iterdir()))
        self.assertFalse((self.root / "continuous").exists())


class Reconcile(unittest.TestCase):
    def setUp(self) -> None:
        synthetic.require_ffmpeg(self)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "root"

    def publish(self, seconds: float = 2.0) -> dict:
        staging = self.root / ".staging" / "cam01"
        staging.mkdir(parents=True, exist_ok=True)
        staged = synthetic.make_fragmented_mp4(staging / f"s_{uuid7()}.mp4", seconds=seconds)
        return publish_segment(
            root=self.root, staged=staged, camera_id="cam01", instance_id=INSTANCE,
            node_id="storage-node", start_utc=START, end_utc=START + timedelta(seconds=seconds),
        )

    def test_a_committed_pair_is_valid(self) -> None:
        sidecar = self.publish()
        report = recovery.reconcile(self.root, INSTANCE, camera_id="cam01")
        self.assertEqual([p.name for p in report.valid], [Path(sidecar["relative_path"]).name])
        self.assertEqual(report.quarantined, [])

    def test_media_without_sidecar_is_quarantined(self) -> None:
        sidecar = self.publish()
        (self.root / sidecar["relative_path"]).with_suffix(".json").unlink()
        report = recovery.reconcile(self.root, INSTANCE, camera_id="cam01")
        self.assertEqual(report.valid, [])
        self.assertEqual(len(report.quarantined), 1)
        self.assertIn("media without sidecar", report.quarantined[0][1])

    def test_sidecar_without_media_is_reported_as_missing(self) -> None:
        sidecar = self.publish()
        (self.root / sidecar["relative_path"]).unlink()
        report = recovery.reconcile(self.root, INSTANCE, camera_id="cam01")
        self.assertEqual(report.valid, [])
        self.assertEqual(len(report.missing), 1)

    def test_checksum_mismatch_is_quarantined_as_corrupt(self) -> None:
        sidecar = self.publish()
        final = self.root / sidecar["relative_path"]
        with final.open("r+b") as stream:
            stream.seek(-4, 2)
            stream.write(b"\x00\x00\x00\x00")
        report = recovery.reconcile(self.root, INSTANCE, camera_id="cam01")
        self.assertEqual(report.valid, [])
        self.assertIn("checksum", report.quarantined[0][1])

    def test_unplayable_staging_leftovers_are_quarantined(self) -> None:
        staging = self.root / ".staging" / "cam01"
        staging.mkdir(parents=True)
        (staging / "abandoned.mp4").write_bytes(b"partial")
        (staging / "run.csv").write_text("listing\n")
        report = recovery.reconcile(self.root, INSTANCE, camera_id="cam01")
        self.assertEqual(report.valid, [])
        self.assertEqual(list(staging.iterdir()), [])
        self.assertEqual(len(report.quarantined), 2)

    def test_a_playable_staging_leftover_is_published_not_quarantined(self) -> None:
        staging = self.root / ".staging" / "cam01"
        whole = synthetic.make_fragmented_mp4(staging / "run_00000000.mp4", seconds=4.0)
        # A killed FFmpeg stops between or inside fragments: cut the file in the middle.
        data = whole.read_bytes()
        whole.write_bytes(data[: len(data) * 3 // 4])
        report = recovery.reconcile(self.root, INSTANCE, camera_id="cam01")
        self.assertEqual(len(report.valid), 1, report.quarantined)
        self.assertEqual(list(staging.iterdir()), [])
        self.assertFalse((self.root / ".quarantine").exists())
        sidecar = json.loads(report.valid[0].with_suffix(".json").read_text())
        self.assertGreater(sidecar["duration_ms"], 0)
        self.assertEqual(sidecar["byte_length"], report.valid[0].stat().st_size)

    def test_an_upload_partial_in_ingest_staging_is_still_quarantined(self) -> None:
        staging = self.root / ".staging" / "_ingest"
        synthetic.make_fragmented_mp4(staging / "upload.mp4", seconds=2.0)
        report = recovery.reconcile(self.root, INSTANCE)
        self.assertEqual(report.valid, [])
        self.assertEqual(len(report.quarantined), 1)

    def test_another_instance_is_refused_and_nothing_moves(self) -> None:
        sidecar = self.publish()
        final = self.root / sidecar["relative_path"]
        with self.assertRaises(recovery.InstanceMismatch):
            recovery.reconcile(self.root, "11111111-2222-4333-8444-555555555555", camera_id="cam01")
        self.assertTrue(final.exists())
        self.assertTrue(final.with_suffix(".json").exists())
        self.assertFalse((self.root / ".quarantine").exists())

    def test_a_per_camera_reconcile_leaves_other_cameras_alone(self) -> None:
        other = self.root / ".staging" / "cam02"
        other.mkdir(parents=True)
        active = other / "live.mp4"
        active.write_bytes(b"being written")
        recovery.reconcile(self.root, INSTANCE, camera_id="cam01")
        self.assertTrue(active.exists())


class Quarantine(unittest.TestCase):
    def test_quarantine_keeps_the_evidence_and_writes_a_reason(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            item = root / "item.bin"
            item.write_bytes(b"x")
            target = quarantine(root, item, "reason text")
            self.assertTrue(target.exists())
            self.assertEqual(target.read_bytes(), b"x")
            self.assertIn("reason text", target.with_name(target.name + ".reason.txt").read_text())


if __name__ == "__main__":
    unittest.main()
