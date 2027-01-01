"""A camera whose RTSP port accepts connections and answers nothing."""

from __future__ import annotations

import socket
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from picket_storage import camera_check, config, recorder, service  # noqa: E402

INSTANCE = "3f6c0e0a-7c1e-4a55-9a43-1c2c9d8a5b10"


def wait_for(ready, seconds: float = 5.0) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if ready():
            return True
        time.sleep(0.02)
    return False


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
        self.assertTrue(wait_for(lambda: port.opened == 1 and port.open_now == 0))

    def test_another_protocol_and_a_closed_port_are_no_answer(self) -> None:
        port = self.port(b"HTTP/1.1 200 OK\r\n\r\n")
        self.assertFalse(camera_check.answers("127.0.0.1", port.port, timeout=1))
        port.close()
        with socket.create_server(("127.0.0.1", 0)) as free:
            closed = free.getsockname()[1]
        self.assertFalse(camera_check.answers("127.0.0.1", closed, timeout=1))


class SilentCamera(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.stop = threading.Event()

    def recorder(self, answers, children: list[str]) -> recorder.CameraRecorder:
        """A recorder whose children end with the given reasons; the last one also stops the run."""
        rec = recorder.CameraRecorder(root=self.root, camera_id="cam01", source_url="rtsp://127.0.0.1:9/cam01_sub",
                                      instance_id=INSTANCE, camera_answers=answers)
        script = iter(children)
        left = [len(children)]

        def child(_run_id, _listing, _halted):
            left[0] -= 1
            if not left[0]:
                self.stop.set()
            return 0, next(script)

        rec._run_child = mock.Mock(side_effect=child)
        return rec

    def test_no_stream_is_requested_until_the_camera_answers(self) -> None:
        replies = iter([False, False, False, True])
        waits: list[float] = []
        seen: list[str] = []

        def answers() -> bool:
            rec._run_child.assert_not_called()
            seen.append(rec.stats.last_error)
            return next(replies)

        rec = self.recorder(answers, ["exited"])
        with mock.patch.object(self.stop, "wait", side_effect=waits.append), \
                self.assertLogs("picket_storage.recorder", "WARNING") as logs:
            stats = rec.run(10**6, self.stop)
        self.assertEqual(waits, [5.0, 10.0, 20.0])
        self.assertEqual(seen, [""] + ["camera gave no answer"] * 3)
        rec._run_child.assert_called_once()
        self.assertEqual((stats.restarts, stats.last_error), (0, ""))
        self.assertEqual(len([line for line in logs.output if "gives no answer" in line]), 1)
        self.assertTrue(any("answers again" in line for line in logs.output))

    def test_the_wait_between_questions_is_capped(self) -> None:
        replies = iter([False] * 7 + [True])
        waits: list[float] = []
        rec = self.recorder(lambda: next(replies), ["exited"])
        with mock.patch.object(self.stop, "wait", side_effect=waits.append), self.assertLogs(level="WARNING"):
            rec.run(10**6, self.stop)
        self.assertEqual(waits[-2:], [60.0, 60.0])

    def test_a_stop_ends_the_wait_without_a_child(self) -> None:
        rec = self.recorder(lambda: False, ["exited"])
        with self.assertLogs(level="WARNING"):
            thread = threading.Thread(target=rec.run_supervised, args=(self.stop,), daemon=True)
            thread.start()
            self.assertTrue(wait_for(lambda: rec.stats.last_error == "camera gave no answer"))
            self.stop.set()
            thread.join(3)
        self.assertFalse(thread.is_alive())
        rec._run_child.assert_not_called()

    def test_every_start_asks_except_the_planned_change_to_sound(self) -> None:
        ask = mock.Mock(return_value=True)
        rec = self.recorder(ask, ["sound ready", "exited", "exited"])
        with mock.patch.object(self.stop, "wait"):
            rec.run(10**6, self.stop)
        self.assertEqual(rec._run_child.call_count, 3)
        self.assertEqual(ask.call_count, 2)

    def test_the_service_asks_the_configured_camera_when_the_restreamer_reads_it(self) -> None:
        loaded = config.load(ROOT / "tests/fixtures/contracts/restream-and-quarantine.toml")
        camera = loaded.cameras[0]
        svc = service.Service(loaded, self.root)
        self.assertIsNone(svc.camera_check(camera), "no restreamer runs")
        svc.restreamer = mock.Mock()
        with mock.patch.object(service.camera_check, "answers", return_value=True) as asked:
            self.assertTrue(svc.camera_check(camera)())
        asked.assert_called_once_with(camera.onvif.rsplit(":", 1)[0], 554, service.camera_stream_path(camera))
        svc.source_for = lambda _camera: "file:/x"
        self.assertIsNone(svc.camera_check(camera), "the source is not the restreamer")


if __name__ == "__main__":
    unittest.main()
