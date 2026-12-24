"""Request and response objects of the emergency page, and its security headers.

The HTTPS listener (server code, not part of this package) builds one `Request` per
browser request and writes the returned `Response`. This module has no socket code, so
every handler is testable with plain objects.

Listener contract:

* `Request.path` is the percent-decoded path without the query string, `Request.query` the
  first value of each query key, `Request.headers` has lower-case names.
* The listener reads at most `MAX_BODY` bytes of body for these routes and answers 413 itself
  for more; `Request.client_ip` is the peer address of the TLS connection (never a forwarded
  header: this origin has no proxy in front of it).
* A `Response.body` is either `bytes` or an iterable of `bytes`. The listener writes
  `status`, `headers` and the body, then calls `Response.close()` exactly once, also after
  a client disconnect, so open files are released.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Callable, Iterable
from urllib.parse import parse_qsl

MAX_BODY = 16 * 1024

# Every response carries these. Script and style come only from this origin's files; there
# are no inline scripts, inline styles, inline event handlers, fonts, frames or external hosts.
CSP = "; ".join((
    "default-src 'none'",
    "script-src 'self'",
    "style-src 'self'",
    "img-src 'self'",
    "media-src 'self'",
    "connect-src 'self'",
    "form-action 'self'",
    "base-uri 'none'",
    "frame-ancestors 'none'",
))

SECURITY_HEADERS: tuple[tuple[str, str], ...] = (
    ("Content-Security-Policy", CSP),
    ("X-Content-Type-Options", "nosniff"),
    # Not "no-referrer": with it a browser sends "Origin: null" for the page's own forms, and the
    # origin check refuses the sign-in. Other sites still get no referrer.
    ("Referrer-Policy", "same-origin"),
    ("X-Frame-Options", "DENY"),
    ("Cross-Origin-Resource-Policy", "same-origin"),
    ("Permissions-Policy", "camera=(), microphone=(), geolocation=()"),
    ("Strict-Transport-Security", "max-age=31536000"),
)


@dataclass
class Request:
    method: str
    path: str
    query: dict[str, str] = field(default_factory=dict)
    headers: dict[str, str] = field(default_factory=dict)
    body: bytes = b""
    client_ip: str = ""

    def header(self, name: str) -> str | None:
        return self.headers.get(name.lower())

    def cookie(self, name: str) -> str | None:
        for part in (self.header("cookie") or "").split(";"):
            key, _, value = part.strip().partition("=")
            if key == name:
                return value
        return None

    def form(self) -> dict[str, str]:
        if len(self.body) > MAX_BODY:
            return {}
        try:
            return dict(parse_qsl(self.body.decode("utf-8"), keep_blank_values=True, max_num_fields=20))
        except (UnicodeError, ValueError):
            return {}

    def json(self) -> dict | None:
        try:
            value = json.loads(self.body.decode("utf-8")) if 0 < len(self.body) <= MAX_BODY else None
        except (UnicodeError, ValueError):
            return None
        return value if isinstance(value, dict) else None


@dataclass
class Response:
    status: int = 200
    headers: list[tuple[str, str]] = field(default_factory=list)
    body: bytes | Iterable[bytes] = b""
    on_close: Callable[[], None] | None = None

    def set(self, name: str, value: str) -> "Response":
        self.headers = [(k, v) for k, v in self.headers if k.lower() != name.lower()]
        self.headers.append((name, value))
        return self

    def header(self, name: str) -> str | None:
        for key, value in self.headers:
            if key.lower() == name.lower():
                return value
        return None

    def close(self) -> None:
        callback, self.on_close = self.on_close, None
        if callback:
            callback()

    def read_all(self) -> bytes:
        """The whole body, for tests and small answers. Closes the response."""
        try:
            return self.body if isinstance(self.body, bytes) else b"".join(self.body)
        finally:
            self.close()


def html_response(text: str, status: int = 200) -> Response:
    return Response(status, [("Content-Type", "text/html; charset=utf-8")], text.encode("utf-8"))


def json_response(value: object, status: int = 200) -> Response:
    return Response(status, [("Content-Type", "application/json; charset=utf-8")],
                    json.dumps(value, separators=(",", ":")).encode("utf-8"))


def redirect(location: str, status: int = 303) -> Response:
    return Response(status, [("Location", location)], b"")


def finalize(response: Response) -> Response:
    """Add the security headers and a default no-store cache policy to any response."""
    for name, value in SECURITY_HEADERS:
        response.set(name, value)
    if response.header("Cache-Control") is None:
        response.set("Cache-Control", "no-store")
    return response
