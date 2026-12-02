"""File modes, request size, the forwarded client address, the still cache and the sign-out audit."""

import os
import stat

import pytest
from fastapi.testclient import TestClient

from tests.conftest import ORIGIN, PASSWORD, Browser, make_config, running
from picket_hub.app import MAX_BODY_BYTES, create_app
from picket_hub.config import CameraConfig, LiveConfig
from picket_hub.live import STILL_TTL, LiveManager

API = "/api/v1"


def mode(path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def test_state_is_private_under_a_permissive_umask(tmp_path, pki):
    old = os.umask(0o022)
    try:
        config = make_config(tmp_path, pki)
        with running(config):
            assert mode(config.data_dir) == 0o700
            assert mode(config.data_dir / "hub.sqlite3") == 0o600
            assert mode(config.data_dir / "setup-token") == 0o600
            for name in os.listdir(config.data_dir):
                assert mode(config.data_dir / name) & 0o077 == 0, name
    finally:
        os.umask(old)


def test_an_oversized_body_is_refused_before_it_is_parsed(tmp_path, pki):
    config = make_config(tmp_path, pki)
    with running(config) as (_app, browser):
        big = b'{"user_name": "owner", "password": "' + b"x" * MAX_BODY_BYTES + b'"}'
        response = browser.post(f"{API}/session", content=big, headers={"Content-Type": "application/json"})
        assert response.status_code == 413
        assert response.json()["code"] == "payload_too_large"

        def chunks():
            yield b'{"user_name": "owner", '
            yield b'"password": "x"}'
        response = browser.post(f"{API}/session", content=chunks(), headers={"Content-Type": "application/json"})
        assert response.status_code == 411


def test_clients_behind_a_loopback_proxy_are_throttled_apart(tmp_path, pki):
    """`tailscale serve` on the hub host connects from loopback and names the client in
    X-Forwarded-For. One client's failed sign-ins must not lock the others out."""
    config = make_config(tmp_path, pki)
    assert config.trust_forwarded_for is False
    app = create_app(config)
    with TestClient(app, base_url=ORIGIN, client=("127.0.0.1", 40000)) as client:
        browser = Browser(client)
        assert browser.setup(config).status_code == 201
        for n in range(5):
            wrong = browser.post(f"{API}/session", json={"user_name": f"guess{n}", "password": "wrong"},
                                 headers={"X-Forwarded-For": "198.51.100.9"})
            assert wrong.status_code == 401
        locked = browser.post(f"{API}/session", json={"user_name": "guess9", "password": "wrong"},
                              headers={"X-Forwarded-For": "198.51.100.9"})
        assert locked.status_code == 429
        assert browser.sign_in("owner").status_code == 200   # no header: the loopback key itself
        other = browser.post(f"{API}/session", json={"user_name": "owner", "password": "wrong"},
                             headers={"X-Forwarded-For": "203.0.113.5, 198.51.100.7"})
        assert other.status_code == 401   # judged by the last hop, which the proxy wrote


def test_a_direct_client_cannot_name_its_own_address(tmp_path, pki):
    config = make_config(tmp_path, pki)
    app = create_app(config)
    with TestClient(app, base_url=ORIGIN, client=("192.0.2.10", 40000)) as client:
        browser = Browser(client)
        for n in range(5):
            browser.post(f"{API}/session", json={"user_name": f"guess{n}", "password": "wrong"},
                         headers={"X-Forwarded-For": f"198.51.100.{n}"})
        locked = browser.post(f"{API}/session", json={"user_name": "guess9", "password": "wrong"},
                              headers={"X-Forwarded-For": "198.51.100.99"})
        assert locked.status_code == 429


def test_the_still_cache_drops_expired_frames(tmp_path):
    clock = [0.0]
    live = LiveManager(tmp_path / "live", lambda _id: CameraConfig("cam01", "Front", "rtsp://127.0.0.1:9/x"), None,
                       LiveConfig(), clock=lambda: clock[0])
    for width in range(64, 164):
        live.remember_still(("cam01", width), b"\xff\xd8" + bytes(8))
    assert len(live._stills) == 100
    clock[0] = STILL_TTL + 1
    live.remember_still(("cam01", 640), b"\xff\xd8" + bytes(8))
    assert list(live._stills) == [("cam01", 640)]


def test_sign_out_is_audited(tmp_path, pki):
    config = make_config(tmp_path, pki)
    with running(config) as (app, browser):
        assert browser.setup(config).status_code == 201
        assert browser.delete(f"{API}/session").status_code == 204
        assert browser.sign_in("owner").status_code == 200
        actions = [e["action"] for e in browser.get(f"{API}/audit").json()["entries"]]
        assert "session.sign_out" in actions


def _via_proxy(tmp_path, pki):
    config = make_config(tmp_path, pki)
    app = create_app(config)
    return config, TestClient(app, base_url=ORIGIN, client=("127.0.0.1", 40000))


def _wrong(browser, user, address):
    return browser.post(f"{API}/session", json={"user_name": user, "password": "wrong"},
                        headers={"X-Forwarded-For": address})


def test_one_address_cannot_lock_a_known_user_out_from_other_addresses(tmp_path, pki):
    config, client = _via_proxy(tmp_path, pki)
    with client:
        browser = Browser(client)
        assert browser.setup(config).status_code == 201
        for _ in range(5):
            assert _wrong(browser, "owner", "198.51.100.1").status_code == 401
        assert _wrong(browser, "owner", "198.51.100.1").status_code == 429
        right = browser.post(f"{API}/session", json={"user_name": "owner", "password": PASSWORD},
                             headers={"X-Forwarded-For": "198.51.100.1"})
        assert right.status_code == 429   # the attacker's own pair stays locked
        other = browser.post(f"{API}/session", json={"user_name": "owner", "password": PASSWORD},
                             headers={"X-Forwarded-For": "203.0.113.7"})
        assert other.status_code == 200   # another address still signs in


def test_the_per_address_limit_still_covers_many_user_names(tmp_path, pki):
    config, client = _via_proxy(tmp_path, pki)
    with client:
        browser = Browser(client)
        assert browser.setup(config).status_code == 201
        for n in range(5):
            assert _wrong(browser, f"guess{n}", "198.51.100.2").status_code == 401
        assert _wrong(browser, "owner", "198.51.100.2").status_code == 429


def test_guessing_spread_over_addresses_hits_the_per_user_cap(tmp_path, pki):
    config, client = _via_proxy(tmp_path, pki)
    with client:
        browser = Browser(client)
        assert browser.setup(config).status_code == 201
        for n in range(50):
            assert _wrong(browser, "owner", f"192.0.2.{n + 1}").status_code == 401
        # Every address that took part is refused, even with the right password.
        capped = browser.post(f"{API}/session", json={"user_name": "owner", "password": PASSWORD},
                              headers={"X-Forwarded-For": "192.0.2.7"})
        assert capped.status_code == 429 and int(capped.headers["retry-after"]) > 0
        # A new address gets one try; after its first failure it is refused as well.
        assert _wrong(browser, "owner", "192.0.2.150").status_code == 401
        assert _wrong(browser, "owner", "192.0.2.150").status_code == 429
        assert _wrong(browser, "someone-else", "192.0.2.201").status_code == 401   # other names are unaffected


def test_the_per_user_cap_does_not_lock_the_owner_out_from_a_clean_address(tmp_path, pki):
    config, client = _via_proxy(tmp_path, pki)
    with client:
        browser = Browser(client)
        assert browser.setup(config).status_code == 201
        for n in range(50):
            assert _wrong(browser, "owner", f"192.0.2.{n + 1}").status_code == 401
        owner = browser.post(f"{API}/session", json={"user_name": "owner", "password": PASSWORD},
                             headers={"X-Forwarded-For": "203.0.113.9"})
        assert owner.status_code == 200
