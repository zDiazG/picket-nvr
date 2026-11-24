"""The uploader against certificates issued by the deploy tool's real ``pki`` module on both
ends (finding V1). Skipped when openssl is absent."""

from __future__ import annotations

import hashlib
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from harness import storage_stub  # noqa: E402
from picket_vision import uploader  # noqa: E402


def repository_deploy_dir() -> Path | None:
    found = ROOT.parents[1] / "deploy"
    return found if (found / "picket_deploy" / "pki.py").is_file() else None


class RealPki(unittest.TestCase):
    def setUp(self) -> None:
        deploy = repository_deploy_dir()
        if deploy is None:
            self.skipTest("the deploy tool of the repository is absent")
        storage_stub.require_openssl(self)
        sys.path.insert(0, str(deploy))
        self.addCleanup(sys.path.remove, str(deploy))
        from picket_deploy import pki as pki_module
        from picket_deploy.host import Host
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        # an empty fake root so sign does not mistake this machine for a node
        pki = pki_module.Pki(Host(root=self.dir / "root"))
        self.ca = self.dir / "ca"
        ca_crt = pki.init(self.ca, days=3)
        self.issued: dict[str, tuple[Path, Path]] = {}
        for role, node in (("storage", "storage-01"), ("storage", "storage-01-old"), ("vision", "vision-main")):
            key, csr = pki.request(self.dir / f"{role}-{node}", role, node)
            self.issued[node] = (pki.sign(self.ca, csr, days=2), key)
        self.ca_crt = ca_crt

    def serve(self, node: str):
        import ssl
        cert, key = self.issued[node]
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(str(cert), str(key))
        context.load_verify_locations(cafile=str(self.ca_crt))
        context.verify_mode = ssl.CERT_REQUIRED
        state = storage_stub.State()
        server = storage_stub.make_server(state, context)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return state, server.server_address[1]

    def client(self, port: int, node: str = "storage-01") -> uploader.HttpsUploader:
        cert, key = self.issued["vision-main"]
        return uploader.HttpsUploader(f"https://127.0.0.1:{port}", node, certificate=cert, key=key,
                                      ca=self.ca_crt, timeout=5)

    def test_the_documented_certificate_authenticates_storage(self) -> None:
        state, port = self.serve("storage-01")
        client = self.client(port)
        self.assertTrue(client.ping())
        payload = self.dir / "a.mp4"
        payload.write_bytes(b"z" * 3000)
        meta = {"segment_id": "01930000-0000-7000-8000-000000000001", "camera_id": "cam01",
                "start_utc": "2026-01-01T10:00:00.000Z", "end_utc": "2026-01-01T10:00:10.000Z",
                "profile": "main", "init_byte_length": 10, "byte_length": 3000,
                "sha256": hashlib.sha256(payload.read_bytes()).hexdigest()}
        self.assertEqual(client.put_segment(payload, meta).byte_length, 3000)
        self.assertEqual(len(state.items), 1)

    def test_another_storage_node_from_the_same_ca_is_refused(self) -> None:
        state, port = self.serve("storage-01-old")
        self.assertFalse(self.client(port).ping())
        self.assertEqual(state.requests, [])

    def test_a_vision_certificate_is_not_accepted_as_storage(self) -> None:
        state, port = self.serve("vision-main")
        self.assertFalse(self.client(port).ping())


if __name__ == "__main__":
    unittest.main()
