"""The uploader: the fake's behavior, and the HTTPS client against a stub, plain and mutual TLS."""

from __future__ import annotations

import hashlib
import http.client
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from harness import storage_stub  # noqa: E402
from harness.fake_uploader import FakeUploader  # noqa: E402
from picket_vision import uploader  # noqa: E402

SEGMENT_ID = "01930000-0000-7000-8000-000000000001"
CLIP_ID = "01930000-0000-7000-8000-000000000002"
START, END = "2026-01-01T10:00:00.000Z", "2026-01-01T10:00:10.000Z"


class Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.file = self.dir / "a.mp4"
        self.file.write_bytes(b"x" * 5000)

    def meta(self, **extra) -> dict:
        data = self.file.read_bytes()
        base = {"segment_id": SEGMENT_ID, "clip_id": CLIP_ID, "camera_id": "cam01", "producer_id": storage_stub.STORAGE_ID,
                "start_utc": START, "end_utc": END, "profile": "main", "init_byte_length": 100,
                "source": {"profile": "main"},
                "sha256": hashlib.sha256(data).hexdigest(), "byte_length": len(data)}
        base.update(extra)
        return base


class Fake(Base):
    def test_idempotent_by_id_and_checksum_and_conflict_by_other_checksum(self) -> None:
        fake = FakeUploader()
        first = fake.put_segment(self.file, self.meta())
        again = fake.put_segment(self.file, self.meta())
        self.assertFalse(first.already_present)
        self.assertTrue(again.already_present)
        self.file.write_bytes(b"y" * 10)
        with self.assertRaises(uploader.UploadRejected):
            fake.put_segment(self.file, self.meta())

    def test_a_missing_spool_file_is_not_an_outage(self) -> None:
        fake = FakeUploader()
        metadata = self.meta()
        self.file.unlink()
        with self.assertRaises(uploader.SpoolFileMissing):
            fake.put_segment(self.file, metadata)
        self.assertTrue(fake.ping(), "the link is fine; only the file is gone")

    def test_outage_and_lost_answers(self) -> None:
        fake = FakeUploader()
        fake.online = False
        with self.assertRaises(uploader.UploadError):
            fake.put_clip(self.file, self.meta())
        self.assertFalse(fake.ping())
        fake.online = True
        fake.lose_answer_next = 1
        with self.assertRaises(uploader.UploadError):
            fake.put_clip(self.file, self.meta())
        self.assertIn(CLIP_ID, fake.store)
        self.assertTrue(fake.put_clip(self.file, self.meta()).already_present)


class PlainHttp(Base):
    def setUp(self) -> None:
        super().setUp()
        self.state = storage_stub.State()
        self.server = storage_stub.make_server(self.state)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        port = self.server.server_address[1]
        self.client = uploader.HttpsUploader(
            f"https://127.0.0.1:{port}", storage_stub.STORAGE_NODE, timeout=5,
            connection_factory=lambda host, p, timeout: http.client.HTTPConnection(host, p, timeout=timeout))

    def test_segment_request_follows_the_openapi(self) -> None:
        receipt = self.client.put_segment(self.file, self.meta())
        self.assertEqual((receipt.media_id, receipt.byte_length, receipt.already_present), (SEGMENT_ID, 5000, False))
        request = self.state.requests[0]
        self.assertEqual(request["path"], f"/v1/segments/{SEGMENT_ID}")
        self.assertEqual(request["query"], {"camera": "cam01", "start_utc": START, "end_utc": END,
                                            "profile": "main", "init_byte_length": "100"})
        self.assertEqual(request["sha"], self.meta()["sha256"])
        self.assertEqual(request["digest"], request["sha"])

    def test_clip_request_and_idempotent_repeat(self) -> None:
        self.assertFalse(self.client.put_clip(self.file, self.meta()).already_present)
        self.assertTrue(self.client.put_clip(self.file, self.meta()).already_present)
        self.assertEqual(self.state.requests[0]["query"]["producer_id"], storage_stub.STORAGE_ID)
        self.assertEqual(self.state.requests[0]["query"]["profile"], "main")
        self.assertEqual(len(self.state.items), 1)

    def test_clip_request_sends_the_actual_source_profile(self) -> None:
        self.client.put_clip(self.file, self.meta(source={"profile": "sub"}))
        self.assertEqual(self.state.requests[0]["query"]["profile"], "sub")

    def test_sub_segment_keeps_its_profile_in_metadata_but_uses_the_legacy_wire_name(self) -> None:
        metadata = self.meta(profile="sub")
        self.client.put_segment(self.file, metadata)
        self.assertEqual(metadata["profile"], "sub")
        self.assertEqual(self.state.requests[0]["query"]["profile"], "secondary")

    def test_status_mapping(self) -> None:
        for status, expected in ((409, uploader.UploadRejected), (400, uploader.UploadRejected),
                                 (413, uploader.UploadRejected), (401, uploader.UploadError),
                                 (503, uploader.UploadError)):
            self.state.force_status = status
            with self.subTest(status), self.assertRaises(expected) as caught:
                self.client.put_segment(self.file, self.meta())
            self.assertEqual(isinstance(caught.exception, uploader.UploadRejected), status in (400, 409, 413))

    def test_unknown_camera_is_transient_but_other_400s_are_not(self) -> None:
        self.state.force_status = 400
        self.state.force_body = {"code": "unknown_camera", "message": "x", "request_id": "r"}
        with self.assertRaises(uploader.UploadError) as caught:
            self.client.put_segment(self.file, self.meta())
        self.assertNotIsInstance(caught.exception, uploader.UploadRejected)
        for body in ({"code": "checksum_mismatch"}, {}, None):
            self.state.force_body = body
            with self.subTest(body), self.assertRaises(uploader.UploadRejected):
                self.client.put_segment(self.file, self.meta())

    def test_activity_report_follows_the_openapi(self) -> None:
        window = {"window_id": CLIP_ID, "revision": 2, "kind": "motion", "start_utc": START, "end_utc": END}
        receipt = self.client.post_activity(SEGMENT_ID, "cam01", [window])
        self.assertEqual((receipt.report_id, receipt.applied, receipt.ignored), (SEGMENT_ID, 1, 0))
        request = self.state.requests[0]
        self.assertEqual((request["method"], request["path"], request["content_type"]),
                         ("POST", "/v1/activity", "application/json"))
        self.assertEqual(request["body"], {"report_id": SEGMENT_ID, "camera_id": "cam01", "windows": [window]})

    def test_activity_status_mapping(self) -> None:
        window = {"window_id": CLIP_ID, "revision": 1, "kind": "event", "start_utc": START, "end_utc": END}
        cases = ((400, {"code": "bad_request"}, uploader.UploadRejected), (404, None, uploader.UploadError),
                 (400, {"code": "unknown_camera"}, uploader.UploadError), (401, None, uploader.UploadError),
                 (503, None, uploader.UploadError))
        for status, body, expected in cases:
            self.state.force_status, self.state.force_body = status, body
            with self.subTest(status=status, body=body), self.assertRaises(expected) as caught:
                self.client.post_activity(SEGMENT_ID, "cam01", [window])
            self.assertEqual(isinstance(caught.exception, uploader.UploadRejected), expected is uploader.UploadRejected)

    def test_a_lost_answer_is_transient_and_the_retry_is_safe(self) -> None:
        self.state.drop_answer = 1
        with self.assertRaises(uploader.UploadError):
            self.client.put_segment(self.file, self.meta())
        self.assertTrue(self.client.put_segment(self.file, self.meta()).already_present)

    def test_a_file_that_changed_since_its_metadata_is_refused_before_sending(self) -> None:
        self.file.write_bytes(b"short")
        with self.assertRaises(uploader.UploadRejected):
            self.client.put_segment(self.file, self.meta(byte_length=5000))
        self.assertEqual(self.state.requests, [])

    def test_a_missing_spool_file_is_reported_before_anything_is_sent(self) -> None:
        metadata = self.meta()
        self.file.unlink()
        with self.assertRaises(uploader.SpoolFileMissing):
            self.client.put_segment(self.file, metadata)
        self.assertEqual(self.state.requests, [])

    def test_a_file_removed_after_the_size_check_opens_no_connection(self) -> None:
        # _put checks the size and _request opens the file: a removal in between must not connect.
        self.file.unlink()
        with mock.patch.object(self.client, "_connect", side_effect=AssertionError("connected")):
            with self.assertRaises(uploader.SpoolFileMissing):
                self.client._request("PUT", "/v1/segments/x", {}, self.file)
        self.assertEqual(self.state.requests, [])

    def test_unreachable_storage_is_transient_and_ping_false(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        with self.assertRaises(uploader.UploadError):
            self.client.put_segment(self.file, self.meta())
        self.assertFalse(self.client.ping())

    def test_the_check_gives_up_long_before_an_upload_does(self) -> None:
        """Regression: a powered-off host held the service loop for 60 s per check."""
        asked = []

        def refuse(_host, _port, timeout):
            asked.append(timeout)
            return http.client.HTTPConnection("127.0.0.1", 9, timeout=1)
        client = uploader.HttpsUploader("https://127.0.0.1:9", storage_stub.STORAGE_NODE, connection_factory=refuse)
        self.assertFalse(client.ping())
        with self.assertRaises(uploader.UploadError):
            client.put_segment(self.file, self.meta())
        self.assertEqual(asked, [uploader.PING_TIMEOUT_S, 60.0])

    def test_the_url_must_be_https_without_a_path(self) -> None:
        for bad in ("http://x:1", "https://x:1/v1", "ftp://x"):
            with self.assertRaises(ValueError):
                uploader.HttpsUploader(bad, storage_stub.STORAGE_NODE)


class MutualTls(Base):
    def serve(self, server_node: str = storage_stub.STORAGE_NODE):
        storage_stub.require_openssl(self)
        self.pki = storage_stub.make_pki(self.dir / "pki", server_node)
        self.state = storage_stub.State()
        server = storage_stub.make_server(self.state, storage_stub.server_context(self.pki))
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server.server_address[1]

    def client(self, port: int, node: str = storage_stub.STORAGE_NODE, **extra) -> uploader.HttpsUploader:
        values = dict(certificate=self.pki["client.crt"], key=self.pki["client.key"], ca=self.pki["ca.crt"], timeout=5)
        values.update(extra)
        return uploader.HttpsUploader(f"https://127.0.0.1:{port}", node, **values)

    def test_upload_with_a_client_certificate(self) -> None:
        port = self.serve()
        client = self.client(port)
        self.assertTrue(client.ping())
        self.assertEqual(client.put_segment(self.file, self.meta()).media_id, SEGMENT_ID)
        self.assertEqual(len(self.state.items), 1)

    def test_without_a_client_certificate_the_server_refuses(self) -> None:
        port = self.serve()
        client = self.client(port, certificate=None, key=None)
        with self.assertRaises(uploader.UploadError):
            client.put_segment(self.file, self.meta())
        self.assertEqual(self.state.items, {})

    def test_a_server_with_another_node_is_refused_after_the_handshake(self) -> None:
        port = self.serve("storage-02")
        with self.assertRaises(uploader.UploadError):
            self.client(port).put_segment(self.file, self.meta())
        self.assertEqual(self.state.requests, [], "no body is sent to the wrong peer")

    def test_the_node_id_is_compared_exactly_not_as_a_substring(self) -> None:
        port = self.serve("storage-01-old")
        with self.assertRaises(uploader.UploadError):
            self.client(port).put_segment(self.file, self.meta())
        self.assertEqual(self.state.requests, [])

    def test_a_subject_only_certificate_is_not_enough(self) -> None:
        peer = {"subject": ((("commonName", "storage-01"),),), "subjectAltName": (("DNS", "storage-01"),)}
        self.assertFalse(uploader.identity_matches(peer, "storage-01"))
        peer["subjectAltName"] = (("URI", "urn:picket:node:storage:storage-01"),)
        self.assertTrue(uploader.identity_matches(peer, "storage-01"))
        self.assertFalse(uploader.identity_matches(peer, "storage-0"))
        self.assertFalse(uploader.identity_matches(peer, "orage-01"))

    def test_an_untrusted_ca_is_refused(self) -> None:
        port = self.serve()
        other = storage_stub.make_pki(self.dir / "other")
        with self.assertRaises(uploader.UploadError):
            self.client(port, ca=other["ca.crt"]).put_segment(self.file, self.meta())


if __name__ == "__main__":
    unittest.main()
