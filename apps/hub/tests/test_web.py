"""The web build, the content security policy and the error body of the API."""

import pytest

from tests.conftest import PASSWORD, make_config, running


@pytest.fixture
def web(tmp_path, pki):
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<!doctype html><title>Watchpost</title><script type=module src=/assets/app.js></script>")
    (dist / "assets" / "app.js").write_text("console.log(1)")
    (dist / "assets" / "app.css").write_text("body{}")
    (tmp_path / "secret.txt").write_text("outside the build")
    config = make_config(tmp_path, pki, web_dist=dist)
    with running(config) as (app, browser):
        assert browser.setup(config).status_code == 201
        yield browser


def test_index_and_spa_fallback(web):
    for path in ("/", "/live", "/cameras/cam01", "/setup"):
        response = web.get(path)
        assert response.status_code == 200 and "<title>Watchpost</title>" in response.text, path
        assert response.headers["content-type"].startswith("text/html")
        assert response.headers["cache-control"] == "no-cache"


def test_assets_are_typed_and_cached(web):
    js = web.get("/assets/app.js")
    assert js.status_code == 200 and js.headers["content-type"].startswith("text/javascript")
    assert "immutable" in js.headers["cache-control"]
    assert web.get("/assets/app.css").headers["content-type"].startswith("text/css")
    assert web.get("/assets/missing.js").status_code == 404   # a missing file is not a page
    assert web.get("/favicon.ico").status_code == 404


@pytest.mark.parametrize("path", ["/../secret.txt", "/assets/../../secret.txt", "/%2e%2e/secret.txt",
                                  "/assets/%2e%2e/%2e%2e/secret.txt", "/..%2fsecret.txt"])
def test_files_outside_the_build_are_not_served(web, path):
    response = web.get(path)
    assert "outside the build" not in response.text


def test_strict_headers_on_every_answer(web):
    for path in ("/", "/api/v1/health", "/api/v1/me", "/assets/app.js", "/nope"):
        headers = web.get(path).headers
        csp = headers["content-security-policy"]
        assert "default-src 'none'" in csp and "script-src 'self'" in csp and "frame-ancestors 'none'" in csp
        assert "unsafe-eval" not in csp and "script-src 'unsafe-inline'" not in csp
        assert headers["x-content-type-options"] == "nosniff" and headers["x-frame-options"] == "DENY"
        assert "strict-transport-security" in headers and headers["referrer-policy"] == "no-referrer"
    assert web.get("/api/v1/me").headers["cache-control"] == "no-store"


def test_api_paths_never_fall_back_to_the_web_page(web):
    response = web.get("/api/v1/nothing-here")
    assert response.status_code == 404 and response.headers["content-type"] == "application/json"
    assert set(response.json()) == {"code", "message", "request_id"}
    assert response.json()["request_id"] == response.headers["x-request-id"]


def test_operations_outside_the_first_release_return_501_with_the_error_body(web):
    for method, path in (("GET", "/api/v1/setup"), ("GET", "/api/v1/nodes/n1/metrics"), ("POST", "/api/v1/exports"),
                         ("DELETE", "/api/v1/users/6a1f0c5e-3f0e-4c35-9b53-0d0d0d0d0d0d/totp"), ("GET", "/api/v1/events")):
        response = web.request(method, path, json={} if method != "GET" else None)
        assert response.status_code == 501, (method, path)
        assert response.json()["code"] == "not_implemented" and set(response.json()) == {"code", "message", "request_id"}


def test_malformed_requests_get_the_error_body(web):
    response = web.post("/api/v1/session", json={"user_name": "UPPER", "password": "x"})
    assert response.status_code == 400 and response.json()["code"] == "invalid_request"
    assert web.get("/api/v1/health").json() == {"ready": True}
    about = web.get("/api/v1/about").json()
    assert about["name"] == "Watchpost" and about["license"] == "AGPL-3.0-or-later" and about["source_url"].startswith("https://")


def test_without_a_web_build_the_root_is_a_json_404(tmp_path, pki):
    with running(make_config(tmp_path, pki)) as (_app, browser):
        response = browser.get("/")
        assert response.status_code == 404 and response.json()["code"] == "web_not_built"
