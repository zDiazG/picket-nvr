"""The emergency pages on the real node listener: temp PKI, real TLS, no client certificate
(a browser has none), sign-in, archive listing and a media Range."""

from __future__ import annotations

import hashlib
import http.client
import re
import sys
import tempfile
import unittest
from pathlib import Path
from urllib.parse import urlencode

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from harness import pki  # noqa: E402
from harness.node import FS_UUID, INSTANCE  # noqa: E402
from watchpost_storage import config, service as service_module  # noqa: E402
from watchpost_storage.accounts import AccountStore, ACCOUNTS_FILE  # noqa: E402
from watchpost_storage.emergency import PtzTarget  # noqa: E402
from watchpost_storage.ids import uuid7  # noqa: E402
from watchpost_storage.service import Service  # noqa: E402

ORIGIN = "https://storage.example.test:8443"
PASSWORD = "correct horse battery"
DATA = bytes(range(256)) * 40


class EmergencyMount(unittest.TestCase):
    def setUp(self) -> None:
        pki.require_openssl(self)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        media = base / "media"
        media.mkdir()
        (media / ".watchpost-media.toml").write_text(
            f'version = 1\ncomponent = "storage"\ninstance_id = "{INSTANCE}"\ncreation_release = "0.1.0"\n')
        credentials = base / "credentials"
        credentials.mkdir()
        ca = pki.Authority(base / "ca", "node-ca")
        certificate, key = ca.issue("storage", "/CN=storage", usage="serverAuth", san="IP:127.0.0.1")
        (credentials / "storage-tls-key").write_bytes(key.read_bytes())
        self.ca = ca
        text = re.sub(r'(?m)^public_origin = .*\n', "", (ROOT / "tests/fixtures/contracts/full-example.toml").read_text())
        for old, new in (('root = "/srv/watchpost/media"', f'root = "{media}"'),
                         ("reserve_bytes = 21474836480", "reserve_bytes = 0"),
                         ('address = "192.0.2.10"', 'address = "127.0.0.1"'),
                         ("/etc/watchpost/tls/storage.crt", str(certificate)),
                         ("/etc/watchpost/pki/ca.crt", str(ca.certificate)),
                         ('client_ca = ', f'public_origin = "{ORIGIN}"\nclient_ca = ')):
            self.assertIn(old, text)
            text = text.replace(old, new)
        (base / "storage.toml").write_text(text)
        state = base / "state"
        accounts = AccountStore(state / ACCOUNTS_FILE, scrypt_n=2**4)   # the page code reads the cost from the row
        accounts.create_account("ana", PASSWORD, "operator")
        self.service = Service(config.load(base / "storage.toml"), state, uuid_of=lambda _p: FS_UUID, api_port=0,
                               credentials_dir=credentials, segment_seconds=10)
        self.addCleanup(lambda: self.service.index and self.service.shutdown())
        self.service.prepare()
        # one verified segment that the archive can list and serve
        self.segment = uuid7()
        relative = f"continuous/cam01/2026/11/13/{self.segment}.mp4"
        (media / relative).parent.mkdir(parents=True)
        (media / relative).write_bytes(DATA)
        self.service.index.add_sidecar({
            "segment_id": self.segment, "camera_id": "cam01", "kind": "continuous", "relative_path": relative,
            "start_utc": "2026-11-13T10:00:00Z", "end_utc": "2026-11-13T10:01:00Z", "duration_ms": 60000,
            "byte_length": len(DATA), "sha256": hashlib.sha256(DATA).hexdigest()})
        self.assertTrue(self.service.start_api())

    def request(self, method: str, path: str, *, headers: dict | None = None, body: bytes | None = None):
        context = pki.client_context(self.ca.certificate, None)   # a browser: no client certificate
        connection = http.client.HTTPSConnection("127.0.0.1", self.service.api.port, context=context, timeout=10)
        try:
            connection.request(method, path, body=body, headers=headers or {})
            response = connection.getresponse()
            return response.status, response, response.read()
        finally:
            connection.close()

    def sign_in(self) -> tuple[str, str]:
        status, response, _ = self.request(
            "POST", "/emergency/signin", body=urlencode({"username": "ana", "password": PASSWORD}).encode(),
            headers={"Origin": ORIGIN, "Content-Type": "application/x-www-form-urlencoded"})
        self.assertEqual(status, 303)
        cookie = response.getheader("Set-Cookie")
        token = cookie.split(";")[0]
        self.assertIn("Secure", cookie)
        return token, response.getheader("Location")

    def test_sign_in_archive_and_media_range(self) -> None:
        status, response, body = self.request("GET", "/emergency/signin")
        self.assertEqual(status, 200)
        self.assertIn("form", body.decode().lower())
        self.assertIn("default-src 'none'", response.getheader("Content-Security-Policy"))
        self.assertEqual(self.request("GET", "/emergency/")[0], 303, "the home page needs a session")
        cookie, location = self.sign_in()
        self.assertEqual(location, "/emergency/")
        status, _, body = self.request("GET", "/emergency/", headers={"Cookie": cookie})
        self.assertEqual(status, 200)
        self.assertIn("Front door", body.decode())   # the camera name from the configuration
        status, _, body = self.request("GET", "/emergency/archive/cam01?day=2026-11-13&hour=10",
                                       headers={"Cookie": cookie})
        self.assertEqual(status, 200)
        self.assertIn(f"/emergency/media/{self.segment}", body.decode())
        # a Range request is answered with 206 and exactly the requested bytes
        status, response, body = self.request("GET", f"/emergency/media/{self.segment}",
                                              headers={"Cookie": cookie, "Range": "bytes=100-299"})
        self.assertEqual(status, 206)
        self.assertEqual(body, DATA[100:300])
        self.assertEqual(response.getheader("Content-Range"), f"bytes 100-299/{len(DATA)}")
        status, response, body = self.request("GET", f"/emergency/media/{self.segment}", headers={"Cookie": cookie})
        self.assertEqual((status, body), (200, DATA))
        status, response, body = self.request("HEAD", f"/emergency/media/{self.segment}", headers={"Cookie": cookie})
        self.assertEqual((status, body, response.getheader("Content-Length")), (200, b"", str(len(DATA))))
        status, _, _ = self.request("GET", f"/emergency/media/{self.segment}")
        self.assertEqual(status, 401, "no session, no media")

    def test_the_node_api_still_refuses_a_browser(self) -> None:
        self.assertEqual(self.request("GET", "/v1/cameras")[0], 401)

    def test_the_body_cap_is_16_kib_and_a_foreign_origin_is_refused(self) -> None:
        big = b"username=" + b"a" * (16 * 1024 + 1)
        status, _, _ = self.request("POST", "/emergency/signin", body=big,
                                    headers={"Origin": ORIGIN, "Content-Type": "application/x-www-form-urlencoded"})
        self.assertEqual(status, 413)
        status, _, _ = self.request("POST", "/emergency/signin", body=b"username=ana&password=x",
                                    headers={"Origin": "https://evil.example", "Content-Type":
                                             "application/x-www-form-urlencoded"})
        self.assertEqual(status, 403)

    def test_client_ip_is_the_tls_peer_and_bound_to_the_session(self) -> None:
        cookie, _ = self.sign_in()
        _, _, _ = self.request("GET", "/emergency/", headers={"Cookie": cookie, "X-Forwarded-For": "203.0.113.9"})
        rows = AccountStore(self.service.state_dir / ACCOUNTS_FILE).audit_rows()
        self.assertTrue(rows)
        self.assertTrue(all(row["source"] != "203.0.113.9" for row in rows))
        self.assertTrue(any(row["source"] == "127.0.0.1" for row in rows))

    def test_ptz_is_off_until_a_probe_supplies_targets_and_is_closed_at_shutdown(self) -> None:
        app = self.service.emergency
        self.assertIsNone(app.ptz)
        self.assertIsNotNone(self.service.ptz_node, "the hub's PTZ routes run whether or not a camera answered")
        cookie, _ = self.sign_in()
        status, _, body = self.request("GET", "/emergency/api/ptz/cam01", headers={"Cookie": cookie})
        self.assertEqual((status, b'"ptz":false' in body), (200, True))
        closed = []

        class Controller:
            targets = {"cam01": PtzTarget("cam01", lambda: None, "p1", {"ptz": True})}
            def capabilities(self, camera): return {"ptz": True}
            def presets(self, camera): return []
            def close(self): closed.append(True)

        app.ptz = Controller()
        status, _, body = self.request("GET", "/emergency/api/ptz/cam01", headers={"Cookie": cookie})
        self.assertIn(b'"ptz":true', body)
        node = self.service.ptz_node
        self.service.shutdown()
        self.assertEqual(closed, [True])
        self.assertIsNone(self.service.ptz_node)
        self.assertTrue(node.controller._closed, "shutdown stops moving cameras through the node's controller too")


class PublicOrigin(unittest.TestCase):
    def parse(self, line: str) -> config.Config:
        text = re.sub(r'(?m)^public_origin = .*\n', "", (ROOT / "tests/fixtures/contracts/full-example.toml").read_text())
        return config.parse(config.tomllib.loads(text.replace("client_ca = ", f"{line}client_ca = ")))

    def test_the_origin_is_optional_and_checked(self) -> None:
        self.assertIsNone(self.parse("").listen_public_origin)
        self.assertEqual(self.parse('public_origin = "https://nvr.example.test:8443"\n').listen_public_origin,
                         "https://nvr.example.test:8443")
        for bad in ('"http://nvr.example.test"', '"https://nvr.example.test/path"', '"nvr.example.test"', "5"):
            with self.subTest(bad), self.assertRaises(config.ConfigError):
                self.parse(f"public_origin = {bad}\n")


class PtzTargetsFromProbe(unittest.TestCase):
    def test_targets_come_from_the_probe_and_skip_failures(self) -> None:
        from watchpost_storage import onvif
        from watchpost_storage.onvif import Profile

        class Fake:
            behaviour: dict[str, object] = {}

            def __init__(self, address, user, password, vendor=None, timeout=5.0):
                self.address = address
                self.user, self.password = user, password

            def probe_capabilities(self):
                outcome = self.behaviour[self.address]
                if isinstance(outcome, Exception):
                    raise outcome
                return {"media": True, "ptz": outcome, "unsupported": [], "source": "GetCapabilities"}

            def get_profiles(self):
                fixed = self.address == "192.0.2.2:80"   # a camera without any PTZ profile
                return [Profile(token="main", name="m", has_ptz=False),
                        Profile(token="pt", name="p", has_ptz=not fixed)]

        Fake.behaviour = {"192.0.2.1:80": True, "192.0.2.2:80": False, "192.0.2.3:80": onvif.OnvifUnavailable("x")}
        with tempfile.TemporaryDirectory() as tmp:
            credentials = Path(tmp)
            (credentials / "cred").write_text("user:secret\n")
            cameras = [config.Camera(f"cam0{n}", "n", "generic", f"192.0.2.{n}:80", "secondary", "cred")
                       for n in (1, 2, 3)]
            cameras.append(config.Camera("cam04", "n", "generic", "192.0.2.4:80", "secondary", "missing"))
            targets = service_module.ptz_targets(cameras, credentials, client_class=Fake)
        self.assertEqual(list(targets), ["cam01"])
        self.assertEqual(targets["cam01"].profile_token, "pt")
        client = targets["cam01"].client_factory()
        self.assertEqual((client.address, client.user), ("192.0.2.1:80", "user"))


if __name__ == "__main__":
    unittest.main()
