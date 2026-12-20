"""The status endpoint requires a trusted client identity with the hub role."""

from __future__ import annotations

import socket
import ssl
import sys
import tempfile
import unittest
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from harness import storage_stub  # noqa: E402
from picket_vision import config  # noqa: E402
from picket_vision.health_server import HealthServer  # noqa: E402


class HealthServerTests(unittest.TestCase):
    def test_status_is_read_only_and_requires_a_hub_certificate(self) -> None:
        storage_stub.require_openssl(self)
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            pki = storage_stub.make_pki(base / "pki", client_cn="hub-main", client_role="hub")
            with socket.socket() as listener:
                listener.bind(("127.0.0.1", 0))
                port = listener.getsockname()[1]
            raw = {
                "schema": 1, "instance_id": "7b0f1c52-9d3e-4f6a-8a21-5c4d3e2f1a09", "node_id": "vision-main",
                "listen": {"address": "127.0.0.1", "port": port,
                           "tls_certificate": str(pki["server.crt"]), "tls_key_credential": "vision-tls-key",
                           "client_ca": str(pki["ca.crt"])},
                "storage": {"url": "https://127.0.0.1:8790", "instance_id": storage_stub.STORAGE_ID,
                            "node_id": storage_stub.STORAGE_NODE},
                "spool": {"path": str(base / "spool"), "max_bytes": 10000, "max_age_seconds": 3600},
                "camera": [],
            }
            loaded = config.parse(raw)
            server = HealthServer(loaded, pki["server.key"], lambda: {"role": "vision", "ready": True})
            server.start()
            self.addCleanup(server.stop)
            # A connected peer that never starts TLS must not block accept() and starve valid peers.
            silent = socket.create_connection(("127.0.0.1", port), timeout=2)
            self.addCleanup(silent.close)

            def context(cert: Path, key: Path) -> ssl.SSLContext:
                result = ssl.create_default_context(cafile=str(pki["ca.crt"]))
                if hasattr(ssl, "VERIFY_X509_STRICT"):
                    result.verify_flags &= ~ssl.VERIFY_X509_STRICT
                result.load_cert_chain(str(cert), str(key))
                return result

            def trusted_context() -> ssl.SSLContext:
                result = ssl.create_default_context(cafile=str(pki["ca.crt"]))
                if hasattr(ssl, "VERIFY_X509_STRICT"):
                    result.verify_flags &= ~ssl.VERIFY_X509_STRICT
                return result

            url = f"https://127.0.0.1:{port}/v1/health"
            with urllib.request.urlopen(url, context=context(pki["client.crt"], pki["client.key"]), timeout=5) as response:
                self.assertEqual(response.status, 200)
                self.assertEqual(response.read(), b'{"role":"vision","ready":true}')
            with self.assertRaises(urllib.error.HTTPError) as not_found:
                urllib.request.urlopen(url + "/unknown", context=context(pki["client.crt"], pki["client.key"]), timeout=5)
            self.assertEqual(not_found.exception.code, 404)
            not_found.exception.close()
            with self.assertRaises((urllib.error.URLError, ssl.SSLError)):
                urllib.request.urlopen(url, context=trusted_context(), timeout=5)
            with self.assertRaises(urllib.error.HTTPError) as unauthorized:
                urllib.request.urlopen(url, context=context(pki["server.crt"], pki["server.key"]), timeout=5)
            self.assertEqual(unauthorized.exception.code, 401)
            unauthorized.exception.close()


if __name__ == "__main__":
    unittest.main()
