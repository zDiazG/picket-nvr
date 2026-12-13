"""The storage node's HTTPS listener: TLS, node authentication, routing and error shape.

This module knows nothing about media. It terminates TLS, identifies the caller from its
client certificate, finds the route, enforces size and time limits and turns every failure
into the OpenAPI error body. Route handlers live in node_routes.py; browser routes (the
emergency pages) are added later through ``register_browser_routes``.

Certificate convention (ADR-0005 says the certificate names the node ID and role in the
subject; this module fixes the exact form):

  * subject organizationalUnitName (OU) is the role: ``hub`` or ``vision``
  * subject commonName (CN) is the node ID, an identifier such as ``vision-01``
  * each appears exactly once; a certificate that carries anything else is refused

The certificate must chain to ``listen.client_ca``; TLS checks that before a handler runs.
A certificate whose serial is on the revocation list beside ``client_ca`` (revocation.py) is
refused right after the handshake, and again on each request of a kept-alive connection.
Whether a role may call a route is checked per route, and an optional allow list narrows a
role to named node IDs (the hub's node registry supplies it once the hub exists).

Transport rules: TLS 1.2 or newer, no plain HTTP, one idle timeout of 60 seconds, a request
body only with a Content-Length, a per-route body cap checked before a byte is read, and no
stack trace ever reaches a client. The key is read from the credentials directory by the
caller of ``build_ssl_context``; it is never a command line argument.
"""

from __future__ import annotations

import errno
import json
import logging
import re
import ssl
import threading
import uuid
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator
from urllib.parse import parse_qsl, urlsplit

from .revocation import RevocationList

LOG = logging.getLogger("picket_storage.server")

CONTRACT_VERSION = "0.9.0"
VERSION_HEADER = "X-Picket-Contract-Version"
REQUEST_ID_HEADER = "X-Request-Id"
IDLE_TIMEOUT_SECONDS = 60.0
MAX_TARGET_BYTES = 2048
DEFAULT_JSON_BODY_BYTES = 64 * 1024
ROLES = ("hub", "vision")
NODE_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")
REQUEST_ID = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


class ApiError(Exception):
    """A failure with a stable code that is safe to show to the caller."""

    def __init__(self, status: int, code: str, message: str, headers: dict[str, str] | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.headers = headers or {}
        self.extra: dict[str, Any] = {}   # extra fields of the error body, e.g. rolled_back


@dataclass(frozen=True)
class Peer:
    role: str
    node_id: str


def peer_from_certificate(cert: dict | None, allowed: dict[str, frozenset[str]] | None = None) -> Peer:
    """The caller named by a verified peer certificate, or ApiError 401.

    ``cert`` is what ``SSLSocket.getpeercert()`` returns. ``allowed`` optionally maps a
    role to the node IDs permitted for it; a role missing from the map is unrestricted."""
    if not cert:
        raise ApiError(401, "unauthorized", "a client certificate from the internal CA is required")
    units: list[str] = []
    names: list[str] = []
    for rdn in cert.get("subject", ()):
        for key, value in rdn:
            if key == "organizationalUnitName":
                units.append(value)
            elif key == "commonName":
                names.append(value)
    if len(units) != 1 or len(names) != 1 or units[0] not in ROLES or not NODE_ID.match(names[0]):
        raise ApiError(401, "unauthorized", "the certificate does not name a known role and node")
    peer = Peer(role=units[0], node_id=names[0])
    if allowed is not None and peer.role in allowed and peer.node_id not in allowed[peer.role]:
        raise ApiError(401, "unauthorized", "this node is not permitted")
    return peer


@dataclass
class Request:
    method: str
    path: str
    params: dict[str, str]
    query: dict[str, str]
    headers: Any
    peer: Peer | None
    request_id: str
    content_length: int
    body: "Body"
    context: Any
    client_ip: str = ""   # the TLS peer's address; never taken from a header

    def header(self, name: str) -> str | None:
        return self.headers.get(name)

    def json(self) -> Any:
        raw = self.body.read(self.content_length)
        try:
            return json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ApiError(400, "invalid_json", "the body is not valid JSON") from exc


@dataclass
class Response:
    status: int = 200
    body: Any = None            # JSON-serializable, or bytes with a content type
    content_type: str = "application/json"
    headers: dict[str, str] = field(default_factory=dict)
    close: bool = False
    stream: Iterable[bytes] | None = None   # sent instead of ``body``; Content-Length is the caller's header
    on_close: Callable[[], None] | None = None   # called once after the response was written or failed


class ClientGone(ConnectionError):
    """The peer's socket failed while the body was read or the response written. Disk and
    handler errors are not this: they are logged and answered."""


class Body:
    """The request body, read in bounded pieces. Reading more than was declared is not possible."""

    def __init__(self, stream, length: int) -> None:
        self._stream = stream
        self.remaining = length
        self.consumed = 0

    def read(self, size: int = 1 << 20) -> bytes:
        size = min(size, self.remaining)
        if size <= 0:
            return b""
        try:
            data = self._stream.read(size)
        except (OSError, ssl.SSLError) as exc:
            raise ClientGone("the connection failed while the body was read") from exc
        if not data:
            raise ApiError(400, "truncated_body", "the body ended before its declared length")
        self.remaining -= len(data)
        self.consumed += len(data)
        return data

    def chunks(self, size: int = 1 << 20) -> Iterator[bytes]:
        while self.remaining > 0:
            yield self.read(size)


@dataclass(frozen=True)
class Route:
    method: str
    template: str
    handler: Callable[[Request], Response]
    pattern: re.Pattern
    roles: frozenset[str] | None   # None: the handler authenticates itself (browser routes)
    max_body: int


class Router:
    """Route table. Node routes are checked against a role before the handler runs;
    browser routes carry their own session check."""

    def __init__(self) -> None:
        self.routes: list[Route] = []

    def _compile(self, template: str) -> re.Pattern:
        return re.compile("^" + re.sub(r"\{(\w+)\}", r"(?P<\1>[^/]+)", template) + "$")

    def add(self, method: str, template: str, handler: Callable[[Request], Response], *,
            roles: tuple[str, ...], max_body: int = 0) -> None:
        if not template.startswith("/v1/"):
            raise ValueError("node routes live under /v1/")
        if not roles or any(role not in ROLES for role in roles):
            raise ValueError("a node route names at least one known role")
        self._add(method, template, handler, frozenset(roles), max_body)

    def add_browser(self, method: str, template: str, handler: Callable[[Request], Response], *,
                    max_body: int = DEFAULT_JSON_BODY_BYTES) -> None:
        """A route that does its own session authentication. Only under /emergency/."""
        if not template.startswith("/emergency/") and template != "/emergency":
            raise ValueError("browser routes live under /emergency/")
        self._add(method, template, handler, None, max_body)

    def _add(self, method, template, handler, roles, max_body) -> None:
        pattern = self._compile(template)
        for existing in self.routes:
            if existing.method == method and existing.template == template:
                raise ValueError(f"duplicate route {method} {template}")
        self.routes.append(Route(method, template, handler, pattern, roles, max_body))

    def match(self, method: str, path: str) -> tuple[Route, dict[str, str]]:
        allowed: list[str] = []
        for route in self.routes:
            found = route.pattern.match(path)
            if not found:
                continue
            if route.method == method:
                return route, found.groupdict()
            allowed.append(route.method)
        if allowed:
            raise ApiError(405, "method_not_allowed", "this method is not allowed here",
                           {"Allow": ", ".join(sorted(set(allowed)))})
        raise ApiError(404, "unknown_route", "no such route")


Registrar = Callable[[Router, Any], None]
_BROWSER_REGISTRARS: list[Registrar] = []


def register_browser_routes(registrar: Registrar) -> None:
    """Hook for the emergency pages: ``registrar(router, context)`` adds its routes with
    ``Router.add_browser``. Called for every server built afterwards."""
    _BROWSER_REGISTRARS.append(registrar)


def build_ssl_context(certificate: Path, key: Path, client_ca: Path) -> ssl.SSLContext:
    """Server context: TLS 1.2 or newer, client certificates verified against client_ca.

    Verification is optional at the TLS layer so that browser routes can be served on the
    same port; a node route without a verified certificate is refused by the router."""
    context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH, cafile=str(client_ca))
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.verify_mode = ssl.CERT_OPTIONAL
    context.load_cert_chain(certfile=str(certificate), keyfile=str(key))
    return context


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "picket-storage"
    sys_version = ""
    timeout = IDLE_TIMEOUT_SECONDS

    server: "NodeServer"

    # -- logging: never the request body, never to stderr by default -------------------------

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        LOG.debug("%s " + format, self.address_string(), *args)

    def log_error(self, format: str, *args: Any) -> None:  # noqa: A002
        LOG.info("%s " + format, self.address_string(), *args)

    # -- verbs ---------------------------------------------------------------------------------

    def do_GET(self) -> None:  # noqa: N802
        self._dispatch("GET")

    def do_PUT(self) -> None:  # noqa: N802
        self._dispatch("PUT")

    def do_POST(self) -> None:  # noqa: N802
        self._dispatch("POST")

    def do_PATCH(self) -> None:  # noqa: N802
        self._dispatch("PATCH")

    def do_DELETE(self) -> None:  # noqa: N802
        self._dispatch("DELETE")

    def do_HEAD(self) -> None:  # noqa: N802
        self._dispatch("HEAD")

    def send_error(self, code, message=None, explain=None) -> None:  # noqa: ANN001
        """Errors raised by http.server itself (bad request line, header too long)."""
        request_id = str(uuid.uuid4())
        self._write(Response(status=int(code), body=_error_body("bad_request", "the request is malformed", request_id),
                             close=True), request_id)

    # -- core ----------------------------------------------------------------------------------

    def _dispatch(self, method: str) -> None:
        supplied = self.headers.get(REQUEST_ID_HEADER, "")
        request_id = supplied if REQUEST_ID.match(supplied) else str(uuid.uuid4())
        body: Body | None = None
        try:
            if len(self.path) > MAX_TARGET_BYTES:
                raise ApiError(414, "target_too_long", "the request target is too long")
            self._check_version()
            parts = urlsplit(self.path)
            refusal = self.server.revoked(self._peer_certificate(), self.client_address[0])
            if refusal:
                raise ApiError(401, "unauthorized", "this certificate is not accepted", {"Connection": "close"})
            route, params = self.server.router.match(method, parts.path)
            peer = None
            if route.roles is not None:
                peer = peer_from_certificate(self._peer_certificate(), self.server.allowed_nodes)
                if peer.role not in route.roles:
                    raise ApiError(401, "unauthorized", "this role may not call this route")
            query = self._query(parts.query)
            length = self._content_length(route)
            body = Body(self.rfile, length)
            request = Request(method, parts.path, params, query, self.headers, peer, request_id,
                              length, body, self.server.context, self.client_address[0])
            response = route.handler(request)
        except ApiError as exc:
            response = Response(exc.status, {**_error_body(exc.code, exc.message, request_id), **exc.extra},
                                headers=dict(exc.headers))
        except (ssl.SSLError, ConnectionError, TimeoutError):   # the peer's socket: nobody to answer
            self.close_connection = True
            return
        except OSError as exc:   # a disk or file fault inside the handler, not the connection
            LOG.error("storage error in request %s: %s", request_id, exc, exc_info=True)
            full = exc.errno in (errno.ENOSPC, errno.EDQUOT)
            response = Response(507 if full else 500, _error_body(
                "insufficient_storage" if full else "internal_error",
                "the node has no space left" if full else "the request failed", request_id))
        except Exception:  # a handler bug: log it here, tell the caller nothing about it
            LOG.exception("unhandled error in request %s", request_id)
            response = Response(500, _error_body("internal_error", "the request failed", request_id))
        declared = self.headers.get("Content-Length") or "0"
        unread = body.remaining if body is not None else (int(declared) if declared.isdigit() else 1)
        if unread or self.headers.get("Transfer-Encoding") is not None:
            response.close = True   # a body that was not read cannot be skipped cheaply
        self._write(response, request_id)

    def _check_version(self) -> None:
        wanted = self.headers.get(VERSION_HEADER)
        if wanted is not None and wanted.split(".")[0] != CONTRACT_VERSION.split(".")[0]:
            raise ApiError(400, "unsupported_version", f"this node speaks contract {CONTRACT_VERSION}")

    def _peer_certificate(self) -> dict | None:
        connection = self.connection
        return connection.getpeercert() if isinstance(connection, ssl.SSLSocket) else None

    def _query(self, text: str) -> dict[str, str]:
        query: dict[str, str] = {}
        for key, value in parse_qsl(text, keep_blank_values=True, max_num_fields=32):
            if key in query:
                raise ApiError(400, "bad_request", f"query parameter {key} is repeated")
            query[key] = value
        return query

    def _content_length(self, route: Route) -> int:
        if self.headers.get("Transfer-Encoding") is not None:
            raise ApiError(400, "bad_request", "chunked bodies are not accepted; send a Content-Length")
        text = self.headers.get("Content-Length")
        if text is None:
            if route.max_body > 0 and route.method in ("PUT", "POST"):
                raise ApiError(411, "length_required", "Content-Length is required")
            return 0
        if not text.isascii() or not text.isdigit() or len(text) > 12:
            raise ApiError(400, "bad_request", "Content-Length is not a number")
        length = int(text)
        if length > route.max_body:
            if route.max_body == 0 and length > 0:
                raise ApiError(400, "bad_request", "this route takes no body")
            raise ApiError(413, "payload_too_large", "the body exceeds the limit for this route")
        return length

    def _write(self, response: Response, request_id: str) -> None:
        try:
            self._send(response, request_id)
        finally:
            callback, response.on_close = response.on_close, None
            if callback is not None:
                callback()

    def _send(self, response: Response, request_id: str) -> None:
        if response.stream is not None:
            payload = b""
        elif isinstance(response.body, (bytes, bytearray)):
            payload = bytes(response.body)
        else:
            payload = json.dumps(response.body, separators=(",", ":")).encode("utf-8") if response.body is not None else b""
        # Defaults first; a header the route sets replaces the default of the same name.
        headers = {"content-type": ("Content-Type", response.content_type),
                   "content-length": ("Content-Length", str(len(payload))),
                   "cache-control": ("Cache-Control", "no-store"),
                   "x-content-type-options": ("X-Content-Type-Options", "nosniff"),
                   VERSION_HEADER.lower(): (VERSION_HEADER, CONTRACT_VERSION),
                   REQUEST_ID_HEADER.lower(): (REQUEST_ID_HEADER, request_id)}
        if response.stream is not None:
            del headers["content-length"]
        for name, value in response.headers.items():
            headers[name.lower()] = (name, value)
        if response.stream is not None and "content-length" not in headers:
            response.close = True   # the end of the body is the end of the connection
        declared = int(headers["content-length"][1]) if "content-length" in headers else None
        try:
            self.send_response(response.status)
            for name, value in headers.values():
                self.send_header(name, value)
            if response.close:
                self.send_header("Connection", "close")
                self.close_connection = True
            self._socket(self.end_headers)
            if self.command == "HEAD":
                return
            if response.stream is None:
                if payload:
                    self._socket(self.wfile.write, payload)
                return
            sent = 0
            for chunk in response.stream:   # a disk error here is not a socket error
                self._socket(self.wfile.write, chunk)
                sent += len(chunk)
            if declared is not None and sent != declared:
                self.close_connection = True   # the framing is broken; do not reuse the connection
        except (ClientGone, ssl.SSLError, ConnectionError, TimeoutError):
            self.close_connection = True
        except OSError:
            LOG.exception("storage error while streaming the response of request %s", request_id)
            self.close_connection = True   # the status line is out; the body cannot be completed
        finally:
            closer = getattr(response.stream, "close", None)
            if closer is not None:
                closer()

    @staticmethod
    def _socket(call, *args):
        """Run one socket call; any OSError from it means the peer is gone."""
        try:
            return call(*args)
        except (OSError, ssl.SSLError) as exc:
            raise ClientGone("the connection failed while the response was written") from exc


def _error_body(code: str, message: str, request_id: str) -> dict:
    return {"code": code, "message": message[:500], "request_id": request_id}


class NodeServer(ThreadingHTTPServer):
    """One threaded HTTPS server bound to exactly one address."""

    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 32

    def __init__(self, address: tuple[str, int], ssl_context: ssl.SSLContext, router: Router, context: Any,
                 allowed_nodes: dict[str, frozenset[str]] | None = None,
                 revocation: RevocationList | None = None) -> None:
        self.ssl_context = ssl_context
        self.router = router
        self.context = context
        self.allowed_nodes = allowed_nodes
        self.revocation = revocation
        super().__init__(address, _Handler)

    def revoked(self, certificate: dict | None, client: str) -> str | None:
        """The reason to refuse this peer certificate, logged, or None."""
        reason = self.revocation.refusal(certificate) if self.revocation is not None else None
        if reason:
            LOG.warning("refused a client certificate from %s: %s", client, reason)
        return reason

    def get_request(self):  # noqa: ANN201
        sock, addr = self.socket.accept()
        # The handshake runs in the connection's own thread, so a client that stalls in it
        # cannot block the accept loop.
        wrapped = self.ssl_context.wrap_socket(sock, server_side=True, do_handshake_on_connect=False)
        return wrapped, addr

    def process_request_thread(self, request, client_address) -> None:  # noqa: ANN001
        try:
            request.settimeout(_Handler.timeout)
            request.do_handshake()
        except (ssl.SSLError, OSError):
            self.shutdown_request(request)
            return
        if self.revoked(request.getpeercert(), client_address[0]):
            self.shutdown_request(request)
            return
        super().process_request_thread(request, client_address)

    def handle_error(self, request, client_address) -> None:  # noqa: ANN001
        LOG.debug("connection error from %s", client_address[0], exc_info=True)


class ApiServer:
    """Owns the listener thread. ``start`` binds and returns; ``stop`` is idempotent."""

    def __init__(self, *, address: str, port: int, certificate: Path, key: Path, client_ca: Path,
                 context: Any, router: Router | None = None,
                 allowed_nodes: dict[str, frozenset[str]] | None = None,
                 registrars: list[Registrar] | None = None) -> None:
        self.address = address
        self.port = port
        self.certificate = certificate
        self.key = key
        self.client_ca = client_ca
        self.context = context
        self.allowed_nodes = allowed_nodes
        self.router = router or Router()
        for registrar in (_BROWSER_REGISTRARS if registrars is None else registrars):
            registrar(self.router, context)
        self.httpd: NodeServer | None = None
        self.thread: threading.Thread | None = None

    def start(self) -> int:
        """Bind and serve. Returns the bound port. Raises OSError or ssl.SSLError when the
        address or the certificate files are unusable; the caller decides what that means."""
        ssl_context = build_ssl_context(self.certificate, self.key, self.client_ca)
        self.httpd = NodeServer((self.address, self.port), ssl_context, self.router, self.context,
                                self.allowed_nodes, RevocationList.beside(self.client_ca))
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.2},
                                       name="storage-api", daemon=True)
        self.thread.start()
        return self.port

    def stop(self) -> None:
        httpd, self.httpd = self.httpd, None
        if httpd is None:
            return
        httpd.shutdown()
        httpd.server_close()
        if self.thread is not None:
            self.thread.join(timeout=10)
