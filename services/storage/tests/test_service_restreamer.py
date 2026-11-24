"""The node service supervises the restreamer: start before the recorders, stop after
them, report its state and alert when it stays down."""

from __future__ import annotations

import json
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from harness import fake_restreamer, synthetic  # noqa: E402
from picket_storage import alerts  # noqa: E402
import test_service_m113 as base  # noqa: E402

INSTANCE, Recording = base.INSTANCE, base.Recording

NOW = datetime(2026, 5, 1, 12, 0, tzinfo=timezone.utc)


class Conditions(unittest.TestCase):
    def test_restreamer_down_longer_than_three_segments_alerts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            def names(down):
                return [c.key for c in alerts.storage_conditions(
                    Path(tmp), 0, 300, [], NOW, {}, restreamer_down_since=down)]
            self.assertEqual(names(None), [])
            self.assertEqual(names(NOW - timedelta(seconds=899)), [])
            self.assertEqual(names(NOW - timedelta(seconds=901)), ["restreamer-stopped"])

    def test_the_new_argument_is_optional(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(alerts.storage_conditions(Path(tmp), 0, 300, [], NOW, {}), [])


class PortFromConfiguration(unittest.TestCase):
    def test_the_configured_port_is_used_and_the_flag_value_wins(self) -> None:
        from picket_storage import config
        from picket_storage.service import Service
        fixture = ROOT / "tests/fixtures/contracts/restream-and-quarantine.toml"
        loaded = config.load(fixture)
        self.assertEqual(Service(loaded, Path("/nonexistent")).restream_port, 8555)
        self.assertEqual(Service(loaded, Path("/nonexistent"), restream_port=9000).restream_port, 9000)
        self.assertEqual(Service(loaded, Path("/nonexistent")).quarantine_max_bytes, 5368709120)


class LongStatePath(unittest.TestCase):
    def test_a_dropped_control_socket_is_reported_at_start(self) -> None:
        import contextlib
        import io
        from unittest import mock
        from picket_storage import config, service as service_module
        loaded = config.load(ROOT / "tests/fixtures/contracts/restream-and-quarantine.toml")
        state = Path("/nonexistent") / ("s" * 90)   # the socket path below it exceeds 100 bytes
        for socket_dropped, expected in ((True, True), (False, False)):
            svc = service_module.Service(loaded, state, restreamer_binary="/bin/true")
            stub = mock.Mock(api_socket=None if socket_dropped else Path("/x/api.sock"))
            err = io.StringIO()
            with mock.patch.object(service_module, "Restreamer", return_value=stub), contextlib.redirect_stderr(err):
                svc.start_restreamer()
            stub.start.assert_called_once_with()
            self.assertEqual("control socket disabled" in err.getvalue(), expected)
            if expected:
                self.assertIn("live relay is off", err.getvalue())
                self.assertIn(str(svc.restreamer_api_socket), err.getvalue())


class WithRestreamer(unittest.TestCase):
    configuration = base.Lifecycle.configuration
    service = base.Lifecycle.service

    def setUp(self) -> None:
        synthetic.require_ffmpeg(self)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.media = self.base / "media"
        self.media.mkdir()
        (self.media / ".picket-media.toml").write_text(
            f'version = 1\ncomponent = "storage"\ninstance_id = "{INSTANCE}"\ncreation_release = "0.1.0"\n')
        self.state = self.base / "state"
        self.source = synthetic.make_camera_like_source(self.base / "src.mkv", seconds=12.0)
        self.sent = Recording()
        self.creds = self.base / "creds"
        self.creds.mkdir()
        (self.creds / "camera-cam01").write_text("admin:s3cr3t-pass\n")
        self.record = self.base / "record"

    def supervised(self, binary: Path):
        return self.service(restreamer_binary=str(binary), credentials_dir=self.creds)

    def test_runs_reports_and_stops_after_the_recorders(self) -> None:
        fake = fake_restreamer.make(self.base, self.record)
        service = self.supervised(fake)
        service.prepare()
        service.start_restreamer()
        service.restreamer.stable_after = 0.3
        service.start_recorders()
        stopped_with: list[bool] = []
        original = service.restreamer.stop
        service.restreamer.stop = lambda *a, **k: (
            stopped_with.append(any(t.is_alive() for t in service.threads)), original(*a, **k))[1]
        time.sleep(5)
        status = service.maintenance()
        self.assertTrue(status["restreamer"]["enabled"])
        self.assertTrue(status["restreamer"]["running"])
        self.assertEqual(status["restreamer"]["restarts"], 0)
        self.assertNotIn("restreamer-stopped", status["open_alerts"])
        service.shutdown()
        self.assertEqual(stopped_with, [False], "recorders must be finished before the restreamer stops")
        written = json.loads((self.state / "status.json").read_text())
        self.assertFalse(written["restreamer"]["running"])
        self.assertNotIn("s3cr3t-pass", json.dumps(written))
        self.assertFalse((self.state / "restreamer.yaml").exists())
        self.assertTrue((self.record / "start-0.json").exists())

    def test_a_restreamer_that_stays_down_raises_one_alert(self) -> None:
        service = self.supervised(self.base / "no-such-binary")
        service.prepare()
        service.start_restreamer()
        service.start_recorders()
        time.sleep(1)
        status = service.maintenance(now=datetime.now(timezone.utc) + timedelta(seconds=60))
        sent = list(self.sent.sent)   # shutdown runs a last tick at the real time and recovers it
        service.shutdown()
        self.assertIn("restreamer-stopped", status["open_alerts"])
        self.assertFalse(status["restreamer"]["running"])
        self.assertIn("cannot start", status["restreamer"]["last_error"])
        titles = [m for _t, m in sent if "restreamer" in m.lower()]
        self.assertEqual(len(titles), 1)

    def test_without_a_binary_nothing_is_started_and_status_says_so(self) -> None:
        service = self.service()
        service.prepare()
        service.start_restreamer()
        status = service.maintenance()
        service.shutdown()
        self.assertEqual(status["restreamer"], {"enabled": False})
        self.assertNotIn("restreamer-stopped", status["open_alerts"])

if __name__ == "__main__":
    unittest.main()
