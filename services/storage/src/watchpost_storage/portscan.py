"""Find the open ports of one camera host and identify what answers on them.

Only the fixed port table is tried: one TCP connect per port, at most four connects in
parallel, no address range. An open port is identified with a request that carries no
credential: an RTSP OPTIONS on the RTSP ports; an unauthenticated ONVIF
GetSystemDateAndTime and then a plain GET / on the web and ONVIF ports; nothing on 443,
where the scan is TCP-level only. Each answer is read for at most 4 KB and two seconds,
and nothing is retried.
"""

from __future__ import annotations

import socket
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Callable, Sequence

from . import onvif

CONNECT_TIMEOUT = 1.0
ANSWER_TIMEOUT = 2.0
MAX_PARALLEL = 4
MAX_ANSWER_BYTES = 4096
MAX_DETAIL = 120
ONVIF_PATH = "/onvif/device_service"

Connect = Callable[[tuple[str, int], float], socket.socket]


@dataclass(frozen=True)
class PortSpec:
    port: int
    protocol: str       # what the table expects: rtsp, onvif, http or https
    function: str


PORTS: tuple[PortSpec, ...] = (
    PortSpec(554, "rtsp", "RTSP stream control (the default RTSP port)"),
    PortSpec(8554, "rtsp", "RTSP stream control (alternate)"),
    PortSpec(10554, "rtsp", "RTSP stream control (alternate)"),
    PortSpec(5000, "onvif", "ONVIF device service (vendor-common alternate)"),
    PortSpec(80, "http", "web interface or ONVIF device service"),
    PortSpec(8080, "http", "web interface or ONVIF device service (alternate)"),
    PortSpec(8000, "http", "web interface or ONVIF device service (alternate)"),
    PortSpec(443, "https", "web interface (TLS; TCP-level identification only)"),
)
HINT_FUNCTION = "port named by the operator"


@dataclass(frozen=True)
class PortResult:
    port: int
    protocol: str      # rtsp, onvif, http, https or unknown
    function: str
    detail: str        # RTSP status line or HTTP Server header, at most 120 characters

    def to_dict(self) -> dict:
        return {"port": self.port, "protocol": self.protocol, "function": self.function, "detail": self.detail}


@dataclass(frozen=True)
class Discovery:
    address: str                       # the host, with the operator's port when one was given
    onvif_port: int | None             # the lowest port that answered ONVIF
    ports: tuple[PortResult, ...]      # open ports only, ascending

    def to_dict(self) -> dict:
        return {"address": self.address, "onvif_port": self.onvif_port,
                "ports": [result.to_dict() for result in self.ports]}


def discover(host: str, port_hint: int | None = None, *, table: Sequence[PortSpec] | None = None,
             connect: Connect = socket.create_connection, connect_timeout: float = CONNECT_TIMEOUT,
             answer_timeout: float = ANSWER_TIMEOUT) -> Discovery:
    """Scan the table on one host. A port the operator typed is added to the table as one
    more port; no other port is tried. ``table``, ``connect`` and the timeouts exist for tests."""
    specs = list(PORTS if table is None else table)
    if port_hint is not None and all(spec.port != port_hint for spec in specs):
        specs.append(PortSpec(port_hint, "http", HINT_FUNCTION))
    target = host.strip("[]")

    def scan(spec: PortSpec) -> PortResult | None:
        return _scan_one(target, spec, connect, connect_timeout, answer_timeout)

    with ThreadPoolExecutor(max_workers=MAX_PARALLEL) as pool:
        results = list(pool.map(scan, specs))
    found = tuple(sorted((r for r in results if r is not None), key=lambda r: r.port))
    onvif_port = next((r.port for r in found if r.protocol == "onvif"), None)
    address = host if port_hint is None else f"{host}:{port_hint}"
    return Discovery(address=address, onvif_port=onvif_port, ports=found)


def _scan_one(host: str, spec: PortSpec, connect: Connect, connect_timeout: float,
              answer_timeout: float) -> PortResult | None:
    try:
        sock = connect((host, spec.port), connect_timeout)
    except OSError:
        return None
    sock.close()
    protocol, detail = _identify(host, spec, connect_timeout, answer_timeout)
    return PortResult(spec.port, protocol, spec.function, detail)


def _identify(host: str, spec: PortSpec, connect_timeout: float, answer_timeout: float) -> tuple[str, str]:
    if spec.protocol == "https":
        return "https", ""
    if spec.protocol == "rtsp":
        answer = _exchange(host, spec.port, _rtsp_options(host, spec.port), connect_timeout, answer_timeout,
                           until_headers=True)
        if answer.startswith(b"RTSP/"):
            return "rtsp", _clean(answer.split(b"\r\n", 1)[0].decode("latin-1"))
        return "unknown", ""
    answer = _exchange(host, spec.port, _onvif_request(host, spec.port), connect_timeout, answer_timeout,
                       until_headers=False)
    if _is_onvif(answer):
        return "onvif", ""
    answer = _exchange(host, spec.port, _get_request(host, spec.port), connect_timeout, answer_timeout,
                       until_headers=True)
    if answer.startswith(b"HTTP/"):
        return "http", _server_header(answer)
    return "unknown", ""


def _exchange(host: str, port: int, payload: bytes, connect_timeout: float, answer_timeout: float,
              *, until_headers: bool) -> bytes:
    """One connection: send the request and read at most MAX_ANSWER_BYTES. Returns b"" when
    the connection fails or nothing usable arrives in time."""
    deadline = time.monotonic() + answer_timeout
    try:
        with socket.create_connection((host, port), timeout=connect_timeout) as sock:
            sock.settimeout(answer_timeout)
            sock.sendall(payload)
            return _read(sock, deadline, until_headers)
    except OSError:
        return b""


def _read(sock: socket.socket, deadline: float, until_headers: bool) -> bytes:
    data = b""
    while len(data) < MAX_ANSWER_BYTES:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        sock.settimeout(remaining)
        try:
            chunk = sock.recv(MAX_ANSWER_BYTES - len(data))
        except OSError:
            break
        if not chunk:
            break
        data += chunk
        if until_headers and b"\r\n\r\n" in data:
            break
    return data


def _rtsp_options(host: str, port: int) -> bytes:
    return (f"OPTIONS rtsp://{_hostport(host, port)}/ RTSP/1.0\r\nCSeq: 1\r\n"
            "User-Agent: watchpost-storage\r\n\r\n").encode("ascii")


def _get_request(host: str, port: int) -> bytes:
    return (f"GET / HTTP/1.1\r\nHost: {_hostport(host, port)}\r\nUser-Agent: watchpost-storage\r\n"
            "Connection: close\r\n\r\n").encode("ascii")


def _onvif_request(host: str, port: int) -> bytes:
    body = (f'<s:Envelope xmlns:s="{onvif.SOAP}"><s:Body>'
            f'<m:GetSystemDateAndTime xmlns:m="{onvif.DEVICE}"/></s:Body></s:Envelope>').encode("utf-8")
    head = (f"POST {ONVIF_PATH} HTTP/1.1\r\nHost: {_hostport(host, port)}\r\n"
            "Content-Type: application/soap+xml; charset=utf-8\r\n"
            f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n").encode("ascii")
    return head + body


def _hostport(host: str, port: int) -> str:
    return f"[{host}]:{port}" if ":" in host else f"{host}:{port}"


def _is_onvif(answer: bytes) -> bool:
    head, _, body = answer.partition(b"\r\n\r\n")
    if not head.startswith(b"HTTP/"):
        return False
    return b"Envelope" in body and (b"onvif" in body.lower() or b"soap" in head.lower())


def _server_header(answer: bytes) -> str:
    head = answer.partition(b"\r\n\r\n")[0].decode("latin-1")
    for line in head.split("\r\n")[1:]:
        name, sep, value = line.partition(":")
        if sep and name.strip().lower() == "server":
            return _clean(value)
    return ""


def _clean(text: str) -> str:
    """Printable characters only, at most MAX_DETAIL: no line break, no control byte."""
    return "".join(ch for ch in text if ch.isprintable()).strip()[:MAX_DETAIL]
