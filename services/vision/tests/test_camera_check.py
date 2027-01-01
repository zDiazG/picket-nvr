"""A camera whose RTSP port accepts connections and answers nothing."""

from __future__ import annotations

import socket
import sys
import tempfile
import threading
import time
import unittest
from datetime import timedelta
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from harness import synthetic  # noqa: E402
from harness.fake_uploader import FakeUploader  # noqa: E402
from picket_vision import camera_check, capture, config, service  # noqa: E402
from test_service import configuration, wait_for  # noqa: E402


class Port:
    """A listening port that gives ``answer``, or nothing when it is None, and counts connections."""

    def __init__(self, answer: bytes | None) -> None:
        self.answer, self.opened, self.open_now, self.requests = answer, 0, 0, []
        self.server = socket.create_server(("127.0.0.1", 0))
        self.port = self.server.getsockname()[1]
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self) -> None:
        while True:
            try:
                connection, _ = self.server.accept()
            except OSError:
                return
            self.opened += 1
            self.open_now += 1
            threading.Thread(target=self._serve, args=(connection,), daemon=True).start()

    def _serve(self, connection: socket.socket) -> None:
        with connection:
            try:
                while data := connection.recv(4096):
                    self.requests.append(data)
                    if self.answer:
                        connection.sendall(self.answer)
            except OSError:
                pass
        self.open_now -= 1

    def close(self) -> None:
        self.server.close()


class Answers(unittest.TestCase):
    def port(self, answer: bytes | None) -> Port:
        port = Port(answer)
        self.addCleanup(port.close)
        return port

    def test_any_rtsp_answer_counts_and_no_login_is_sent(self) -> None:
        for status in (b"200 OK", b"401 Unauthorized"):
            port = self.port(b"RTSP/1.0 " + status + b"\r\nCSeq: 1\r\n\r\n")
            self.assertTrue(camera_check.answers("127.0.0.1", port.port, "/onvif2", 5))
            self.assertTrue(port.requests[0].startswith(b"OPTIONS rtsp://127.0.0.1:"))
            self.assertNotIn(b"@", port.requests[0])
            self.assertNotIn(b"Authorization", port.requests[0])

    def test_silence_is_no_answer_and_the_connection_is_closed(self) -> None:
        port = self.port(None)
        began = time.monotonic()
        self.assertFalse(camera_check.answers("127.0.0.1", port.port, timeout=0.5))
        self.assertLess(time.monotonic() - began, 3)
        self.assertTrue(wait_for(lambda: port.opened == 1 and port.open_now == 0, 5))

    def test_another_protocol_and_a_closed_port_are_no_answer(self) -> None:
        port = self.port(b"HTTP/1.1 200 OK\r\n\r\n")
        self.assertFalse(camera_check.answers("127.0.0.1", port.port, timeout=1))
        port.close()
        with socket.create_server(("127.0.0.1", 0)) as free:
            closed = free.getsockname()[1]
        self.assertFalse(camera_check.answers("127.0.0.1", closed, timeout=1))


class SilentCamera(unittest.TestCase):
    def setUp(self) -> None:
        synthetic.require_ffmpeg(self)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.source = synthetic.make_camera_like_source(self.base / "src.mkv", seconds=6, fps=10)
        for name, value in (("SILENT_RETRY_START_S", 0.1), ("SILENT_RETRY_MAX_S", 0.2)):
            patcher = mock.patch.object(capture, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_no_stream_is_opened_until_the_camera_answers(self) -> None:
        answer = {"value": False, "asked": 0}

        def ask() -> bool:
            answer["asked"] += 1
            return answer["value"]

        cam = capture.CameraCapture("cam01", f"file:{self.source}",
                                    capture.CaptureSettings(segment_seconds=1, decode=False),
                                    self.base / "segments", camera_answers=ask)
        self.addCleanup(cam.stop)
        with mock.patch.object(capture.subprocess, "Popen", wraps=capture.subprocess.Popen) as started, \
                self.assertLogs("picket_vision.capture", "WARNING") as logs:
            cam.start()
            self.assertTrue(wait_for(lambda: answer["asked"] >= 4))
            self.assertEqual(cam.health()["state"], "silent")
            self.assertEqual(cam.health()["restarts"], 0)
            started.assert_not_called()
            answer["value"] = True
            self.assertTrue(wait_for(lambda: cam.health()["segments"] >= 1))
        self.assertEqual([line for line in logs.output if "gives no answer" in line].__len__(), 1)
        self.assertTrue(any("answers again" in line for line in logs.output))

    def test_the_service_asks_the_configured_camera_when_the_restreamer_reads_it(self) -> None:
        loaded = config.parse(configuration(self.base))
        svc = service.Service(loaded, self.base / "state", uploader=FakeUploader())
        self.assertIsNone(svc._camera_check(loaded.cameras[0]), "no restreamer runs")
        svc.restreamer = mock.Mock()
        with mock.patch.object(service.camera_check, "answers", return_value=True) as asked:
            self.assertTrue(svc._camera_check(loaded.cameras[0])())
        asked.assert_called_once_with("192.0.2.21", 554, "/onvif1")

    def test_the_fallback_waits_in_its_mode_reports_it_and_then_records(self) -> None:
        data = configuration(self.base, fallback_after=10)
        data["camera"][0].update(fallback_only=True, profile="sub")
        loaded = config.parse(data)
        answer = {"value": False}
        uploader = FakeUploader()
        uploader.online = False
        svc = service.Service(loaded, self.base / "state", uploader=uploader, segment_seconds=1,
                              source_for=lambda _camera: f"file:{self.source}")
        svc.prepare()
        self.addCleanup(svc.shutdown)
        with mock.patch.object(svc, "_camera_check", lambda _camera: lambda: answer["value"]):
            now = svc.clock()
            svc.manager.down_since = now - timedelta(seconds=11)
            svc._sync_fallback_captures(now)
            first = svc.captures["cam01"]
            self.assertTrue(wait_for(lambda: first.health()["state"] == "silent"))
            svc.fallback_audio_state["cam01"] = "video_only"
            svc._sync_fallback_captures(now + timedelta(hours=2))
            self.assertIs(svc.captures["cam01"], first, "the sound switch would start a new capture")
            self.assertEqual(svc._fallback_status(loaded.cameras[0], now)["state"], "refused")
            self.assertIn("camera-silent:cam01", [item.key for item in svc.conditions(now)])
            answer["value"] = True
            self.assertTrue(wait_for(lambda: first.health()["segments"] >= 1))
            self.assertNotIn("camera-silent:cam01", [item.key for item in svc.conditions(now)])


if __name__ == "__main__":
    unittest.main()
