"""A small emergency-page environment for tests: media root, index, accounts, fake requests."""

from __future__ import annotations

import hashlib
import tempfile
import unittest
from pathlib import Path
from urllib.parse import urlencode

from watchpost_storage.accounts import AccountStore
from watchpost_storage.emergency import COOKIE, EmergencyApp, Request
from watchpost_storage.index import Index
from watchpost_storage.ids import uuid7

ORIGIN = "https://storage.example.test:8443"
PASSWORD = "correct horse battery"
IP = "192.0.2.5"


def make_request(method: str, path: str, *, query: dict | None = None, cookie: str | None = None,
                 form: dict | None = None, json_body: bytes | None = None, headers: dict | None = None,
                 origin: str | None = ORIGIN, csrf: str | None = None, ip: str = IP) -> Request:
    head = {"host": "storage.example.test:8443"}
    if origin and method == "POST":
        head["origin"] = origin
    if cookie:
        head["cookie"] = f"{COOKIE}={cookie}"
    if csrf:
        head["x-csrf-token"] = csrf
    body = b""
    if form is not None:
        body = urlencode(form).encode()
        head["content-type"] = "application/x-www-form-urlencoded"
    if json_body is not None:
        body = json_body
        head["content-type"] = "application/json"
    head.update({k.lower(): v for k, v in (headers or {}).items()})
    return Request(method, path, query or {}, head, body, ip)


def cookie_of(response) -> str | None:
    value = response.header("Set-Cookie") or ""
    name, _, rest = value.partition("=")
    return rest.split(";")[0] if name == COOKIE else None


class EmergencyCase(unittest.TestCase):
    cameras = {"cam01": "Front door", "cam02": "Garage"}

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.root = self.dir / "media"
        self.root.mkdir()
        self.outside = self.dir / "outside.mp4"
        self.outside.write_bytes(b"secret outside the media root")
        self.index = Index(self.dir / "index.sqlite3")
        self.addCleanup(self.index.close)
        self.store = AccountStore(self.dir / "accounts.sqlite3", scrypt_n=2**4)
        self.store.create_account("ana", PASSWORD, "operator")
        self.store.create_account("vic", PASSWORD, "viewer", cameras=["cam02"])
        self.app = self.make_app()

    def make_app(self, **kw) -> EmergencyApp:
        return EmergencyApp(self.store, self.index, self.root, self.cameras, allowed_origins=[ORIGIN], **kw)

    def add_segment(self, camera: str, start: str, end: str, data: bytes | None = None, *,
                    relative: str | None = None, integrity: str = "verified", size: int | None = None,
                    write: bool = True) -> str:
        segment_id = uuid7()
        data = data if data is not None else bytes(range(256)) * 4
        relative = relative or f"continuous/{camera}/{start[:4]}/{start[5:7]}/{start[8:10]}/{segment_id}.mp4"
        path = self.root / relative
        if write:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        self.index.add_sidecar({
            "segment_id": segment_id, "camera_id": camera, "kind": "continuous", "relative_path": relative,
            "start_utc": start, "end_utc": end, "duration_ms": 60000,
            "byte_length": len(data) if size is None else size, "sha256": hashlib.sha256(data).hexdigest()})
        if integrity != "verified":
            with self.index.lock, self.index.db:
                self.index.db.execute("UPDATE segments SET integrity=? WHERE segment_id=?", (integrity, segment_id))
        return segment_id

    def sign_in(self, username: str = "ana", password: str = PASSWORD, ip: str = IP, app=None):
        """Sign in through the handler. Returns (cookie token, csrf token)."""
        app = app or self.app
        response = app.dispatch(make_request("POST", "/emergency/signin", ip=ip,
                                             form={"username": username, "password": password}))
        self.assertEqual(response.status, 303, response.read_all())
        token = cookie_of(response)
        session = self.store.lookup_session(token, ip)
        return token, session.csrf

    def get(self, path: str, token: str | None, query: dict | None = None, headers: dict | None = None,
            method: str = "GET", app=None):
        return (app or self.app).dispatch(make_request(method, path, query=query, cookie=token, headers=headers))
