"""``GET /v1/cameras/{camera}/live`` (ADR-0029): the node copies the restreamer's fragmented MP4
to the hub over mutual TLS, bounded, for the hub role only. The restreamer is the fake of
harness.fake_restreamer; the bytes it serves stand in for the camera's video."""

from __future__ import annotations

import dataclasses
import http.client
import json
import os
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from harness import fake_restreamer, pki  # noqa: E402
from harness.node import NodeFixture  # noqa: E402
from test_restreamer_api import wait_for  # noqa: E402
from picket_storage import live_relay, restreamer  # noqa: E402

PAYLOAD = os.urandom(300_000)


class LiveRelay(unittest.TestCase):
    def setUp(self) -> None:
        self.node = NodeFixture(self, extra_routes=live_relay.register_live_routes)
        self.service = self.node.service
        base = self.node.base
        self.record = base / "record"
        self.creds = base / "creds"
        self.creds.mkdir()
        (self.creds / "camera-cam01").write_text("admin:pw\n")
        self.fake = fake_restreamer.make(base, self.record)
        self.camera = self.service.config.cameras[0]
        (self.record / f'stream-{restreamer.stream_name(dataclasses.replace(self.camera, profile="main"))}.mp4').write_bytes(PAYLOAD)
        (self.record / "stream-cam01_live_sd.mp4").write_bytes(PAYLOAD)
        self.restreamer = restreamer.Restreamer(
            binary=str(self.fake), state_dir=self.service.state_dir, cameras=[self.camera],
            credentials_dir=[self.creds], api_socket=self.service.restreamer_api_socket, stable_after=0.2)
        self.service.restreamer = self.restreamer
        self.restreamer.start()
        self.addCleanup(self.restreamer.stop)
        self.assertTrue(wait_for(lambda: self.restreamer.api_ready))
        self.path = f"/v1/cameras/{self.camera.id}/live"

    def calls(self) -> list[dict]:
        path = self.record / "api.jsonl"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def open(self, path: str | None = None, client: str = "hub"):
        """A raw connection, so a test can read a part of the stream and then leave."""
        context = pki.client_context(self.node.api.ca.certificate, self.node.api.clients[client])
        connection = http.client.HTTPSConnection("127.0.0.1", self.node.api.api.port, context=context, timeout=15)
        connection.request("GET", path or self.path)
        return connection, connection.getresponse()

    def set_limit(self, limit: int) -> None:
        self.node.context.config = dataclasses.replace(self.node.context.config, live_relays=limit)

    def test_the_hub_receives_the_streams_bytes_without_a_length(self) -> None:
        connection, response = self.open()
        try:
            self.assertEqual(response.status, 200)
            self.assertEqual(response.getheader("Content-Type"), "video/mp4")
            self.assertEqual(response.getheader("Cache-Control"), "no-store")
            self.assertIsNone(response.getheader("Content-Length"))
            self.assertEqual(response.getheader("Connection"), "close")
            self.assertEqual(response.read(), PAYLOAD)
        finally:
            connection.close()
        self.assertEqual([c["method"] for c in self.calls() if c["method"] == "GET"], ["GET"])
        self.assertEqual(self.calls()[0]["name"], "cam01_main")

    def test_sd_live_uses_its_shared_combined_profile(self) -> None:
        connection, response = self.open(self.path + "?profile=sd")
        try:
            self.assertEqual(response.status, 200)
            self.assertEqual(response.read(), PAYLOAD)
        finally:
            connection.close()
        self.assertEqual(self.calls()[0]["name"], "cam01_live_sd")

    def test_unknown_live_profile_is_refused_before_a_relay_slot_is_used(self) -> None:
        status, _headers, body = self.node.call("GET", self.path + "?profile=main", "hub")
        self.assertEqual((status, body["code"]), (400, "invalid_profile"))
        self.assertEqual(self.calls(), [])

    def test_only_the_hub_role_may_read_live(self) -> None:
        status, _headers, body = self.node.call("GET", self.path, "vision")
        self.assertEqual((status, body["code"]), (403, "forbidden"))
        status, _headers, body = self.node.call("GET", self.path, None)
        self.assertEqual((status, body["code"]), (401, "unauthorized"))
        self.assertEqual(self.calls(), [], "the restreamer was never asked")

    def test_an_unknown_camera_and_a_bad_identifier(self) -> None:
        status, _headers, body = self.node.call("GET", "/v1/cameras/nope/live", "hub")
        self.assertEqual((status, body["code"]), (404, "not_found"))
        status, _headers, body = self.node.call("GET", "/v1/cameras/NOPE/live", "hub")
        self.assertEqual((status, body["code"]), (400, "invalid_identifier"))

    def test_a_stream_the_restreamer_does_not_have_is_unavailable_and_frees_its_slot(self) -> None:
        self.set_limit(1)
        (self.record / "stream-cam01_main.mp4").unlink()
        for _ in range(3):   # a leaked slot would turn the second answer into live_busy
            status, headers, body = self.node.call("GET", self.path, "hub")
            self.assertEqual((status, body["code"]), (503, "live_unavailable"))
            self.assertEqual(headers.getheader("Retry-After"), "5")

    def test_a_stream_that_gives_no_data_is_unavailable_after_the_wait(self) -> None:
        (self.record / "stall-cam01_main").write_text("")
        with mock.patch.object(live_relay, "FIRST_BYTE_SECONDS", 1.0):
            began = time.monotonic()
            status, _headers, body = self.node.call("GET", self.path, "hub")
        self.assertEqual((status, body["code"]), (503, "live_unavailable"))
        self.assertLess(time.monotonic() - began, 10)
        self.set_limit(1)
        (self.record / "stall-cam01_main").unlink()
        connection, response = self.open()
        try:
            self.assertEqual(response.status, 200, "the stalled attempt left no slot taken")
        finally:
            connection.close()

    def test_the_relay_can_be_switched_off(self) -> None:
        self.set_limit(0)
        status, _headers, body = self.node.call("GET", self.path, "hub")
        self.assertEqual((status, body["code"]), (503, "live_disabled"))
        self.assertEqual(self.calls(), [])

    def test_a_node_without_a_restreamer_api_says_so(self) -> None:
        self.service.restreamer = None
        status, _headers, body = self.node.call("GET", self.path, "hub")
        self.assertEqual((status, body["code"]), (503, "live_disabled"))

    def test_a_dropped_control_socket_is_named_in_the_answer(self) -> None:
        self.service.restreamer.api_socket = None
        status, _headers, body = self.node.call("GET", self.path, "hub")
        self.assertEqual((status, body["code"]), (503, "live_disabled"))
        self.assertIn("control socket", body["message"])

    def test_slots_are_bounded_and_freed_when_the_hub_leaves(self) -> None:
        self.set_limit(1)
        self.service.live_slots = type(self.service.live_slots)(1)
        (self.record / "hold").write_text("")
        first, response = self.open()
        try:
            self.assertEqual(response.status, 200)
            self.assertTrue(response.read(1000))
            status, _headers, body = self.node.call("GET", self.path, "hub")
            self.assertEqual((status, body["code"]), (503, "live_busy"))
        finally:
            response.close()   # the hub goes away mid-stream; the response holds the socket too
            first.close()
        self.assertTrue(wait_for(lambda: any(c["method"] == "GONE" for c in self.calls())),
                        "the node must close its reader of the restreamer")
        (self.record / "hold").unlink()
        status, _headers, _body = self.node.call("GET", self.path, "hub")
        self.assertEqual(status, 200, "the slot came back")

    def test_a_stream_that_ends_ends_the_response(self) -> None:
        (self.record / "hold").write_text("")
        connection, response = self.open()
        try:
            self.assertEqual(response.status, 200)
            self.assertTrue(response.read(100))
            (self.record / "release").write_text("")   # the restreamer closes the stream
            rest = response.read()
            self.assertGreater(len(rest), 0)
        finally:
            connection.close()


if __name__ == "__main__":
    unittest.main()
