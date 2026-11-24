"""A running storage API listener with a throwaway CA, for tests of the node routes."""

from __future__ import annotations

import http.client
import json
import ssl
import tempfile
import unittest
from pathlib import Path

from picket_storage import server
from . import pki


def send(connection: http.client.HTTPSConnection, method: str, path: str, body: bytes | None,
         headers: dict[str, str] | None) -> None:
    """Send a request. A server that refuses a request after its headers may answer and close
    before a large body is written; the write then fails although the answer is waiting, so the
    caller still reads the response. A failure with no answer surfaces from getresponse."""
    try:
        connection.request(method, path, body=body, headers=headers or {})
    except (ssl.SSLError, BrokenPipeError, ConnectionResetError):
        if body is None or connection.sock is None:   # no body to blame, or the handshake itself failed
            raise


class ApiFixture:
    """Starts an ApiServer on a loopback port. Certificates: ``hub`` and ``vision`` are valid
    client certificates, ``other_ca_vision`` comes from a CA the server does not trust."""

    def __init__(self, test: unittest.TestCase, context=None, router: server.Router | None = None,
                 registrars=None, allowed_nodes=None) -> None:
        pki.require_openssl(test)
        self.tmp = tempfile.TemporaryDirectory()
        test.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        self.ca = pki.Authority(base / "ca", "node-ca")
        self.rogue = pki.Authority(base / "rogue", "rogue-ca")
        self.server_cert, self.server_key = self.ca.issue(
            "storage", "/CN=storage", usage="serverAuth", san="IP:127.0.0.1")
        self.clients = {
            "hub": self.ca.issue("hub", "/OU=hub/CN=hub-01"),
            "vision": self.ca.issue("vision", "/OU=vision/CN=vision-01"),
            "vision2": self.ca.issue("vision2", "/OU=vision/CN=vision-02"),
            "badrole": self.ca.issue("badrole", "/OU=camera/CN=cam-9"),
            "norole": self.ca.issue("norole", "/CN=vision-01"),
            "tworoles": self.ca.issue("tworoles", "/OU=hub/OU=vision/CN=hub-01"),
            "other_ca_vision": self.rogue.issue("other_ca_vision", "/OU=vision/CN=vision-01"),
        }
        self.api = server.ApiServer(
            address="127.0.0.1", port=0, certificate=self.server_cert, key=self.server_key,
            client_ca=self.ca.certificate, context=context, router=router or server.Router(),
            registrars=[] if registrars is None else registrars, allowed_nodes=allowed_nodes)

    def start(self, test: unittest.TestCase) -> int:
        port = self.api.start()
        test.addCleanup(self.api.stop)
        return port

    def call(self, method: str, path: str, client: str | None = None, body: bytes | None = None,
             headers: dict[str, str] | None = None, timeout: float = 10.0):
        """One request. Returns (status, headers, parsed JSON or None). TLS failures raise."""
        context = pki.client_context(self.ca.certificate, self.clients[client] if client else None)
        connection = http.client.HTTPSConnection("127.0.0.1", self.api.port, context=context, timeout=timeout)
        try:
            send(connection, method, path, body, headers)
            response = connection.getresponse()
            raw = response.read()
            parsed = json.loads(raw) if raw and response.getheader("Content-Type") == "application/json" else None
            return response.status, response, parsed
        finally:
            connection.close()

    def call_raw(self, method: str, path: str, client: str | None = None, body: bytes | None = None,
                 headers: dict[str, str] | None = None, timeout: float = 10.0):
        """One request. Returns (status, response headers as a dict with lower-case names, raw body)."""
        context = pki.client_context(self.ca.certificate, self.clients[client] if client else None)
        connection = http.client.HTTPSConnection("127.0.0.1", self.api.port, context=context, timeout=timeout)
        try:
            send(connection, method, path, body, headers)
            response = connection.getresponse()
            data = response.read()
            return response.status, {k.lower(): v for k, v in response.getheaders()}, data
        finally:
            connection.close()
