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


def test_a_5xx_answer_is_logged_as_a_warning_without_the_query_string(tmp_path, pki, caplog):
    from fastapi.responses import JSONResponse

    app = create_app(make_config(tmp_path, pki))

    def unavailable():
        return JSONResponse({"code": "journal_unavailable"}, status_code=503)

    app.add_api_route("/api/v1/test-unavailable", unavailable, methods=["GET"])
    app.router.routes.insert(0, app.router.routes.pop())   # ahead of the web interface's catch-all

    caplog.set_level("WARNING", logger="picket_hub")
    with TestClient(app, base_url=ORIGIN, raise_server_exceptions=False) as client:
        response = client.get("/api/v1/test-unavailable?token=hunter2")
    assert response.status_code == 503
    lines = [r.getMessage() for r in caplog.records if r.levelname == "WARNING" and "status=503" in r.getMessage()]
    assert len(lines) == 1
    line = lines[0]
    assert "method=GET" in line
    assert "path='/api/v1/test-unavailable'" in line
    assert "duration_ms=" in line
    assert f"request={response.headers['x-request-id']}" in line
    assert "hunter2" not in line and "token=" not in line


def test_a_4xx_answer_is_not_logged_as_a_warning(tmp_path, pki, caplog):
    app = create_app(make_config(tmp_path, pki))

    caplog.set_level("WARNING", logger="picket_hub")
    with TestClient(app, base_url=ORIGIN, raise_server_exceptions=False) as client:
        response = client.get("/api/v1/no-such-route")
    assert response.status_code == 404
    assert not [r for r in caplog.records if "request answered status=" in r.getMessage()]
