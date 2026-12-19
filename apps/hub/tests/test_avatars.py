"""Account avatars: the picture checks, the upload routes and the settings that name them (contract 0.9.0)."""

import sqlite3
import struct
from contextlib import closing

import pytest
from fastapi.testclient import TestClient

from picket_hub import avatars
from tests.conftest import ORIGIN, PASSWORD, Browser, make_config, running

API = "/api/v1"


def webp_lossy(width: int, height: int) -> bytes:
    """A WebP header with the VP8 frame size; the picture data is not needed to read the size."""
    frame = b"\x00\x00\x00" + b"\x9d\x01\x2a" + struct.pack("<HH", width, height)
    body = b"WEBP" + b"VP8 " + struct.pack("<I", len(frame)) + frame
    return b"RIFF" + struct.pack("<I", len(body)) + body


def webp_extended(width: int, height: int) -> bytes:
    payload = b"\x00\x00\x00\x00" + (width - 1).to_bytes(3, "little") + (height - 1).to_bytes(3, "little")
    body = b"WEBP" + b"VP8X" + struct.pack("<I", len(payload)) + payload
    return b"RIFF" + struct.pack("<I", len(body)) + body + b"\x00" * 8


def jpeg(width: int, height: int) -> bytes:
    app0 = b"\xff\xe0" + struct.pack(">H", 16) + b"JFIF\x00" + b"\x01\x01\x00\x00\x01\x00\x01\x00\x00"
    sof = b"\xff\xc0" + struct.pack(">HBHH", 11, 8, height, width) + b"\x03\x01\x22\x00\x02\x11\x01\x03\x11\x01"
    return b"\xff\xd8" + app0 + sof + b"\xff\xd9"


def test_the_header_gives_the_type_and_size_of_each_format():
    assert avatars.inspect_image(webp_lossy(256, 256)) == ("image/webp", 256, 256)
    assert avatars.inspect_image(webp_extended(300, 200)) == ("image/webp", 300, 200)
    assert avatars.inspect_image(jpeg(640, 480)) == ("image/jpeg", 640, 480)


def test_anything_else_is_not_a_picture():
    assert avatars.inspect_image(b"") is None
    assert avatars.inspect_image(b"<html>" + b"x" * 40) is None
    assert avatars.inspect_image(jpeg(64, 64)[:20]) is None       # cut before the frame header
    assert avatars.inspect_image(b"\x89PNG\r\n\x1a\n" + b"\x00" * 40) is None


@pytest.fixture
def owner(tmp_path, pki):
    config = make_config(tmp_path, pki)
    with running(config) as (app, browser):
        assert browser.setup(config).status_code == 201
        browser.app, browser.config = app, config
        yield browser


def upload(browser, body: bytes, content_type: str = "image/webp"):
    return browser.request("PUT", f"{API}/me/avatar", content=body, headers={"Content-Type": content_type})


def test_an_upload_is_stored_served_with_an_etag_and_becomes_the_avatar(owner):
    picture = webp_lossy(256, 256)
    response = upload(owner, picture)
    assert response.status_code == 200, response.text
    assert response.json()["avatar"] == "image"
    served = owner.get(f"{API}/me/avatar")
    assert served.status_code == 200 and served.content == picture
    assert served.headers["content-type"] == "image/webp"
    etag = served.headers["etag"]
    assert owner.get(f"{API}/me/avatar", headers={"If-None-Match": etag}).status_code == 304
    assert owner.get(f"{API}/me/settings").json()["avatar"] == "image"


def test_the_hub_refuses_what_is_not_a_square_picture_of_the_declared_type(owner):
    assert upload(owner, webp_lossy(256, 256), "image/png").status_code == 415
    assert upload(owner, jpeg(256, 256)).status_code == 422                      # JPEG bytes sent as WebP
    rectangle = upload(owner, webp_lossy(256, 128))
    assert rectangle.status_code == 422 and rectangle.json()["code"] == "avatar_not_square"
    large = upload(owner, webp_lossy(1024, 1024))
    assert large.status_code == 422 and large.json()["code"] == "avatar_too_large"
    assert upload(owner, b"not a picture at all").status_code == 422
    assert owner.get(f"{API}/me/avatar").status_code == 404


def test_a_body_above_256_kilobytes_is_refused_before_it_is_read(owner):
    response = upload(owner, webp_lossy(512, 512) + b"\x00" * (300 * 1024))
    assert response.status_code == 413


def test_image_needs_a_stored_picture_and_a_design_or_removal_deletes_it(owner):
    refused = owner.request("PUT", f"{API}/me/settings", json={"theme": None, "scale": None,
                            "camera_layout": {"group_id": None, "columns": None}, "avatar": "image"})
    assert refused.status_code == 422 and refused.json()["code"] == "avatar_missing"

    upload(owner, webp_lossy(128, 128))
    chosen = owner.request("PUT", f"{API}/me/settings", json={"theme": None, "scale": None,
                           "camera_layout": {"group_id": None, "columns": None}, "avatar": "generated:orb:k3x9"})
    assert chosen.status_code == 200 and chosen.json()["avatar"] == "generated:orb:k3x9"
    assert owner.get(f"{API}/me/avatar").status_code == 404                     # the design replaced the picture

    upload(owner, webp_lossy(128, 128))
    removed = owner.delete(f"{API}/me/avatar")
    assert removed.status_code == 200 and removed.json()["avatar"] is None
    assert owner.get(f"{API}/me/avatar").status_code == 404


def test_a_malformed_design_name_is_refused(owner):
    for value in ("generated:cube:abc", "generated:orb:", "preset:orb", "generated:orb:ABC"):
        response = owner.request("PUT", f"{API}/me/settings", json={"theme": None, "scale": None,
                                 "camera_layout": {"group_id": None, "columns": None}, "avatar": value})
        assert response.status_code == 400, value


def test_an_administrator_reads_a_viewers_picture_and_a_viewer_does_not(owner, tmp_path, pki):
    created = owner.post(f"{API}/users", json={"user_name": "viewer1", "email": "v@example.org", "roles": ["viewer"],
                                               "initial_password": "initial password 1"})
    viewer_id = created.json()["id"]
    other = Browser(TestClient(owner.app, base_url=ORIGIN))
    first = other.sign_in("viewer1", "initial password 1")
    other.client.put(f"{API}/me/password", headers={"Origin": ORIGIN, "X-CSRF-Token": first.json()["csrf_token"]},
                     json={"current_password": "initial password 1", "new_password": PASSWORD})
    assert other.sign_in("viewer1", PASSWORD).status_code == 200
    assert upload(other, webp_lossy(64, 64)).status_code == 200

    assert owner.get(f"{API}/users/{viewer_id}/avatar").status_code == 200
    assert other.get(f"{API}/users/{viewer_id}/avatar").status_code == 403
    assert owner.get(f"{API}/users/no-such-user/avatar").status_code == 404


def test_an_avatar_change_is_audited(owner):
    upload(owner, webp_lossy(64, 64))
    actions = [e["action"] for e in owner.get(f"{API}/audit").json()["entries"]]
    assert "avatar.change" in actions


def test_removing_the_account_removes_the_picture(owner):
    created = owner.post(f"{API}/users", json={"user_name": "gone1", "email": "g@example.org", "roles": ["viewer"],
                                               "initial_password": "initial password 1"})
    user_id = created.json()["id"]
    other = Browser(TestClient(owner.app, base_url=ORIGIN))
    first = other.sign_in("gone1", "initial password 1")
    other.client.put(f"{API}/me/password", headers={"Origin": ORIGIN, "X-CSRF-Token": first.json()["csrf_token"]},
                     json={"current_password": "initial password 1", "new_password": PASSWORD})
    other.sign_in("gone1", PASSWORD)
    upload(other, webp_lossy(64, 64))
    assert owner.delete(f"{API}/users/{user_id}").status_code in (200, 204)
    with closing(sqlite3.connect(owner.config.data_dir / "hub.sqlite3")) as conn:
        assert conn.execute("SELECT COUNT(*) FROM user_avatars WHERE user_id=?", (user_id,)).fetchone()[0] == 0
