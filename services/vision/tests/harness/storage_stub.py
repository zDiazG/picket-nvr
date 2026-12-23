"""A stub of the storage ingest routes, plain HTTP or mutual TLS, plus openssl-made test PKI."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import ssl
import subprocess
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

STORAGE_ID = "3f6c0e0a-7c1e-4a55-9a43-1c2c9d8a5b10"
STORAGE_NODE = "storage-01"


class State:
    def __init__(self) -> None:
        self.items: dict[str, dict] = {}
        self.requests: list[dict] = []
        self.force_status: int | None = None
        self.force_body: dict | None = None
        self.drop_answer = 0


def make_server(state: State, context: ssl.SSLContext | None = None) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args) -> None:
            pass

        def reply(self, status: int, body: dict | None = None) -> None:
            data = json.dumps(body or {}).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:
            self.reply(200 if self.path == "/v1/health" else 404, {"ok": True})

        def do_POST(self) -> None:
            body = self.rfile.read(int(self.headers["Content-Length"]))
            state.requests.append({"path": self.path, "method": "POST", "body": json.loads(body),
                                   "content_type": self.headers["Content-Type"]})
            if self.path != "/v1/activity":
                return self.reply(404)
            if state.force_status is not None:
                return self.reply(state.force_status, state.force_body)
            report = json.loads(body)
            self.reply(200, {"report_id": report["report_id"], "applied": len(report["windows"]), "ignored": 0})

        def do_PUT(self) -> None:
            parts = urlsplit(self.path)
            kind, _, media_id = parts.path.strip("/").split("/")[1:], None, parts.path.rsplit("/", 1)[-1]
            query = {k: v[0] for k, v in parse_qs(parts.query).items()}
            length = int(self.headers["Content-Length"])
            body = self.rfile.read(length)
            digest = hashlib.sha256(body).hexdigest()
            state.requests.append({"path": parts.path, "query": query, "sha": self.headers["Content-SHA256"],
                                   "length": length, "digest": digest})
            if state.force_status is not None:
                return self.reply(state.force_status, state.force_body)
            if digest != self.headers["Content-SHA256"]:
                return self.reply(400)
            known = state.items.get(media_id)
            if known and known["sha256"] != digest:
                return self.reply(409)
            receipt = {"media_id": media_id, "camera_id": query["camera"], "sha256": digest, "byte_length": length,
                       "published_utc": "2026-01-01T00:00:00.000Z"}
            state.items.setdefault(media_id, receipt)
            if state.drop_answer > 0:
                state.drop_answer -= 1
                self.connection.close()
                return
            self.reply(200 if known else 201, receipt)

    class Quiet(ThreadingHTTPServer):
        def handle_error(self, *_args) -> None:   # refused handshakes and cut connections are expected
            pass

    server = Quiet(("127.0.0.1", 0), Handler)
    if context is not None:
        server.socket = context.wrap_socket(server.socket, server_side=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def openssl_available() -> bool:
    return shutil.which("openssl") is not None


def require_openssl(test: unittest.TestCase) -> None:
    if openssl_available():
        return
    if os.environ.get("PICKET_REQUIRE_OPENSSL") == "1":
        test.fail("openssl is required here (PICKET_REQUIRE_OPENSSL=1)")
    test.skipTest("openssl is not installed")


def _run(*args: str, cwd: Path) -> None:
    subprocess.run(args, cwd=cwd, check=True, capture_output=True, timeout=60)


def make_pki(directory: Path, server_node: str = STORAGE_NODE, client_cn: str = "vision-main",
             client_role: str | None = None) -> dict[str, Path]:
    """A CA, a server certificate for 127.0.0.1 carrying the storage URI name for ``server_node``, and a
    client certificate, all P-256. The real ``pki`` module is exercised in test_pki_interop."""
    directory.mkdir(parents=True, exist_ok=True)
    _run("openssl", "ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", "ca.key", cwd=directory)
    _run("openssl", "req", "-x509", "-new", "-key", "ca.key", "-days", "2", "-subj", "/CN=test-ca",
         "-out", "ca.crt", cwd=directory)
    client_san = f"subjectAltName=URI:urn:picket:node:{client_role}:{client_cn}" if client_role else ""
    client_subject = f"/O=Picket/OU={client_role}/CN={client_cn}" if client_role else f"/CN={client_cn}"
    for name, cn, san, subject in (
        ("server", server_node, f"subjectAltName=IP:127.0.0.1,URI:urn:picket:node:storage:{server_node}",
         f"/CN={server_node}"),
        ("client", client_cn, client_san, client_subject),
    ):
        _run("openssl", "ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", f"{name}.key", cwd=directory)
        _run("openssl", "req", "-new", "-key", f"{name}.key", "-subj", subject, "-out", f"{name}.csr", cwd=directory)
        extra = directory / f"{name}.ext"
        extra.write_text((san or "basicConstraints=CA:FALSE") + "\n")
        _run("openssl", "x509", "-req", "-in", f"{name}.csr", "-CA", "ca.crt", "-CAkey", "ca.key",
             "-CAcreateserial", "-days", "2", "-extfile", str(extra), "-out", f"{name}.crt", cwd=directory)
    return {n: directory / n for n in ("ca.crt", "server.crt", "server.key", "client.crt", "client.key")}


def server_context(pki: dict[str, Path]) -> ssl.SSLContext:
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(str(pki["server.crt"]), str(pki["server.key"]))
    context.load_verify_locations(cafile=str(pki["ca.crt"]))
    context.verify_mode = ssl.CERT_REQUIRED
    return context
