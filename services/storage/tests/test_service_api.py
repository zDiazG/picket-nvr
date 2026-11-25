"""The API inside the node service: it starts only with usable TLS files, never at the cost
of recording, uses the service status for health and takes no key from the command line."""

from __future__ import annotations

import json
import socket
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from harness import pki, synthetic  # noqa: E402
from harness.node import FS_UUID, INSTANCE  # noqa: E402
from picket_storage import config, service as service_module  # noqa: E402
from picket_storage.service import Service  # noqa: E402


class ServiceApi(unittest.TestCase):
    def setUp(self) -> None:
        pki.require_openssl(self)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.media = self.base / "media"
        self.media.mkdir()
        (self.media / ".picket-media.toml").write_text(
            f'version = 1\ncomponent = "storage"\ninstance_id = "{INSTANCE}"\ncreation_release = "0.1.0"\n')
        self.state = self.base / "state"
        self.credentials = self.base / "credentials"
        self.credentials.mkdir()
        self.ca = pki.Authority(self.base / "ca", "node-ca")
        self.server_cert, server_key = self.ca.issue("storage", "/CN=storage", usage="serverAuth", san="IP:127.0.0.1")
        self.key_path = self.credentials / "storage-tls-key"
        self.key_path.write_bytes(server_key.read_bytes())
        self.hub = self.ca.issue("hub", "/OU=hub/CN=hub-01")

    def configuration(self, certificate: Path | None = None) -> config.Config:
        text = (ROOT / "tests/fixtures/contracts/full-example.toml").read_text()
        text = text.replace('root = "/srv/picket/media"', f'root = "{self.media}"')
        text = text.replace("reserve_bytes = 21474836480", "reserve_bytes = 0")
        text = text.replace("segment_seconds = 300", "segment_seconds = 10")
        text = text.replace('address = "192.0.2.10"', 'address = "127.0.0.1"')
        text = text.replace("/etc/picket/tls/storage.crt", str(certificate or self.server_cert))
        text = text.replace("/etc/picket/pki/ca.crt", str(self.ca.certificate))
        path = self.base / "storage.toml"
        path.write_text(text)
        return config.load(path)

    def service(self, certificate: Path | None = None, credentials: Path | None = None, api_port: int = 0,
                **extra) -> Service:
        service = Service(self.configuration(certificate), self.state, uuid_of=lambda _p: FS_UUID, api_port=api_port,
                          credentials_dir=self.credentials if credentials is None else credentials,
                          segment_seconds=3, **extra)
        self.addCleanup(lambda: service.index and service.shutdown())
        return service

    def get(self, service: Service, path: str):
        import http.client
        context = pki.client_context(self.ca.certificate, self.hub)
        connection = http.client.HTTPSConnection("127.0.0.1", service.api.port, context=context, timeout=10)
        try:
            connection.request("GET", path)
            response = connection.getresponse()
            return response.status, json.loads(response.read())
        finally:
            connection.close()

    def test_the_api_starts_with_the_service_and_stops_with_it(self) -> None:
        service = self.service()
        service.prepare()
        self.assertTrue(service.start_api())
        status, body = self.get(service, "/v1/health")
        self.assertEqual(status, 200)
        self.assertEqual(body["instance_id"], INSTANCE)
        self.assertTrue(body["ready"])
        self.assertEqual(self.get(service, "/v1/cameras")[1]["cameras"][0]["id"], "cam01")
        api = service.api
        service.shutdown()
        self.assertIsNone(service.api)
        self.assertIsNone(api.httpd)

    def test_the_api_starts_on_a_later_attempt_when_its_port_was_taken(self) -> None:
        # A boot where the listen address is not yet configured or the port is held by
        # another process must not leave the node without its API for the rest of its run.
        blocker = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.addCleanup(blocker.close)
        blocker.bind(("127.0.0.1", 0))
        blocker.listen(1)
        service = self.service(api_port=blocker.getsockname()[1])
        service.prepare()
        self.assertFalse(service.start_api())
        self.assertFalse(service.retry_api_if_due(10.0, 60.0))
        self.assertIsNone(service.api)
        self.assertEqual(service.api_retry_at, 70.0)
        self.assertFalse(service.retry_api_if_due(30.0, 60.0))   # not due yet: no attempt
        blocker.close()
        self.assertTrue(service.retry_api_if_due(70.0, 60.0))
        self.assertIsNotNone(service.api)
        self.assertFalse(service.retry_api_if_due(500.0, 60.0))  # already up: nothing to do

    def test_health_follows_the_service_status(self) -> None:
        service = self.service()
        service.prepare()
        service.start_api()
        service.alert_state.data["open"]["reserve-exhausted"] = {"since": "x", "message": "m"}
        self.assertEqual(self.get(service, "/v1/health")[1]["open_alerts"], 1)
        service.stop.set()
        self.assertFalse(self.get(service, "/v1/health")[1]["ready"])

    def test_a_missing_certificate_key_or_ca_disables_only_the_api(self) -> None:
        cases = {
            "certificate": dict(certificate=self.base / "absent.crt"),
            "key": dict(credentials=self.base / "no-credentials"),
        }
        for name, arguments in cases.items():
            with self.subTest(name):
                service = self.service(**arguments)
                service.prepare()
                self.assertFalse(service.start_api())
                self.assertIsNone(service.api)
                service.shutdown()

    def test_an_unusable_key_file_does_not_raise(self) -> None:
        self.key_path.write_text("not a key")
        service = self.service()
        service.prepare()
        self.assertFalse(service.start_api())

    def test_recording_continues_when_the_api_cannot_start(self) -> None:
        synthetic.require_ffmpeg(self)
        source = synthetic.make_camera_like_source(self.base / "src.mkv", seconds=12.0)
        service = self.service(certificate=self.base / "absent.crt", source_for=lambda camera: f"file:{source}")
        service.prepare()
        service.start_recorders()
        self.assertFalse(service.start_api())
        time.sleep(8)
        status = service.maintenance()
        service.shutdown()
        self.assertGreaterEqual(status["cameras"]["cam01"]["published"], 1)

    def test_published_segments_reach_the_change_journal_and_survive_a_restart(self) -> None:
        synthetic.require_ffmpeg(self)
        source = synthetic.make_camera_like_source(self.base / "src.mkv", seconds=12.0)
        first = self.service(source_for=lambda camera: f"file:{source}")
        first.prepare()
        first.start_recorders()
        first.start_api()
        time.sleep(8)
        seen = self.get(first, "/v1/changes")[1]
        first.shutdown()
        self.assertGreaterEqual(len(seen["changes"]), 1)
        second = self.service()
        second.prepare()
        second.start_api()
        again = self.get(second, "/v1/changes")[1]
        self.assertEqual([c["media_id"] for c in again["changes"][:len(seen["changes"])]],
                         [c["media_id"] for c in seen["changes"]])
        self.assertEqual(again["changes"][0]["cursor"], seen["changes"][0]["cursor"])   # same journal


class Arguments(unittest.TestCase):
    def test_no_command_line_option_carries_a_key_or_certificate(self) -> None:
        import argparse
        captured = {}
        original = argparse.ArgumentParser.parse_args

        def spy(parser, args=None, namespace=None):
            captured["options"] = [o for action in parser._actions for o in action.option_strings]
            raise SystemExit(0)

        argparse.ArgumentParser.parse_args = spy
        try:
            with self.assertRaises(SystemExit):
                service_module.main([])
        finally:
            argparse.ArgumentParser.parse_args = original
        self.assertTrue(captured["options"])
        for option in captured["options"]:
            self.assertNotRegex(option, r"key|tls|cert|secret|password")

    def test_the_key_comes_only_from_the_credentials_directory(self) -> None:
        source = Path(service_module.__file__).read_text()
        self.assertIn('self.credentials_dir / listen["tls_key_credential"]', source)
        server_source = (Path(service_module.__file__).parent / "server.py").read_text()
        self.assertNotIn("sys.argv", server_source)
        self.assertNotIn("subprocess", server_source)


if __name__ == "__main__":
    unittest.main()
