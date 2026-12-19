"""Account avatars (contract 0.9.0 additions, `/me/avatar` and `/users/{user_id}/avatar`).

An avatar is either a generated design, chosen in the browser from a style and a seed (the string
`generated:<style>:<seed>` is all the hub stores), or an uploaded image. An uploaded image is one row in
`user_avatars`: a square WebP or JPEG no larger than 512 px a side and 256 KB. The browser crops and encodes
the image before it is sent; the hub checks the bytes it receives: the magic number, the declared type and
the dimensions read from the header. It never decodes the picture.

`avatar` in the user's settings is `null` (the default generated design), `image`, or a generated design.
`image` needs a stored picture. Removing the picture, or choosing a design, deletes the stored picture.
"""

import hashlib
import json
import struct
import time
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.responses import Response
from pydantic import StringConstraints

from .db import Database

MAX_BYTES = 256 * 1024
MAX_SIDE = 512
MIME_WEBP = "image/webp"
MIME_JPEG = "image/jpeg"
# Generated designs the browser draws. A new style is a contract change.
STYLES = ("mosaic", "shapes", "rings", "orb")
AVATAR_PATTERN = r"^(image|generated:(mosaic|shapes|rings|orb):[a-z0-9]{1,12})$"
AvatarValue = Annotated[str, StringConstraints(pattern=AVATAR_PATTERN)]

# JPEG frame markers that carry the picture size (SOF0-SOF15 without DHT, JPG and DAC).
_SOF = {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}


def inspect_image(data: bytes) -> tuple[str, int, int] | None:
    """The type and the size of a WebP or JPEG picture, read from its header; None for anything else."""
    if len(data) >= 30 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return _webp(data)
    if len(data) >= 4 and data[:3] == b"\xff\xd8\xff":
        return _jpeg(data)
    return None


def _webp(data: bytes) -> tuple[str, int, int] | None:
    chunk = data[12:16]
    if chunk == b"VP8 " and data[23:26] == b"\x9d\x01\x2a":
        width, height = struct.unpack("<HH", data[26:30])
        return MIME_WEBP, width & 0x3FFF, height & 0x3FFF
    if chunk == b"VP8L" and data[20:21] == b"\x2f":
        value = int.from_bytes(data[21:25], "little")
        return MIME_WEBP, (value & 0x3FFF) + 1, ((value >> 14) & 0x3FFF) + 1
    if chunk == b"VP8X":
        width = 1 + int.from_bytes(data[24:27], "little")
        height = 1 + int.from_bytes(data[27:30], "little")
        return MIME_WEBP, width, height
    return None


def _jpeg(data: bytes) -> tuple[str, int, int] | None:
    i = 2
    while i + 4 <= len(data):
        if data[i] != 0xFF:
            return None
        marker = data[i + 1]
        if marker == 0xFF:          # fill byte
            i += 1
            continue
        if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:   # standalone markers carry no length
            i += 2
            continue
        if marker == 0xD9:          # end of image before a frame header
            return None
        length = struct.unpack(">H", data[i + 2:i + 4])[0]
        if marker in _SOF:
            if i + 9 > len(data):
                return None
            height, width = struct.unpack(">HH", data[i + 5:i + 9])
            return MIME_JPEG, width, height
        i += 2 + length
    return None


class Avatars:
    """The uploaded pictures, one per user."""

    def __init__(self, db: Database, now=time.time) -> None:
        self.db, self.now = db, now

    def get(self, user_id: str) -> tuple[str, bytes] | None:
        with self.db.connect() as conn:
            row = conn.execute("SELECT mime, bytes FROM user_avatars WHERE user_id=?", (user_id,)).fetchone()
        return (row["mime"], bytes(row["bytes"])) if row else None

    def put(self, user_id: str, mime: str, data: bytes) -> None:
        stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.now()))
        with self.db.connect() as conn:
            conn.execute("INSERT INTO user_avatars(user_id, mime, bytes, updated_utc) VALUES (?,?,?,?) "
                         "ON CONFLICT(user_id) DO UPDATE SET mime=excluded.mime, bytes=excluded.bytes, "
                         "updated_utc=excluded.updated_utc", (user_id, mime, data, stamp))

    def delete(self, user_id: str) -> None:
        with self.db.connect() as conn:
            conn.execute("DELETE FROM user_avatars WHERE user_id=?", (user_id,))


def avatar_routes(api: APIRouter, *, hub_ref, ApiError, SessionDep, Session, client_key) -> None:
    def require_admin(session: SessionDep):
        if not session.user.is_admin:
            raise ApiError(403, "forbidden", "this needs the admin role")
        return session

    AdminDep = Annotated[Session, Depends(require_admin)]

    def settings_after(hub, user_id: str, avatar: str | None) -> dict:
        document = hub.preferences.user(user_id)
        document["avatar"] = avatar
        hub.preferences.put_user(user_id, document)
        return hub.preferences.user(user_id)

    @api.get("/me/avatar")
    def get_my_avatar(request: Request, session: SessionDep):
        return _picture(hub_ref().avatars.get(session.user.id), request)

    @api.put("/me/avatar")
    async def put_my_avatar(request: Request, session: SessionDep):
        hub = hub_ref()
        mime = request.headers.get("content-type", "").split(";")[0].strip().lower()
        if mime not in (MIME_WEBP, MIME_JPEG):
            raise ApiError(415, "unsupported_media_type", "send the picture as image/webp or image/jpeg")
        data = await request.body()
        found = inspect_image(data)
        if found is None or found[0] != mime:
            raise ApiError(422, "invalid_avatar", "the body is not a WebP or JPEG picture of that type")
        _, width, height = found
        if width != height:
            raise ApiError(422, "avatar_not_square", "the picture must be square", extra={"width": width, "height": height})
        if width > MAX_SIDE or height > MAX_SIDE or width < 1:
            raise ApiError(422, "avatar_too_large", f"the picture may be at most {MAX_SIDE} px a side")
        if len(data) > MAX_BYTES:
            raise ApiError(413, "payload_too_large", "the picture is larger than 256 KB")
        hub.avatars.put(session.user.id, mime, data)
        document = settings_after(hub, session.user.id, "image")
        hub.accounts.audit("avatar.change", "success", actor=session.user, address=client_key(request),
                           target=("user", session.user.id), request_id=request.state.request_id)
        return document

    @api.delete("/me/avatar")
    def delete_my_avatar(request: Request, session: SessionDep):
        hub = hub_ref()
        hub.avatars.delete(session.user.id)
        document = settings_after(hub, session.user.id, None)
        hub.accounts.audit("avatar.change", "success", actor=session.user, address=client_key(request),
                           target=("user", session.user.id), request_id=request.state.request_id)
        return document

    @api.get("/users/{user_id}/avatar")
    def get_user_avatar(user_id: str, request: Request, _admin: AdminDep):
        return _picture(hub_ref().avatars.get(user_id), request)


def _picture(found: tuple[str, bytes] | None, request: Request) -> Response:
    if found is None:
        return Response(status_code=404, content=json.dumps({"code": "not_found", "message": "no picture"}),
                        media_type="application/json")
    mime, data = found
    etag = '"' + hashlib.sha256(data).hexdigest()[:24] + '"'
    headers = {"ETag": etag, "Cache-Control": "private, no-cache"}
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers=headers)
    return Response(content=data, media_type=mime, headers=headers)

