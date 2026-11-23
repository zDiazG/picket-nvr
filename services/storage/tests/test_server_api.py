"""The HTTPS listener: mutual TLS, role from the certificate, error shape, limits and the
browser-route hook. Routes here are throwaway handlers; the node routes have their own tests."""

from __future__ import annotations

import errno
import http.client
import socket
import ssl
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from harness import api, pki  # noqa: E402
from watchpost_storage import server  # noqa: E402


def ok(request: server.Request) -> server.Response:
    peer = request.peer
    return server.Response(200, {"role": peer.role, "node": peer.node_id} if peer else {"anonymous": True})


def boom(request: server.Request) -> server.Response:
    raise RuntimeError("secret detail /etc/watchpost/private")


def disk_full(request: server.Request) -> server.Response:
    raise OSError(errno.ENOSPC, "No space left on device", "/srv/private/path")


def disk_fault(request: server.Request) -> server.Response:
    raise OSError(errno.EIO, "Input/output error", "/srv/private/path")


def peer_gone(request: server.Request) -> server.Response:
    raise server.ClientGone("reset by peer")


def echo_length(request: server.Request) -> server.Response:
    return server.Response(200, {"length": len(request.body.read(request.content_length))})


def build_router() -> server.Router:
    router = server.Router()
    router.add("GET", "/v1/any", ok, roles=("hub", "vision"))
    router.add("GET", "/v1/hub-only", ok, roles=("hub",))
    router.add("GET", "/v1/boom", boom, roles=("hub",))
    router.add("GET", "/v1/disk-full", disk_full, roles=("hub",))
    router.add("GET", "/v1/disk-fault", disk_fault, roles=("hub",))
    router.add("GET", "/v1/peer-gone", peer_gone, roles=("hub",))
    router.add("PUT", "/v1/echo/{id}", echo_length, roles=("vision",), max_body=1000)
    return router


class Listener(unittest.TestCase):
    def setUp(self) -> None:
        self.fixture = api.ApiFixture(self, router=build_router())
        self.fixture.start(self)

    def call(self, *args, **kwargs):
        return self.fixture.call(*args, **kwargs)

    def assert_error(self, parsed: dict | None, code: str) -> None:
        self.assertIsNotNone(parsed)
        self.assertEqual(set(parsed), {"code", "message", "request_id"})
        self.assertEqual(parsed["code"], code)
        self.assertLessEqual(len(parsed["request_id"]), 64)

    def test_a_valid_certificate_reaches_the_route_with_its_role_and_node(self) -> None:
        status, response, body = self.call("GET", "/v1/any", "vision")
        self.assertEqual((status, body), (200, {"role": "vision", "node": "vision-01"}))
        self.assertEqual(response.getheader(server.VERSION_HEADER), server.CONTRACT_VERSION)
        self.assertTrue(response.getheader(server.REQUEST_ID_HEADER))
        self.assertNotIn("Python", response.getheader("Server"))

    def test_no_client_certificate_is_refused_with_the_error_body(self) -> None:
        status, _response, body = self.call("GET", "/v1/any", None)
        self.assertEqual(status, 401)
        self.assert_error(body, "unauthorized")

    def test_a_certificate_from_another_ca_does_not_get_past_the_handshake(self) -> None:
        with self.assertRaises((ssl.SSLError, ConnectionError)):
            self.call("GET", "/v1/any", "other_ca_vision")

    def test_the_wrong_role_for_a_route_is_refused(self) -> None:
        status, _response, body = self.call("GET", "/v1/hub-only", "vision")
        self.assertEqual(status, 401)
        self.assert_error(body, "unauthorized")
        self.assertEqual(self.call("GET", "/v1/hub-only", "hub")[0], 200)

    def test_a_certificate_without_exactly_one_known_role_is_refused(self) -> None:
        for client in ("badrole", "norole", "tworoles"):
            with self.subTest(client=client):
                self.assertEqual(self.call("GET", "/v1/any", client)[0], 401)

    def test_unknown_route_and_wrong_method_have_the_error_shape(self) -> None:
        status, _r, body = self.call("GET", "/v1/nothing", "hub")
        self.assertEqual(status, 404)
        self.assert_error(body, "not_found")
        status, response, body = self.call("POST", "/v1/any", "hub", body=b"")
        self.assertEqual(status, 405)
        self.assertEqual(response.getheader("Allow"), "GET")
        self.assert_error(body, "method_not_allowed")

    def test_a_handler_failure_shows_no_detail_to_the_caller(self) -> None:
        with self.assertLogs("watchpost_storage.server", "ERROR") as logged:
            status, response, body = self.call("GET", "/v1/boom", "hub")
        self.assertIn("secret detail", "\n".join(logged.output))   # the detail stays in the log
        self.assertEqual(status, 500)
        self.assert_error(body, "internal_error")
        self.assertNotIn("secret", str(body))
        self.assertNotIn("Traceback", str(body))

    def test_a_disk_error_in_a_handler_is_logged_and_answered(self) -> None:
        with self.assertLogs("watchpost_storage.server", "ERROR") as logged:
            status, _response, body = self.call("GET", "/v1/disk-full", "hub")
        self.assertEqual(status, 507)
        self.assert_error(body, "insufficient_storage")
        self.assertNotIn("/srv/private", str(body))
        self.assertIn("No space left", "\n".join(logged.output))
        with self.assertLogs("watchpost_storage.server", "ERROR"):
            status, _response, body = self.call("GET", "/v1/disk-fault", "hub")
        self.assertEqual(status, 500)
        self.assert_error(body, "internal_error")

    def test_a_peer_that_went_away_gets_no_answer_and_no_error_log(self) -> None:
        with self.assertNoLogs("watchpost_storage.server", "ERROR"):
            with self.assertRaises((http.client.HTTPException, ConnectionError, ssl.SSLError)):
                self.call("GET", "/v1/peer-gone", "hub")

    def test_a_chunked_request_to_an_unknown_route_closes_the_connection(self) -> None:
        context = pki.client_context(self.fixture.ca.certificate, self.fixture.clients["hub"])
        connection = http.client.HTTPSConnection("127.0.0.1", self.fixture.api.port, context=context, timeout=10)
        connection.request("POST", "/v1/nothing", body=iter([b"GET /v1/any HTTP/1.1\r\n\r\n"]),
                           headers={"Transfer-Encoding": "chunked"}, encode_chunked=True)
        response = connection.getresponse()
        self.assertEqual(response.status, 404)
        self.assertEqual(response.getheader("Connection"), "close")
        connection.close()

    def test_an_oversized_body_is_refused_before_it_is_read(self) -> None:
        status, _r, body = self.call("PUT", f"/v1/echo/a", "vision", body=b"x" * 1001)
        self.assertEqual(status, 413)
        self.assert_error(body, "payload_too_large")
        self.assertEqual(self.call("PUT", "/v1/echo/a", "vision", body=b"x" * 1000)[2], {"length": 1000})

    def test_a_declared_length_above_the_cap_is_refused_without_sending_the_body(self) -> None:
        context = pki.client_context(self.fixture.ca.certificate, self.fixture.clients["vision"])
        connection = http.client.HTTPSConnection("127.0.0.1", self.fixture.api.port, context=context, timeout=10)
        connection.putrequest("PUT", "/v1/echo/a")
        connection.putheader("Content-Length", str(2 * 1024**3 + 1))
        connection.endheaders()
        response = connection.getresponse()
        self.assertEqual(response.status, 413)
        self.assertEqual(response.getheader("Connection"), "close")
        connection.close()

    def test_a_put_needs_a_content_length_and_refuses_chunked_bodies(self) -> None:
        context = pki.client_context(self.fixture.ca.certificate, self.fixture.clients["vision"])
        connection = http.client.HTTPSConnection("127.0.0.1", self.fixture.api.port, context=context, timeout=10)
        connection.putrequest("PUT", "/v1/echo/a")
        connection.endheaders()
        self.assertEqual(connection.getresponse().status, 411)
        connection.close()
        connection = http.client.HTTPSConnection("127.0.0.1", self.fixture.api.port, context=context, timeout=10)
        connection.request("PUT", "/v1/echo/a", body=iter([b"abc"]), headers={"Transfer-Encoding": "chunked"},
                           encode_chunked=True)
        self.assertEqual(connection.getresponse().status, 400)
        connection.close()

    def test_a_body_that_ends_early_is_refused_and_the_connection_closes(self) -> None:
        context = pki.client_context(self.fixture.ca.certificate, self.fixture.clients["vision"])
        connection = http.client.HTTPSConnection("127.0.0.1", self.fixture.api.port, context=context, timeout=10)
        connection.putrequest("PUT", "/v1/echo/a")
        connection.putheader("Content-Length", "100")
        connection.endheaders()
        connection.send(b"short")
        connection.sock.shutdown(socket.SHUT_WR)
        try:
            status = connection.getresponse().status
        except (http.client.HTTPException, OSError):
            status = 400
        self.assertEqual(status, 400)
        connection.close()

    def test_a_foreign_contract_major_is_refused(self) -> None:
        status, _r, body = self.call("GET", "/v1/any", "hub", headers={server.VERSION_HEADER: "9.0.0"})
        self.assertEqual(status, 400)
        self.assert_error(body, "unsupported_version")
        self.assertEqual(self.call("GET", "/v1/any", "hub", headers={server.VERSION_HEADER: "0.9.1"})[0], 200)

    def test_a_supplied_request_id_is_echoed_and_a_bad_one_is_replaced(self) -> None:
        _s, response, _b = self.call("GET", "/v1/any", "hub", headers={server.REQUEST_ID_HEADER: "abc-123"})
        self.assertEqual(response.getheader(server.REQUEST_ID_HEADER), "abc-123")
        _s, response, _b = self.call("GET", "/v1/any", "hub", headers={server.REQUEST_ID_HEADER: "bad id\t"})
        self.assertNotEqual(response.getheader(server.REQUEST_ID_HEADER), "bad id")

    def test_the_listener_is_bound_to_the_given_address_only(self) -> None:
        self.assertEqual(self.fixture.api.httpd.server_address[0], "127.0.0.1")

    def test_the_context_requires_tls_1_2_and_verifies_client_certificates(self) -> None:
        context = server.build_ssl_context(self.fixture.server_cert, self.fixture.server_key,
                                           self.fixture.ca.certificate)
        self.assertGreaterEqual(context.minimum_version, ssl.TLSVersion.TLSv1_2)
        self.assertEqual(context.verify_mode, ssl.CERT_OPTIONAL)


class IdleTimeout(unittest.TestCase):
    def test_a_connection_that_sends_nothing_is_dropped_after_the_idle_timeout(self) -> None:
        self.addCleanup(setattr, server._Handler, "timeout", server._Handler.timeout)
        server._Handler.timeout = 0.5
        fixture = api.ApiFixture(self, router=build_router())
        fixture.start(self)
        raw = socket.create_connection(("127.0.0.1", fixture.api.port), timeout=10)
        self.addCleanup(raw.close)
        raw.settimeout(5)
        data = raw.recv(10)   # the server closes the idle connection: EOF, not a hang
        self.assertEqual(data, b"")

    def test_the_default_timeout_is_sixty_seconds(self) -> None:
        self.assertEqual(server.IDLE_TIMEOUT_SECONDS, 60.0)
        self.assertEqual(server._Handler.timeout, 60.0)


class Allowlist(unittest.TestCase):
    def test_an_allow_list_narrows_a_role_to_named_nodes(self) -> None:
        fixture = api.ApiFixture(self, router=build_router(),
                                 allowed_nodes={"vision": frozenset({"vision-01"})})
        fixture.start(self)
        self.assertEqual(fixture.call("GET", "/v1/any", "vision")[0], 200)
        self.assertEqual(fixture.call("GET", "/v1/any", "vision2")[0], 401)
        self.assertEqual(fixture.call("GET", "/v1/any", "hub")[0], 200)   # no entry: unrestricted


class BrowserHook(unittest.TestCase):
    def test_a_registered_browser_route_is_served_without_a_client_certificate(self) -> None:
        seen = []

        def registrar(router: server.Router, context) -> None:
            seen.append(context)
            router.add_browser("GET", "/emergency/ping", lambda request: server.Response(200, {"pong": True}))

        fixture = api.ApiFixture(self, context="ctx", router=server.Router(), registrars=[registrar])
        fixture.start(self)
        self.assertEqual(seen, ["ctx"])
        self.assertEqual(fixture.call("GET", "/emergency/ping", None)[2], {"pong": True})

    def test_the_module_level_hook_adds_a_registrar(self) -> None:
        before = list(server._BROWSER_REGISTRARS)
        self.addCleanup(lambda: server._BROWSER_REGISTRARS.__setitem__(slice(None), before))
        called = []
        server.register_browser_routes(lambda router, context: called.append(router))
        server.ApiServer(address="127.0.0.1", port=0, certificate=Path("x"), key=Path("y"),
                         client_ca=Path("z"), context=None)
        self.assertEqual(len(called), 1)

    def test_browser_routes_cannot_take_over_the_node_namespace(self) -> None:
        router = server.Router()
        with self.assertRaises(ValueError):
            router.add_browser("GET", "/v1/health", lambda request: server.Response())
        with self.assertRaises(ValueError):
            router.add("GET", "/emergency/x", lambda request: server.Response(), roles=("hub",))
        with self.assertRaises(ValueError):
            router.add("GET", "/v1/x", lambda request: server.Response(), roles=("camera",))


class Identity(unittest.TestCase):
    def test_peer_from_certificate_reads_the_subject(self) -> None:
        cert = {"subject": ((("organizationalUnitName", "hub"),), (("commonName", "hub-01"),))}
        self.assertEqual(server.peer_from_certificate(cert), server.Peer("hub", "hub-01"))
        with self.assertRaises(server.ApiError):
            server.peer_from_certificate({})
        with self.assertRaises(server.ApiError):
            server.peer_from_certificate({"subject": ((("commonName", "Bad Name!"),),)})


if __name__ == "__main__":
    unittest.main()
