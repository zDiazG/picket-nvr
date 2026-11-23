"""Validation and storage endpoint for Hub-managed emergency identities."""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import stat
import time
from pathlib import Path

from . import accounts
from .server import ApiError, Request, Response, Router

MAX_SNAPSHOT_BYTES = 1 << 20
MAX_VALIDITY_SECONDS = 24 * 60 * 60
USERNAME = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
CAMERA = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")
SIGNATURE = re.compile(r"^[0-9a-f]{64}$")
USER_ID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


def _canonical(payload: dict) -> bytes:
    signed = {key: value for key, value in payload.items() if key != "signature"}
    return json.dumps(signed, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def validate_snapshot(payload: object, key: bytes, now: int | None = None) -> dict:
    if not isinstance(payload, dict) or set(payload) != {
            "schema", "generation", "issued_at", "expires_at", "accounts", "signature"}:
        raise ValueError("invalid snapshot shape")
    if type(payload["schema"]) is not int or payload["schema"] != 1 \
            or any(type(payload[name]) is not int for name in
                                    ("generation", "issued_at", "expires_at")):
        raise ValueError("unsupported snapshot fields")
    now = int(time.time()) if now is None else now
    if payload["generation"] < 1 or payload["generation"] > 9_223_372_036_854_775_807 \
            or payload["issued_at"] > now + 60 or payload["expires_at"] <= now \
            or payload["expires_at"] - now > MAX_VALIDITY_SECONDS \
            or payload["expires_at"] <= payload["issued_at"] \
            or payload["expires_at"] - payload["issued_at"] > MAX_VALIDITY_SECONDS:
        raise ValueError("snapshot validity is invalid")
    if not isinstance(payload["signature"], str) or not SIGNATURE.fullmatch(payload["signature"]):
        raise ValueError("invalid snapshot signature")
    expected = hmac.new(key, _canonical(payload), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, payload["signature"]):
        raise ValueError("snapshot signature mismatch")
    items = payload["accounts"]
    if not isinstance(items, list) or len(items) > 1000:
        raise ValueError("invalid account list")
    names: set[str] = set()
    user_ids: set[str] = set()
    for account in items:
        if not isinstance(account, dict) or set(account) != {"user_id", "user_name", "verifier", "role", "grants"}:
            raise ValueError("invalid account record")
        user_id, name, verifier, role, grants = (account["user_id"], account["user_name"], account["verifier"],
                                        account["role"], account["grants"])
        if not isinstance(user_id, str) or not USER_ID.fullmatch(user_id) or user_id in user_ids:
            raise ValueError("invalid account ID")
        user_ids.add(user_id)
        if not isinstance(name, str) or not USERNAME.fullmatch(name) or name in names:
            raise ValueError("invalid or duplicate account name")
        names.add(name)
        if not isinstance(verifier, str) or not re.fullmatch(
                r"scrypt:32768:8:1:[A-Za-z0-9_-]{22}:[A-Za-z0-9_-]{43}", verifier):
            raise ValueError("invalid password verifier")
        if role not in ("admin", "viewer") or not isinstance(grants, list) or len(grants) > 64:
            raise ValueError("invalid account permissions")
        cameras: set[str] = set()
        for grant in grants:
            if not isinstance(grant, dict) or set(grant) != {"camera_id", "actions"}:
                raise ValueError("invalid camera grant")
            camera, actions = grant["camera_id"], grant["actions"]
            if not isinstance(camera, str) or not CAMERA.fullmatch(camera) or camera in cameras:
                raise ValueError("invalid or duplicate camera grant")
            cameras.add(camera)
            if not isinstance(actions, list) or not actions or not all(
                    isinstance(action, str) and action in {"view_live", "view_archive", "ptz"}
                    for action in actions) or len(actions) != len(set(actions)):
                raise ValueError("invalid actions")
    return payload


def _key(service) -> bytes:
    directory = service.credentials_dir
    if directory is None:
        raise ApiError(503, "identity_sync_unavailable", "identity synchronization is not configured")
    path = Path(directory) / "hub-identity-hmac"
    try:
        info = path.lstat()
        # systemd may expose credentials as 0440 to the service group.
        if not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) & 0o037:
            raise OSError("unsafe credential file")
        key = path.read_bytes()
    except OSError:
        raise ApiError(503, "identity_sync_unavailable", "identity synchronization is not configured") from None
    if len(key) < 32 or len(key) > 128:
        raise ApiError(503, "identity_sync_unavailable", "identity synchronization is not configured")
    return key.rstrip(b"\n")


def update_emergency_identities(request: Request) -> Response:
    if request.peer is None or request.peer.role != "hub":
        raise ApiError(401, "unauthorized", "the hub identity is required")
    try:
        payload = validate_snapshot(request.json(), _key(request.context.service))
        emergency = request.context.service.emergency
        if emergency is None:
            raise ApiError(503, "identity_sync_unavailable", "emergency account storage is unavailable")
        emergency.accounts.replace_federated_snapshot(payload)
    except ApiError:
        raise
    except accounts.IdentitySnapshotConflict as exc:
        raise ApiError(409, "identity_snapshot_conflict", str(exc)) from None
    except (ValueError, accounts.AccountError) as exc:
        raise ApiError(400, "invalid_identity_snapshot", str(exc)) from None
    return Response(200, {"generation": payload["generation"], "expires_at": payload["expires_at"]})


def register_identity_route(router: Router) -> None:
    router.add("PUT", "/v1/emergency-identities", update_emergency_identities, roles=("hub",),
               max_body=MAX_SNAPSHOT_BYTES)
