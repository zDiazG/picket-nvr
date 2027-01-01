"""Revoked client certificates over real mutual TLS: the list beside listen.client_ca is read at
start and again when it changes, a missing list revokes nothing, a broken list refuses every peer."""

from __future__ import annotations

import http.client
import json
import os
import ssl
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from harness import api, pki  # noqa: E402
from picket_storage import revocation, server  # noqa: E402

REFUSED = (ssl.SSLError, ConnectionError)   # http.client.RemoteDisconnected is a ConnectionError


def ok(request: server.Request) -> server.Response:
    return server.Response(200, {"node": request.peer.node_id})


def serial_of(certificate: Path) -> int:
    return int(ssl._ssl._test_decode_cert(str(certificate))["serialNumber"], 16)


class Revocation(unittest.TestCase):
    def setUp(self) -> None:
        router = server.Router()
        router.add("GET", "/v1/any", ok, roles=("hub", "vision"))
        self.fixture = api.ApiFixture(self, router=router)
        self.list = self.fixture.ca.certificate.parent / revocation.FILE_NAME

    def write_list(self, *clients: str, raw: str | None = None) -> None:
        """Write the list the way ``pki revoke`` does: a new file renamed over the old one."""
        if raw is None:
            entries = [{"serial": serial_of(self.fixture.clients[c][0]), "role": "vision", "node_id": c,
                        "fingerprint": "", "reason": "test", "revoked": "2026-11-24T10:00:00+0000"}
                       for c in clients]
            raw = json.dumps({"schema": 1, "revoked": entries}, indent=1) + "\n"
        scratch = self.list.with_suffix(".tmp")
        scratch.write_text(raw)
        os.replace(scratch, self.list)

    def status(self, client: str) -> int:
        return self.fixture.call("GET", "/v1/any", client)[0]

    def test_a_revoked_peer_is_refused_and_others_still_pass(self) -> None:
        self.write_list("vision")
        self.fixture.start(self)
        with self.assertLogs("picket_storage.server", "WARNING") as logs:
            with self.assertRaises(REFUSED):
                self.status("vision")
        self.assertIn(f"certificate serial {serial_of(self.fixture.clients['vision'][0])} is revoked",
                      "\n".join(logs.output))
        self.assertEqual(self.status("hub"), 200)
        self.assertEqual(self.status("vision2"), 200)

    def test_the_same_peer_passes_once_the_list_is_removed(self) -> None:
        self.write_list("vision")
        self.fixture.start(self)
        with self.assertRaises(REFUSED):
            self.status("vision")
        self.list.unlink()
        self.assertEqual(self.status("vision"), 200)

    def test_a_corrupted_list_refuses_every_peer_and_says_why(self) -> None:
        self.write_list(raw='{"schema": 1, "revoked": [')
        with self.assertLogs("picket_storage.revocation", "ERROR") as logs:
            self.fixture.start(self)
            for client in ("hub", "vision", "vision2"):
                with self.subTest(client=client), self.assertRaises(REFUSED):
                    self.status(client)
        self.assertIn("not valid JSON", "\n".join(logs.output))
        # a call without a certificate is not from the trust store; the router answers it as before
        self.assertEqual(self.fixture.call("GET", "/v1/any", None)[0], 401)
        for raw in ('{"schema": 2, "revoked": []}', '{"schema": 1}', '{"schema": 1, "revoked": [{"serial": "0a"}]}'):
            with self.subTest(raw=raw):
                self.write_list(raw=raw)
                with self.assertRaises(REFUSED):
                    self.status("hub")
        self.write_list()   # a valid, empty list
        self.assertEqual(self.status("hub"), 200)

    def test_a_revoke_written_while_the_node_runs_takes_effect_without_a_restart(self) -> None:
        self.fixture.start(self)
        self.assertEqual(self.status("vision"), 200)   # no list: nothing is revoked
        # a connection opened before the revoke is refused on its next request
        context = pki.client_context(self.fixture.ca.certificate, self.fixture.clients["vision"])
        connection = http.client.HTTPSConnection("127.0.0.1", self.fixture.api.port, context=context, timeout=10)
        self.addCleanup(connection.close)
        connection.request("GET", "/v1/any")
        first = connection.getresponse()
        self.assertEqual((first.status, json.loads(first.read())), (200, {"node": "vision-01"}))

        self.write_list("vision")

        connection.request("GET", "/v1/any")
        second = connection.getresponse()
        self.assertEqual((second.status, json.loads(second.read())["code"]), (401, "unauthorized"))
        self.assertEqual(second.getheader("Connection"), "close")
        with self.assertRaises(REFUSED):
            self.status("vision")
        self.assertEqual(self.status("hub"), 200)


class Parse(unittest.TestCase):
    def test_the_list_written_by_pki_revoke_parses(self) -> None:
        raw = json.dumps({"schema": 1, "revoked": [{"serial": 7, "role": "hub", "node_id": "hub-01"}]})
        self.assertEqual(revocation.parse(raw.encode()), frozenset({7}))
        self.assertEqual(revocation.parse(b'{"revoked": []}'), frozenset())

    def test_a_peer_without_a_certificate_is_not_checked(self) -> None:
        self.assertIsNone(revocation.RevocationList(Path("/nonexistent/revoked.json")).refusal(None))


if __name__ == "__main__":
    unittest.main()
