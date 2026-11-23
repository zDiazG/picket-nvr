"""Tests for the test harnesses themselves: the fake camera's fault modes and the
synthetic fragmented MP4 source. A later test trusts these, so each fault mode is
checked against a real TCP client."""

from __future__ import annotations

import os
import socket
import tempfile
import time
import unittest
from pathlib import Path

from harness import synthetic
from harness.fake_camera import Faults, FakeCamera, probe_port


class RtspClient:
    """Minimal request and response reader for the fake camera."""

    def __init__(self, port: int) -> None:
        self.sock = socket.create_connection(("127.0.0.1", port), timeout=5)
        self.reader = self.sock.makefile("rb")
        self.cseq = 0

    def close(self) -> None:
        self.reader.close()
        self.sock.close()

    def send(self, method: str, url: str, extra: dict[str, str] | None = None):
        self.cseq += 1
        lines = [f"{method} {url} RTSP/1.0", f"CSeq: {self.cseq}"]
        lines += [f"{k}: {v}" for k, v in (extra or {}).items()]
        self.sock.sendall(("\r\n".join(lines) + "\r\n\r\n").encode("ascii"))
        status = self.reader.readline().decode("ascii").split()
        code = int(status[1])
        headers: dict[str, str] = {}
        while True:
            raw = self.reader.readline().decode("ascii").rstrip("\r\n")
            if not raw:
                break
            name, _, value = raw.partition(":")
            headers[name.strip().lower()] = value.strip()
        body = b""
        if "content-length" in headers:
            body = self.reader.read(int(headers["content-length"]))
        return code, headers, body


class FakeCameraModes(unittest.TestCase):
    def tearDown(self) -> None:
        for camera in getattr(self, "_cameras", []):
            camera.close()

    def camera(self, faults: Faults | None = None) -> FakeCamera:
        camera = FakeCamera(faults)
        self._cameras = getattr(self, "_cameras", []) + [camera]
        return camera

    def test_ok_mode_answers_options_and_describe(self) -> None:
        camera = self.camera()
        client = RtspClient(camera.port)
        code, headers, _ = client.send("OPTIONS", camera.url)
        self.assertEqual(code, 200)
        self.assertIn("DESCRIBE", headers["public"])
        code, headers, body = client.send("DESCRIBE", camera.url, {"Accept": "application/sdp"})
        self.assertEqual(code, 200)
        self.assertEqual(headers["content-type"], "application/sdp")
        self.assertIn(b"H264", body)
        self.assertEqual(int(headers["content-length"]), len(body))
        client.close()
        self.assertEqual(camera.connections, 1)
        self.assertEqual(camera.requests, 2)

    def test_auth_failure_refuses_every_request(self) -> None:
        camera = self.camera(Faults(mode="auth_failure"))
        client = RtspClient(camera.port)
        code, headers, _ = client.send("DESCRIBE", camera.url)
        self.assertEqual(code, 401)
        self.assertIn("www-authenticate", headers)
        client.close()

    def test_offline_mode_refuses_connections(self) -> None:
        camera = self.camera(Faults(mode="offline"))
        self.assertFalse(probe_port(camera.port))
        with self.assertRaises(OSError):
            socket.create_connection(("127.0.0.1", camera.port), timeout=1)

    def test_slow_mode_delays_each_response(self) -> None:
        camera = self.camera(Faults(mode="slow", delay=0.3))
        client = RtspClient(camera.port)
        started = time.monotonic()
        code, _, _ = client.send("OPTIONS", camera.url)
        elapsed = time.monotonic() - started
        self.assertEqual(code, 200)
        self.assertGreaterEqual(elapsed, 0.3)
        client.close()

    def test_session_limit_refuses_the_extra_play(self) -> None:
        camera = self.camera(Faults(mode="session_limit", session_limit=1))
        first = RtspClient(camera.port)
        second = RtspClient(camera.port)
        code, headers, _ = first.send("PLAY", camera.url)
        self.assertEqual(code, 200)
        self.assertEqual(camera.active_sessions, 1)
        code, _, _ = second.send("PLAY", camera.url)
        self.assertEqual(code, 453)
        self.assertEqual(camera.active_sessions, 1)
        first.close()
        deadline = time.monotonic() + 5
        while camera.active_sessions and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertEqual(camera.active_sessions, 0)
        code, _, _ = second.send("PLAY", camera.url)
        self.assertEqual(code, 200)
        second.close()

    def test_missing_operation_answers_not_implemented(self) -> None:
        camera = self.camera(Faults(mode="missing", missing=frozenset({"GET_PARAMETER"})))
        client = RtspClient(camera.port)
        code, _, _ = client.send("GET_PARAMETER", camera.url)
        self.assertEqual(code, 501)
        code, _, _ = client.send("OPTIONS", camera.url)
        self.assertEqual(code, 200)
        client.close()

    def test_unknown_mode_and_method_are_rejected(self) -> None:
        with self.assertRaises(ValueError):
            Faults(mode="on-fire")
        with self.assertRaises(ValueError):
            Faults(missing=frozenset({"REBOOT"}))


class SyntheticSource(unittest.TestCase):
    def test_fragmented_mp4_has_expected_duration_and_codec(self) -> None:
        synthetic.require_ffmpeg(self)
        with tempfile.TemporaryDirectory() as tmp:
            target = synthetic.make_fragmented_mp4(Path(tmp) / "clip.mp4", seconds=3.0)
            info = synthetic.probe(target)
        self.assertAlmostEqual(info["duration"], 3.0, delta=0.2)
        self.assertIn(("video", "h264"), info["streams"])

    def test_file_is_fragmented_with_an_initialization_part(self) -> None:
        synthetic.require_ffmpeg(self)
        with tempfile.TemporaryDirectory() as tmp:
            target = synthetic.make_fragmented_mp4(Path(tmp) / "clip.mp4", seconds=3.0)
            data = target.read_bytes()
        boxes = synthetic.box_offsets(data, (b"moov", b"moof", b"mdat"))
        self.assertEqual(len(boxes[b"moov"]), 1)
        self.assertGreaterEqual(len(boxes[b"moof"]), 3, "one fragment per keyframe, one keyframe per second")
        self.assertLess(boxes[b"moov"][0], boxes[b"moof"][0], "the initialization part comes first")


if __name__ == "__main__":
    unittest.main()
