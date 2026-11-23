"""Port discovery on one host (portscan.py), against real listeners on 127.0.0.1.

Each protocol has its own local server on an ephemeral port: an RTSP answer, an ONVIF SOAP
answer, a plain HTTP banner, a closed port and a silent port that accepts and never answers.
The fixed table is injected, because the real one uses fixed ports.
"""

from __future__ import annotations

import socket
import sys
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from watchpost_storage import portscan  # noqa: E402
from watchpost_storage.portscan import PortSpec  # noqa: E402

SOAP_ANSWER = (b'HTTP/1.1 200 OK\r\nContent-Type: application/soap+xml; charset=utf-8\r\n'
               b'Connection: close\r\n\r\n'
               b'<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope"><s:Body>'
               b'<GetSystemDateAndTimeResponse xmlns="http://www.onvif.org/ver10/device/wsdl"/>'
               b'</s:Body></s:Envelope>')
RTSP_ANSWER = b"RTSP/1.0 200 OK\r\nCSeq: 1\r\nPublic: OPTIONS, DESCRIBE\r\n\r\n"
HTTP_ANSWER = (b"HTTP/1.1 200 OK\r\nServer: TestCam/2.1 " + b"z" * 150 + b"\r\n"
               b"Content-Type: text/html\r\nContent-Length: 5\r\nConnection: close\r\n\r\nhello")


def closed_port() -> int:
    probe = socket.socket()
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()
    return port


class Listener:
    """A TCP server on 127.0.0.1. ``respond`` maps the first request bytes to an answer; None
    keeps the connection open without answering until the client gives up."""

    def __init__(self, respond) -> None:
        self.respond = respond
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(8)
        self.sock.settimeout(0.05)
        self.port = self.sock.getsockname()[1]
        self.stopping = threading.Event()
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self) -> None:
        while not self.stopping.is_set():
            try:
                conn, _ = self.sock.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            with conn:
                conn.settimeout(2.0)
                try:
                    request = conn.recv(4096)
                    answer = self.respond(request) if self.respond is not None else None
                    if answer is not None:
                        conn.sendall(answer)
                    else:
                        while conn.recv(4096):      # silent: wait until the client closes
                            pass
                except OSError:
                    pass

    def close(self) -> None:
        self.stopping.set()
        self.thread.join(5)
        self.sock.close()


def rtsp_only(request: bytes) -> bytes | None:
    return RTSP_ANSWER if request.startswith(b"OPTIONS rtsp://") else None


def onvif_only(request: bytes) -> bytes | None:
    return SOAP_ANSWER if b"GetSystemDateAndTime" in request else b"HTTP/1.1 404 Not Found\r\n\r\n"


def web_only(request: bytes) -> bytes | None:
    return HTTP_ANSWER


class Recorder:
    """Passes connects through and keeps the ports attempted, for the no-range-scan check."""

    def __init__(self) -> None:
        self.ports: list[int] = []

    def __call__(self, address, timeout):
        self.ports.append(address[1])
        return socket.create_connection(address, timeout)


class Discover(unittest.TestCase):
    def setUp(self) -> None:
        self.rtsp = self.add(Listener(rtsp_only))
        self.onvif = self.add(Listener(onvif_only))
        self.web = self.add(Listener(web_only))
        self.silent = self.add(Listener(None))
        self.closed = closed_port()
        self.table = (
            PortSpec(self.rtsp.port, "rtsp", "RTSP stream control"),
            PortSpec(self.onvif.port, "onvif", "ONVIF device service"),
            PortSpec(self.web.port, "http", "web interface or ONVIF device service"),
            PortSpec(self.silent.port, "http", "web interface or ONVIF device service"),
            PortSpec(self.closed, "http", "web interface or ONVIF device service"),
        )

    def add(self, listener: Listener) -> Listener:
        self.addCleanup(listener.close)
        return listener

    def scan(self, **kwargs) -> tuple[portscan.Discovery, Recorder]:
        recorder = Recorder()
        found = portscan.discover("127.0.0.1", table=self.table, connect=recorder,
                                  answer_timeout=0.5, **kwargs)
        return found, recorder

    def test_discover_labels_each_open_port_and_finds_the_onvif_port(self) -> None:
        found, _ = self.scan()
        self.assertEqual(found.address, "127.0.0.1")
        self.assertEqual(found.onvif_port, self.onvif.port)
        expected = sorted([(self.rtsp.port, "rtsp"), (self.onvif.port, "onvif"),
                           (self.web.port, "http"), (self.silent.port, "unknown")])
        self.assertEqual([(p.port, p.protocol) for p in found.ports], expected)
        by_port = {p.port: p for p in found.ports}
        self.assertEqual(by_port[self.rtsp.port].detail, "RTSP/1.0 200 OK")
        self.assertEqual(by_port[self.rtsp.port].function, "RTSP stream control")
        self.assertTrue(by_port[self.web.port].detail.startswith("TestCam/2.1 "))
        self.assertLessEqual(len(by_port[self.web.port].detail), portscan.MAX_DETAIL)
        self.assertEqual(by_port[self.onvif.port].detail, "")
        self.assertEqual(by_port[self.silent.port].detail, "")
        self.assertNotIn(self.closed, by_port)

    def test_the_scan_attempts_the_table_and_nothing_else(self) -> None:
        _, recorder = self.scan()
        self.assertEqual(len(recorder.ports), len(self.table))
        self.assertEqual(sorted(recorder.ports), sorted(spec.port for spec in self.table))

    def test_ports_are_reported_in_ascending_order(self) -> None:
        found, _ = self.scan()
        ports = [p.port for p in found.ports]
        self.assertEqual(ports, sorted(ports))

    def test_no_onvif_port_when_only_plain_http_answers(self) -> None:
        table = (PortSpec(self.web.port, "http", "web"), PortSpec(self.closed, "http", "web"))
        found = portscan.discover("127.0.0.1", table=table, answer_timeout=0.5)
        self.assertIsNone(found.onvif_port)
        self.assertEqual([(p.port, p.protocol) for p in found.ports], [(self.web.port, "http")])

    def test_a_port_the_operator_typed_is_added_once(self) -> None:
        recorder = Recorder()
        table = (PortSpec(self.onvif.port, "onvif", "ONVIF device service"),)
        found = portscan.discover("127.0.0.1", self.web.port, table=table, connect=recorder,
                                  answer_timeout=0.5)
        self.assertEqual(found.address, f"127.0.0.1:{self.web.port}")
        self.assertEqual(sorted(recorder.ports), sorted([self.onvif.port, self.web.port]))
        self.assertIn((self.web.port, "http"), [(p.port, p.protocol) for p in found.ports])

    def test_the_result_dict_has_the_contract_shape(self) -> None:
        found, _ = self.scan()
        body = found.to_dict()
        self.assertEqual(set(body), {"address", "onvif_port", "ports"})
        self.assertEqual(set(body["ports"][0]), {"port", "protocol", "function", "detail"})
        self.assertEqual(body["onvif_port"], self.onvif.port)

    def test_a_closed_host_gives_no_ports(self) -> None:
        table = (PortSpec(closed_port(), "onvif", "ONVIF device service"),)
        found = portscan.discover("127.0.0.1", table=table, answer_timeout=0.5)
        self.assertEqual(found.to_dict(), {"address": "127.0.0.1", "onvif_port": None, "ports": []})


class FixedTable(unittest.TestCase):
    def test_the_fixed_table_is_the_spec_table(self) -> None:
        table = {spec.port: spec.protocol for spec in portscan.PORTS}
        self.assertEqual(table, {554: "rtsp", 8554: "rtsp", 10554: "rtsp", 5000: "onvif", 80: "http",
                                 8080: "http", 8000: "http", 443: "https"})
        self.assertEqual(portscan.MAX_PARALLEL, 4)
        self.assertEqual(portscan.CONNECT_TIMEOUT, 1.0)
        self.assertEqual(portscan.ANSWER_TIMEOUT, 2.0)
        self.assertEqual(portscan.MAX_ANSWER_BYTES, 4096)


if __name__ == "__main__":
    unittest.main()
