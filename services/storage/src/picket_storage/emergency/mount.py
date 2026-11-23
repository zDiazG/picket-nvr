"""Attach an EmergencyApp to the node listener.

``registrar(app)`` returns a function of the shape ``server.register_browser_routes`` takes:
``registrar(router, context)`` adds one browser route per app route (and HEAD for each GET)
and adapts the listener's request and response to the app's.

* The listener enforces the body cap (``http.MAX_BODY``, 16 KiB, answer 413) before a byte of
  a POST body is read; GET and HEAD take no body.
* ``client_ip`` is the TLS peer's address.
* A streamed body (a media Range, a live proxy) is written in pieces and the app's
  ``Response.close`` runs when the write ends, also after a client disconnect.
"""

from __future__ import annotations

import re
from typing import Any, Callable
from urllib.parse import unquote

from .. import server
from .app import EmergencyApp
from .http import MAX_BODY, Request, Response

_PARAMETER = re.compile(r"\(\?P<(\w+)>\[\^/\]\+\)")


def template_of(prefix: str, pattern: str) -> str:
    """The listener's ``{name}`` template for an app route pattern. Raises ValueError for a
    pattern that uses anything beyond named single-segment captures and escaped dots."""
    text = _PARAMETER.sub(lambda match: "{" + match.group(1) + "}", pattern).replace("\\.", ".")
    if re.search(r"[\\()\[\]^$*+?|]", re.sub(r"\{\w+\}", "", text)):
        raise ValueError(f"route pattern {pattern!r} cannot be mounted")
    return prefix + text


def to_app_request(request: server.Request) -> Request:
    body = b"".join(request.body.chunks()) if request.content_length else b""
    return Request(method=request.method, path=unquote(request.path), query=dict(request.query),
                   headers={name.lower(): value for name, value in request.headers.items()},
                   body=body, client_ip=request.client_ip)


def to_server_response(response: Response) -> server.Response:
    content_type = "text/plain; charset=utf-8"
    headers: dict[str, str] = {}
    for name, value in response.headers:
        if name.lower() == "content-type":
            content_type = value
        else:
            headers[name] = value
    if isinstance(response.body, bytes):
        out = server.Response(response.status, response.body, content_type, headers)
        out.on_close = response.close
        return out
    out = server.Response(response.status, None, content_type, headers, stream=response.body)
    out.on_close = response.close
    return out


def registrar(app: EmergencyApp) -> Callable[[server.Router, Any], None]:
    def handle(request: server.Request) -> server.Response:
        return to_server_response(app.dispatch(to_app_request(request)))

    def register(router: server.Router, context: Any) -> None:
        router.add_browser("GET", app.prefix, handle, max_body=0)
        router.add_browser("HEAD", app.prefix, handle, max_body=0)
        for route in app.routes():
            template = template_of(app.prefix, route.pattern)
            methods = ("GET", "HEAD") if route.method == "GET" else (route.method,)
            for method in methods:
                router.add_browser(method, template, handle, max_body=MAX_BODY if method == "POST" else 0)
    return register
