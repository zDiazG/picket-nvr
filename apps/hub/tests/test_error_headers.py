from fastapi.testclient import TestClient

from picket_hub.app import create_app
from tests.conftest import ORIGIN, make_config


def test_an_unhandled_error_still_carries_the_security_headers(tmp_path, pki):
    app = create_app(make_config(tmp_path, pki))

    def crash():
        raise RuntimeError("boom")

    app.add_api_route("/api/v1/test-crash", crash, methods=["GET"])
    app.router.routes.insert(0, app.router.routes.pop())   # ahead of the web interface's catch-all

    with TestClient(app, base_url=ORIGIN, raise_server_exceptions=False) as client:
        response = client.get("/api/v1/test-crash")
    assert response.status_code == 500
    assert response.json()["code"] == "internal_error"
    assert "script-src 'self'" in response.headers.get("content-security-policy", "")
    assert response.headers.get("x-content-type-options") == "nosniff"
    assert response.headers.get("x-frame-options") == "DENY"
    assert response.headers.get("cache-control") == "no-store"
    assert response.headers.get("x-request-id")
