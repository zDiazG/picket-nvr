"""One node failure has one code on every route: a refused connection is node_unreachable, a timeout
node_timeout, an identity the hub cannot prove node_untrusted, a 409 node_conflict, and any other node
error or an unreadable answer node_error. No failure other than a refused connection is node_unreachable."""

import pytest

from picket_hub.node_errors import failure_parts
from picket_hub.storage_client import StorageRefused, StorageStatus, StorageUnavailable

API = "/api/v1"


@pytest.mark.parametrize("failure, status, code", [
    (StorageStatus(409, "busy", "taken"), 409, "node_conflict"),
    (StorageStatus(400, "weird", "bad"), 400, "invalid_request"),
    (StorageStatus(404, "gone", "missing"), 404, "not_found"),
    (StorageStatus(404, "unknown_route", "no such route"), 502, "node_error"),
    (StorageStatus(422, "invalid", "x"), 502, "node_error"),
    (StorageStatus(500, "internal", "boom"), 502, "node_error"),
    (StorageStatus(503, "unavailable", "x"), 502, "node_error"),
    (StorageStatus(418, "teapot", "?"), 502, "node_error"),
    (StorageUnavailable("cut off"), 502, "node_error"),
    (StorageUnavailable("gone", reason="refused"), 503, "node_unreachable"),
    (StorageUnavailable("slow", reason="timed_out"), 504, "node_timeout"),
    (StorageRefused("another node"), 503, "node_untrusted"),
    (ValueError("unexpected"), 502, "node_error"),
])
def test_each_failure_has_its_own_code(failure, status, code):
    got_status, got_code, message, headers = failure_parts(failure)
    assert (got_status, got_code) == (status, code)
    assert message and "127.0.0.1" not in message
    assert ("Retry-After" in headers) == (code == "node_unreachable")


class TestRoutes:
    def test_a_camera_change_the_node_fails_is_502_node_error(self, hub, storage):
        storage.answers[("PATCH", "/v1/cameras/cam01")] = (500, {"code": "internal", "message": "boom",
                                                                 "request_id": "x"})
        response = hub.request("PATCH", f"{API}/cameras/cam01", json={"name": "Porch"})
        assert response.status_code == 502 and response.json()["code"] == "node_error"

    def test_an_unknown_route_on_a_camera_route_is_a_node_error_and_not_a_missing_camera(self, hub, storage):
        storage.answers[("PATCH", "/v1/cameras/cam01")] = (404, {"code": "unknown_route", "message": "no such route",
                                                                 "request_id": "x"})
        response = hub.request("PATCH", f"{API}/cameras/cam01", json={"name": "Porch"})
        assert response.status_code == 502 and response.json()["code"] == "node_error"
        assert "no such camera" not in response.text

    def test_a_missing_camera_on_a_camera_route_is_still_not_found(self, hub, storage):
        storage.answers[("PATCH", "/v1/cameras/cam01")] = (404, {"code": "not_found", "message": "no such camera",
                                                                 "request_id": "x"})
        response = hub.request("PATCH", f"{API}/cameras/cam01", json={"name": "Porch"})
        assert (response.status_code, response.json()["code"]) == (404, "not_found")
        assert response.json()["message"] == "no such camera"
