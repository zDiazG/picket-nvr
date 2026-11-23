"""M1.11 acceptance: a stopped recorder and an exhausted reserve each send one alert,
a bounded repeat and one recovery notice, with no hub present; a failing channel is
shown in the state and does not stop the others.

The ntfy channel posts to a loopback HTTP server. The desktop channel runs a test
executable that records its arguments, so no desktop notification is shown.
"""

from __future__ import annotations

import io
import json
import os
import shutil
import stat
import sys
import tempfile
import threading
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from harness import synthetic  # noqa: E402
from watchpost_storage import alerts  # noqa: E402
from watchpost_storage.index import Index  # noqa: E402
from watchpost_storage.publish import publish_segment  # noqa: E402

NOW = datetime(2026, 11, 13, 12, 0, 0, tzinfo=timezone.utc)
STOP = alerts.Condition("recorder-stopped:cam01", "Recorder for cam01 has published nothing recently.")


class Recorder:
    """A channel that remembers what it was asked to send."""
    name = "memory"

    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []

    def send(self, title: str, message: str) -> None:
        self.sent.append((title, message))


class Failing:
    name = "broken"

    def send(self, title: str, message: str) -> None:
        raise RuntimeError("connection refused")


class StateMachine(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state_path = Path(self.tmp.name) / "alerts.json"

    def test_open_once_then_no_duplicate(self) -> None:
        state = alerts.AlertState(self.state_path)
        first = alerts.evaluate(state, [STOP], NOW)
        second = alerts.evaluate(state, [STOP], NOW + timedelta(minutes=5))
        self.assertEqual([e.kind for e in first], ["open"])
        self.assertEqual(second, [])

    def test_repeat_is_bounded(self) -> None:
        state = alerts.AlertState(self.state_path)
        alerts.evaluate(state, [STOP], NOW)
        before = alerts.evaluate(state, [STOP], NOW + timedelta(hours=5))
        at = alerts.evaluate(state, [STOP], NOW + timedelta(hours=6))
        self.assertEqual(before, [])
        self.assertEqual([e.kind for e in at], ["repeat"])

    def test_recovery_is_sent_once(self) -> None:
        state = alerts.AlertState(self.state_path)
        alerts.evaluate(state, [STOP], NOW)
        recovered = alerts.evaluate(state, [], NOW + timedelta(minutes=10))
        again = alerts.evaluate(state, [], NOW + timedelta(minutes=20))
        self.assertEqual([e.kind for e in recovered], ["recovered"])
        self.assertEqual(again, [])

    def test_open_conditions_survive_a_restart(self) -> None:
        first = alerts.AlertState(self.state_path)
        alerts.evaluate(first, [STOP], NOW)
        first.save()
        reloaded = alerts.AlertState(self.state_path)
        self.assertEqual(alerts.evaluate(reloaded, [STOP], NOW + timedelta(minutes=1)), [])

    def test_failing_channel_does_not_stop_the_others(self) -> None:
        state = alerts.AlertState(self.state_path)
        good = Recorder()
        events = alerts.evaluate(state, [STOP], NOW)
        alerts.dispatch(events, [Failing(), good], state)
        self.assertEqual(len(good.sent), 1)
        self.assertFalse(state.data["channels"]["broken"]["ok"])
        self.assertIn("connection refused", state.data["channels"]["broken"]["last_error"])
        self.assertTrue(state.data["channels"]["memory"]["ok"])


class NtfyLoopback(unittest.TestCase):
    def setUp(self) -> None:
        self.received: list[dict] = []
        self.status = 200
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("Content-Length", 0))
                body = self.rfile.read(length).decode("utf-8")
                outer.received.append({"path": self.path, "title": self.headers.get("Title"),
                                       "auth": self.headers.get("Authorization"), "body": body})
                self.send_response(outer.status)
                self.end_headers()

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.shutdown)
        self.addCleanup(self.server.server_close)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def test_ntfy_posts_title_body_and_token(self) -> None:
        token = Path(self.tmp.name) / "token"
        token.write_text("s3cret-token\n", encoding="utf-8")
        channel = alerts.NtfyChannel(self.url, "watchpost-site", token)
        channel.send("Watchpost alert", "Recorder for cam01 has published nothing recently.")
        self.assertEqual(self.received[0]["path"], "/watchpost-site")
        self.assertEqual(self.received[0]["title"], "Watchpost alert")
        self.assertEqual(self.received[0]["auth"], "Bearer s3cret-token")
        self.assertIn("cam01", self.received[0]["body"])

    def test_ntfy_server_error_is_reported_not_hidden(self) -> None:
        self.status = 500
        channel = alerts.NtfyChannel(self.url, "watchpost-site")
        with self.assertRaises(RuntimeError):
            channel.send("t", "m")

    def test_plain_http_is_refused_except_for_loopback(self) -> None:
        with self.assertRaises(ValueError):
            alerts.NtfyChannel("http://ntfy.example.com", "topic")


class DesktopChannel(unittest.TestCase):
    def test_desktop_channel_passes_title_and_message(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            record = Path(tmp) / "args.json"
            fake = Path(tmp) / "notify-send"
            fake.write_text(f"#!/bin/sh\nprintf '%s\\n' \"$@\" > '{record}'\n", encoding="utf-8")
            fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
            alerts.DesktopChannel(str(fake)).send("Watchpost alert", "Free space is under the reserve.")
            lines = record.read_text(encoding="utf-8").splitlines()
            self.assertIn("Watchpost alert", lines)
            self.assertIn("Free space is under the reserve.", lines)

    def test_missing_desktop_service_is_a_reported_failure(self) -> None:
        with self.assertRaises(RuntimeError):
            alerts.DesktopChannel("").send("t", "m")


class StorageConditions(unittest.TestCase):
    def test_stopped_recorder_is_detected_after_three_segments(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            conditions = alerts.storage_conditions(Path(tmp), 0, 300, ["cam01"], NOW,
                                                   {"cam01": NOW - timedelta(seconds=901)})
            self.assertEqual([c.key for c in conditions], ["recorder-stopped:cam01"])
            fresh = alerts.storage_conditions(Path(tmp), 0, 300, ["cam01"], NOW,
                                              {"cam01": NOW - timedelta(seconds=600)})
            self.assertEqual(fresh, [])

    def test_exhausted_reserve_is_detected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            conditions = alerts.storage_conditions(Path(tmp), 10 ** 15, 300, [], NOW, {})
            self.assertEqual([c.key for c in conditions], ["reserve-exhausted"])


class CommandEndToEnd(unittest.TestCase):
    """The check command, run as the node runs it, with real published segments and the
    desktop channel pointed at a recording executable."""

    def setUp(self) -> None:
        synthetic.require_ffmpeg(self)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.root = self.base / "root"
        self.root.mkdir()
        source = synthetic.make_fragmented_mp4(self.base / "src.mp4", seconds=2.0)
        start = NOW - timedelta(seconds=30)
        staging = self.root / ".staging" / "cam01"
        staging.mkdir(parents=True)
        staged = staging / "s0.mp4"
        shutil.copyfile(source, staged)
        publish_segment(root=self.root, staged=staged, camera_id="cam01",
                        instance_id="3f6c0e0a-7c1e-4a55-9a43-1c2c9d8a5b10", node_id="storage-node",
                        start_utc=start, end_utc=start + timedelta(seconds=2))
        self.index = self.base / "index.sqlite3"
        index = Index(self.index)
        index.rebuild(self.root, "3f6c0e0a-7c1e-4a55-9a43-1c2c9d8a5b10")
        index.close()
        self.record = self.base / "notify.args"
        fake = self.base / "notify-send"
        fake.write_text(f"#!/bin/sh\nprintf '%s\\n' \"$@\" >> '{self.record}'\necho ---- >> '{self.record}'\n",
                        encoding="utf-8")
        fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
        self.fake = fake
        self.state = self.base / "alerts.json"

    def run_check(self, when: datetime) -> str:
        out = io.StringIO()
        argv = ["--root", str(self.root), "--state", str(self.state), "--index", str(self.index),
                "--cameras", "cam01", "--segment-seconds", "300", "--reserve-bytes", "0",
                "--now", when.isoformat()]
        old_path = os.environ.get("PATH", "")
        os.environ["PATH"] = str(self.base) + os.pathsep + old_path
        try:
            with redirect_stdout(out):
                alerts.main(argv + ["--desktop"])
        finally:
            os.environ["PATH"] = old_path
        return out.getvalue().strip()

    def test_one_alert_and_one_bounded_repeat(self) -> None:
        self.assertIn("events=0", self.run_check(NOW))                          # fresh recording: nothing
        self.assertIn("events=1", self.run_check(NOW + timedelta(minutes=20)))  # stopped: one alert
        self.assertIn("events=0", self.run_check(NOW + timedelta(minutes=40)))  # no duplicate
        self.assertIn("events=1", self.run_check(NOW + timedelta(hours=7)))     # bounded repeat
        sent = self.record.read_text(encoding="utf-8")
        self.assertEqual(sent.count("----"), 2, "the open alert and its one repeat were sent")

    def test_recovered_notice_is_sent_once_when_the_recorder_returns(self) -> None:
        self.run_check(NOW + timedelta(minutes=20))
        self.assertIn("events=1", self._recover())
        self.assertIn("events=0", self.run_check(NOW + timedelta(minutes=22)))
        self.assertIn("Watchpost recovered", self.record.read_text(encoding="utf-8"))

    def _recover(self) -> str:
        # A newer published segment makes the recorder fresh again.
        index = Index(self.index)
        index.db.execute("UPDATE segments SET end_utc=?", ((NOW + timedelta(minutes=21)).strftime("%Y-%m-%dT%H:%M:%S.000Z"),))
        index.db.commit()
        index.close()
        return self.run_check(NOW + timedelta(minutes=21))


if __name__ == "__main__":
    unittest.main()
