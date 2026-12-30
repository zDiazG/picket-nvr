"""Clip and fallback segment ingest: idempotency, conflicts, restarts and refused media."""

from __future__ import annotations

import hashlib
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from harness import synthetic  # noqa: E402
from harness.node import NodeFixture  # noqa: E402
from picket_storage import ingest, media  # noqa: E402
from picket_storage.ids import uuid7  # noqa: E402
from picket_storage.state import StateDb  # noqa: E402

CLIP = "11111111-2222-4333-8444-555555555555"
PRODUCER = "66666666-7777-4888-8999-000000000000"
START, END = "2026-11-13T12:00:00.000Z", "2026-11-13T12:00:03.000Z"


def files(root: Path, pattern: str) -> list[Path]:
    return sorted(p for p in root.rglob(pattern) if p.is_file())


class IngestCase(unittest.TestCase):
    def setUp(self) -> None:
        synthetic.require_ffmpeg(self)
        self.node = NodeFixture(self, extra_routes=ingest.register_ingest_routes)
        self.media = self.node.media
        self.video = synthetic.make_fragmented_mp4(self.node.base / "in.mp4", seconds=3.0).read_bytes()

    def put_clip(self, data: bytes | None = None, clip: str = CLIP, client: str = "vision", digest: str | None = None,
                 camera: str = "cam01", start: str = START, end: str = END, profile: str | None = None):
        data = self.video if data is None else data
        digest = digest or hashlib.sha256(data).hexdigest()
        query = f"camera={camera}&producer_id={PRODUCER}&start_utc={start}&end_utc={end}"
        if profile is not None:
            query += f"&profile={profile}"
        return self.node.call("PUT", f"/v1/clips/{clip}?{query}", client, body=data,
                              headers={"Content-SHA256": digest, "Content-Type": "video/mp4"})

    def put_segment(self, data: bytes | None = None, segment: str | None = None, init: int | None = None,
                    client: str = "vision", start: str = START, end: str = END, profile: str = "main"):
        data = self.video if data is None else data
        segment = segment or uuid7()
        if init is None:
            path = self.node.base / "probe.mp4"
            path.write_bytes(data)
            init = media.init_length(path)
        query = f"camera=cam01&start_utc={start}&end_utc={end}&profile={profile}&init_byte_length={init}"
        result = self.node.call("PUT", f"/v1/segments/{segment}?{query}", client, body=data,
                                headers={"Content-SHA256": hashlib.sha256(data).hexdigest()})
        return segment, result

    def quarantined(self) -> list[Path]:
        return files(self.media / ".quarantine", "*.mp4") + files(self.media / ".quarantine", "*.part")


class Clips(IngestCase):
    def test_a_clip_is_published_once_with_a_receipt_and_a_sidecar(self) -> None:
        status, _r, body = self.put_clip()
        self.assertEqual(status, 201)
        self.assertEqual(body, {"media_id": CLIP, "camera_id": "cam01", "sha256": hashlib.sha256(self.video).hexdigest(),
                                "byte_length": len(self.video), "published_utc": body["published_utc"]})
        self.assertTrue(body["published_utc"].endswith("Z"))
        mp4 = self.media / "clips/cam01/2026/11/13" / f"{CLIP}.mp4"
        self.assertEqual(mp4.read_bytes(), self.video)
        sidecar = json.loads(mp4.with_suffix(".json").read_text())
        self.assertEqual((sidecar["kind"], sidecar["clip_id"], sidecar["producer_id"]), ("clip", CLIP, PRODUCER))
        self.assertEqual(sidecar["source"]["node_id"], "vision-01")   # from the certificate
        self.assertEqual(sidecar["source"]["profile"], "main")
        self.assertNotIn("origin", sidecar["source"])
        self.assertEqual(sidecar["start_utc"], START)
        self.assertEqual(files(self.media / ".staging" / "_ingest", "*"), [])
        change = self.node.call("GET", "/v1/changes", "hub")[2]["changes"][-1]
        self.assertEqual((change["kind"], change["media_id"], change["action"]), ("clip", CLIP, "published"))

    def test_the_same_id_and_content_returns_the_prior_outcome_and_writes_nothing(self) -> None:
        first = self.put_clip()
        before = files(self.media, "*")
        status, _r, body = self.put_clip()
        self.assertEqual((status, body), (200, first[2]))
        self.assertEqual(files(self.media, "*"), before)
        self.assertEqual(len(self.node.call("GET", "/v1/changes", "hub")[2]["changes"]), 1)

    def test_the_same_id_with_other_content_or_camera_is_a_conflict(self) -> None:
        self.put_clip()
        other = self.video + b"\0"
        status, _r, body = self.put_clip(other)
        self.assertEqual((status, body["code"]), (409, "checksum_conflict"))
        self.assertEqual((self.media / "clips/cam01/2026/11/13" / f"{CLIP}.mp4").read_bytes(), self.video)

    def test_receipts_and_conflicts_survive_a_restart(self) -> None:
        first = self.put_clip()[2]
        self.node.state.close()
        reopened = StateDb(self.node.state_dir / "state.sqlite3")
        self.addCleanup(reopened.close)
        self.node.context.state = reopened
        status, _r, body = self.put_clip()
        self.assertEqual((status, body), (200, first))
        self.assertEqual(self.put_clip(self.video + b"\0")[0], 409)

    def test_a_crash_between_the_sidecar_and_the_receipt_is_reconciled_on_retry(self) -> None:
        first = self.put_clip()[2]
        state = self.node.state
        with state.lock, state.db:
            state.db.execute("UPDATE receipts SET state='publishing', response=NULL WHERE media_id=?", (CLIP,))
        state.in_flight.clear()
        status, _r, body = self.put_clip()
        self.assertEqual((status, body), (200, first))
        self.assertEqual(state.get(CLIP).state, "published")

    def test_a_corrupt_body_with_a_matching_checksum_is_quarantined_and_refused(self) -> None:
        garbage = b"this is not an mp4 file" * 100
        status, _r, body = self.put_clip(garbage)
        self.assertEqual((status, body["code"]), (400, "invalid_media"))
        self.assertEqual(len(self.quarantined()), 1)
        self.assertEqual(files(self.media / "clips", "*"), [])
        self.assertIsNone(self.node.state.get(CLIP))
        self.assertEqual(self.put_clip()[0], 201)   # a corrected upload under the same ID is new

    def test_a_truncated_media_file_is_quarantined_and_refused(self) -> None:
        # A fragmented MP4 plays to its last whole fragment, so a cut at a fragment boundary
        # can pass; a cut inside the first fragment must not.
        cut = self.video[:media_init(self) + 40]
        status, _r, body = self.put_clip(cut, clip="aaaaaaaa-2222-4333-8444-555555555555")
        self.assertEqual((status, body["code"]), (400, "invalid_media"))
        self.assertTrue(self.quarantined())

    def test_a_body_that_does_not_match_its_checksum_is_deleted_not_quarantined(self) -> None:
        status, _r, body = self.put_clip(digest="0" * 64)
        self.assertEqual((status, body["code"]), (400, "checksum_mismatch"))
        self.assertEqual(files(self.media / ".staging", "*"), [])
        self.assertEqual(self.quarantined(), [])
        self.assertIsNone(self.node.state.get(CLIP))

    def test_a_window_far_from_the_media_duration_is_refused(self) -> None:
        status, _r, body = self.put_clip(end="2026-11-13T12:01:00.000Z")
        self.assertEqual((status, body["code"]), (400, "invalid_media"))
        self.assertTrue(self.quarantined())

    def test_a_restart_reconciles_clips_like_segments(self) -> None:
        from picket_storage import recovery
        self.put_clip()
        orphan = self.media / "clips/cam01/2026/11/13" / "99999999-2222-4333-8444-555555555555.mp4"
        orphan.write_bytes(b"no sidecar")
        report = recovery.reconcile(self.media, self.node.config.instance_id)
        self.assertEqual([p.name for p in report.valid], [f"{CLIP}.mp4"])
        self.assertFalse(orphan.exists())
        self.assertTrue(self.quarantined())
        self.assertEqual(self.node.service.index.rebuild(self.media, self.node.config.instance_id), 1)

    def test_only_the_vision_role_may_upload(self) -> None:
        self.assertEqual(self.put_clip(client="hub")[0], 401)
        self.assertEqual(self.put_clip(client=None)[0], 401)
        self.assertEqual(files(self.media / "clips", "*"), [])

    def test_bad_parameters_are_refused_before_anything_is_written(self) -> None:
        cases = [
            (dict(camera="nope"), "unknown_camera"),
            (dict(clip="not-a-uuid"), "invalid_identifier"),
            (dict(start=END, end=START), "invalid_window"),
            (dict(digest="ABC"), "invalid_checksum"),
        ]
        for arguments, code in cases:
            with self.subTest(code=code):
                status, _r, body = self.put_clip(**arguments)
                self.assertEqual((status, body["code"]), (400, code))
        self.assertIsNone(self.node.state.get(CLIP))
        self.assertEqual(files(self.media, "*.mp4"), [])

    def test_clip_profile_is_recorded_from_the_uploaded_media(self) -> None:
        status, _r, _body = self.put_clip(profile="sub")
        self.assertEqual(status, 201)
        mp4 = self.media / "clips/cam01/2026/11/13" / f"{CLIP}.mp4"
        sidecar = json.loads(mp4.with_suffix(".json").read_text())
        self.assertEqual(sidecar["source"]["profile"], "sub")

    def test_unknown_clip_profile_is_refused_before_writing(self) -> None:
        status, _r, body = self.put_clip(profile="secondary")
        self.assertEqual((status, body["code"]), (400, "invalid_profile"))
        self.assertIsNone(self.node.state.get(CLIP))
        self.assertEqual(files(self.media, "*.mp4"), [])

    def test_an_empty_body_is_refused(self) -> None:
        self.assertEqual(self.put_clip(b"", digest=hashlib.sha256(b"").hexdigest())[0], 400)


def media_init(case: IngestCase) -> int:
    path = case.node.base / "init.mp4"
    path.write_bytes(case.video)
    return media.init_length(path)


class Segments(IngestCase):
    def test_sub_and_legacy_secondary_profiles_publish_as_sub(self) -> None:
        for profile in ("sub", "secondary"):
            segment, (status, _response, body) = self.put_segment(profile=profile)
            self.assertEqual(status, 201)
            media_path = self.media / "continuous/cam01/2026/11/13" / f"{segment}.mp4"
            sidecar = json.loads(media_path.with_suffix(".json").read_text())
            self.assertEqual(sidecar["source"]["profile"], "sub")
            self.assertEqual(body["origin"], "fallback")

    def test_a_fallback_segment_is_published_as_continuous_with_its_source(self) -> None:
        segment, (status, _r, body) = self.put_segment()
        self.assertEqual(status, 201)
        self.assertEqual((body["media_id"], body["kind"], body["origin"]), (segment, "continuous", "fallback"))
        mp4 = self.media / "continuous/cam01/2026/11/13" / f"{segment}.mp4"
        sidecar = json.loads(mp4.with_suffix(".json").read_text())
        self.assertEqual(sidecar["segment_id"], segment)
        self.assertEqual(sidecar["source"], {"node_id": "vision-01", "profile": "main", "origin": "fallback"})
        coverage = self.node.call(
            "GET", "/v1/coverage?camera=cam01&from=2026-11-13T11:00:00Z&to=2026-11-13T13:00:00Z", "hub")[2]
        indexed = self.node.service.index.db.execute(
            "SELECT duration_ms FROM segments WHERE segment_id=?", (segment,)).fetchone()[0]
        self.assertEqual(coverage["intervals"], [{
            "start_utc": START, "end_utc": END, "state": "recorded", "media_ids": [segment],
            "segments": [{"media_id": segment, "start_utc": START, "duration_ms": indexed, "audio_complete": None}],
            "origin": "fallback", "source_node_id": "vision-01"}])
        change = self.node.call("GET", "/v1/changes", "hub")[2]["changes"][-1]
        self.assertEqual((change["kind"], change["media_id"]), ("continuous", segment))

    def test_the_index_rebuild_keeps_the_origin(self) -> None:
        segment, _ = self.put_segment()
        self.node.service.index.rebuild(self.media, self.node.config.instance_id)
        coverage = self.node.service.index.coverage_detail(
            "cam01", *[__import__("picket_storage.timeutil", fromlist=["x"]).parse_utc(t) for t in
                       ("2026-11-13T11:00:00Z", "2026-11-13T13:00:00Z")])
        self.assertEqual((coverage[0]["origin"], coverage[0]["source_node_id"]), ("fallback", "vision-01"))

    def test_repeat_conflict_and_restart_follow_the_clip_rules(self) -> None:
        segment, (_s, _r, first) = self.put_segment()
        again = self.put_segment(segment=segment)[1]
        self.assertEqual((again[0], again[2]), (200, first))
        self.assertEqual(self.put_segment(self.video + b"\0", segment=segment, init=media_init(self))[1][0], 409)
        self.node.state.close()
        reopened = StateDb(self.node.state_dir / "state.sqlite3")
        self.addCleanup(reopened.close)
        self.node.context.state = reopened
        self.assertEqual(self.put_segment(segment=segment)[1][0], 200)
        self.assertEqual(self.put_segment(self.video + b"\0", segment=segment, init=media_init(self))[1][0], 409)

    def test_a_wrong_initialization_length_is_quarantined_and_refused(self) -> None:
        segment, (status, _r, body) = self.put_segment(init=media_init(self) + 1)
        self.assertEqual((status, body["code"]), (400, "invalid_media"))
        self.assertTrue(self.quarantined())
        self.assertIsNone(self.node.state.get(segment))

    def test_a_segment_id_must_be_a_uuid_v7(self) -> None:
        _s, (status, _r, body) = self.put_segment(segment=CLIP)
        self.assertEqual((status, body["code"]), (400, "invalid_identifier"))

    def test_corrupt_segment_media_is_quarantined(self) -> None:
        _s, (status, _r, body) = self.put_segment(b"garbage" * 50, init=0)
        self.assertEqual((status, body["code"]), (400, "invalid_media"))
        self.assertTrue(self.quarantined())
        self.assertEqual(files(self.media / "continuous", "*"), [])

    def test_only_the_vision_role_may_upload_segments(self) -> None:
        self.assertEqual(self.put_segment(client="hub")[1][0], 401)


if __name__ == "__main__":
    unittest.main()
