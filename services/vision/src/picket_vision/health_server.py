"""Read-only mutual-TLS health endpoint used by the hub node monitor."""

from __future__ import annotations

import json
import ssl
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable

from .config import Config


def _hub_peer(certificate: dict | None) -> bool:
    if not certificate:
        return False
    roles = [value for rdn in certificate.get("subject", ()) for key, value in rdn
             if key == "organizationalUnitName"]
    identities = [value for kind, value in certificate.get("subjectAltName", ()) if kind == "URI"]
    hub_ids = [value for value in identities if value.startswith("urn:picket:node:hub:")]
    return roles == ["hub"] and len(hub_ids) == 1 and len(identities) == 1


class HealthServer:
    """Expose the last complete status snapshot over authenticated TLS."""

    def __init__(self, config: Config, key_path, health: Callable[[], dict]) -> None:
        self.config = config
        self.health = health
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.verify_mode = ssl.CERT_REQUIRED
        context.load_cert_chain(str(config.listen.tls_certificate), str(key_path))
        context.load_verify_locations(str(config.listen.client_ca))

        health_getter = health

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args) -> None:
                pass

            def setup(self) -> None:
                self.request.settimeout(3.0)
                self.request.do_handshake()
                super().setup()

            def reply(self, status: int, body: dict) -> None:
                data = json.dumps(body, separators=(",", ":")).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self) -> None:
                peer = self.connection.getpeercert()
                if not _hub_peer(peer):
                    return self.reply(401, {"code": "unauthorized", "message": "a hub certificate is required"})
                if self.path != "/v1/health":
                    return self.reply(404, {"code": "not_found", "message": "not found"})
                self.reply(200, health_getter())

        class Server(ThreadingHTTPServer):
            def handle_error(self, request, client_address) -> None:
                import sys
                if not isinstance(sys.exception(), (ssl.SSLError, TimeoutError, OSError)):
                    super().handle_error(request, client_address)

        self.server = Server((config.listen.address, config.listen.port), Handler)
        self.server.daemon_threads = True
        self.server.socket = context.wrap_socket(self.server.socket, server_side=True, do_handshake_on_connect=False)
        self.thread: threading.Thread | None = None

    def start(self) -> None:
        if self.thread is not None:
            raise RuntimeError("health server already started")
        self.thread = threading.Thread(target=self.server.serve_forever, name="vision-health", daemon=True)
        self.thread.start()

    def stop(self) -> None:
        if self.thread is None:
            return
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        self.thread = None
