from __future__ import annotations

import os
import shutil
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from tests.harness.media import ffmpeg_available, make_fragmented_mp4
from tests.harness.pki import Authority, openssl_available
from tests.harness.stub_storage import BASE, StubStorage, new_media_id
from watchpost_hub import config as config_module
from watchpost_hub.app import create_app

ORIGIN = "https://hub.test"
PASSWORD = "correct horse battery"


def require(tool: str, available: bool) -> None:
    if available:
        return
    if os.environ.get(f"WATCHPOST_REQUIRE_{tool.upper()}") == "1":
        pytest.fail(f"{tool} is required here (WATCHPOST_REQUIRE_{tool.upper()}=1)")
    pytest.skip(f"{tool} is not installed")


@pytest.fixture(scope="session")
def need_ffmpeg() -> None:
    require("ffmpeg", ffmpeg_available())


@pytest.fixture(scope="session")
def need_openssl() -> None:
    require("openssl", openssl_available())


@dataclass
class Pki:
    ca: Path
    hub_cert: Path
    hub_key: Path
    server_cert: Path
    server_key: Path
    authority: Authority


@pytest.fixture(scope="session")
def pki(need_openssl, tmp_path_factory) -> Pki:
    authority = Authority(tmp_path_factory.mktemp("pki"))
    hub_cert, hub_key = authority.issue("hub", "hub-test", usage="clientAuth")
    server_cert, server_key = authority.issue("storage", "storage-test", usage="serverAuth")
    return Pki(authority.certificate, hub_cert, hub_key, server_cert, server_key, authority)


@dataclass
class Media:
    files: dict[str, Path]
    intervals: list[dict]
    recorded: list[str]      # media IDs of the verified segments, in time order
    uncertain: str


@pytest.fixture(scope="session")
def media(need_ffmpeg, tmp_path_factory) -> Media:
    folder = tmp_path_factory.mktemp("segments")
    files, ids = {}, [new_media_id() for _ in range(5)]
    for media_id in ids:
        files[media_id] = make_fragmented_mp4(folder / f"{media_id}.mp4", seconds=3.0)
    a, b, uncertain = ids[:3], ids[3], ids[4]
    intervals = [
        {"start": BASE, "end": BASE + timedelta(seconds=9), "state": "recorded", "media_ids": a},
        {"start": BASE + timedelta(seconds=9), "end": BASE + timedelta(seconds=60), "state": "gap"},
        {"start": BASE + timedelta(seconds=60), "end": BASE + timedelta(seconds=63), "state": "uncertain",
         "media_ids": [uncertain]},
        {"start": BASE + timedelta(seconds=63), "end": BASE + timedelta(seconds=120), "state": "gap"},
        {"start": BASE + timedelta(seconds=120), "end": BASE + timedelta(seconds=123), "state": "recorded",
         "media_ids": [b]},
    ]
    return Media(files, intervals, a + [b], uncertain)


@pytest.fixture
def storage(pki, media):
    with StubStorage(pki.server_cert, pki.server_key, pki.ca, media.files, media.intervals) as stub:
        yield stub


def make_config(tmp_path: Path, pki: Pki | None, storage_url: str = "https://127.0.0.1:9", rtsp: str = "rtsp://127.0.0.1:9/x",
                web_dist: Path | None = None, node_id: str = "storage-test", **overrides) -> config_module.Config:
    ca = pki.ca if pki else tmp_path / "ca.crt"
    data = {
        "listen": {"host": "127.0.0.1", "port": 18800},
        "data_dir": str(tmp_path / "data"),
        "public_origin": ORIGIN,
        "storage": {"base_url": storage_url, "node_id": node_id,
                    "client_cert": str(pki.hub_cert if pki else tmp_path / "hub.crt"),
                    "client_key": str(pki.hub_key if pki else tmp_path / "hub.key"), "ca": str(ca)},
        "cameras": [{"id": "cam01", "name": "Front door", "restream_url": rtsp},
                    {"id": "cam02", "name": "Garage", "restream_url": rtsp}],
        "live": {"idle_stop_seconds": 3, "session_ttl_seconds": 20, "start_timeout_seconds": 20},
    }
    if web_dist:
        data["web_dist"] = str(web_dist)
    for key, value in overrides.items():
        data[key] = {**data.get(key, {}), **value} if isinstance(value, dict) else value
    return config_module.parse(data, tmp_path)


class Browser:
    """A client that behaves like the web app: sends Origin and the CSRF token on writes."""

    def __init__(self, client: TestClient) -> None:
        self.client, self.csrf = client, None

    def request(self, method: str, url: str, *, csrf: bool = True, origin: str | None = ORIGIN, headers=None, **kw):
        headers = dict(headers or {})
        if origin and method not in ("GET", "HEAD"):
            headers.setdefault("Origin", origin)
        if csrf and self.csrf and method not in ("GET", "HEAD"):
            headers.setdefault("X-CSRF-Token", self.csrf)
        return self.client.request(method, url, headers=headers, **kw)

    def get(self, url, **kw):
        return self.request("GET", url, **kw)

    def post(self, url, **kw):
        return self.request("POST", url, **kw)

    def delete(self, url, **kw):
        return self.request("DELETE", url, **kw)

    def setup(self, config, user: str = "owner", password: str = PASSWORD, **extra):
        """POST /setup/admin with the token the hub wrote to its data directory."""
        token = (config.data_dir / "setup-token").read_text().strip()
        body = {"setup_token": token, "user_name": user, "email": f"{user}@example.org", "password": password, **extra}
        response = self.post("/api/v1/setup/admin", json=body)
        if response.status_code == 201:
            self.csrf = response.json()["csrf_token"]
        return response

    def sign_in(self, user: str, password: str = PASSWORD):
        response = self.post("/api/v1/session", json={"user_name": user, "password": password})
        if response.status_code == 200:
            self.csrf = response.json()["csrf_token"]
        return response


@contextmanager
def running(config: config_module.Config):
    app = create_app(config)
    with TestClient(app, base_url=ORIGIN) as client:
        yield app, Browser(client)


@pytest.fixture
def hub(tmp_path, pki, storage):
    """A running hub wired to the stub storage, with an admin signed in."""
    config = make_config(tmp_path, pki, storage.url)
    with running(config) as (app, browser):
        response = browser.setup(config)
        assert response.status_code == 201, response.text
        browser.app = app
        browser.config = config
        yield browser
