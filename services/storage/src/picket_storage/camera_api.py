"""Camera management routes for the hub (contract 0.7.0, ADR-0028).

  POST  /v1/cameras                       create, apply, verify
  PATCH /v1/cameras/{camera}              change name, vendor, PTZ profile, address, profile, paths
  PUT   /v1/cameras/{camera}/credentials  replace the login, or reuse another camera's
  DELETE /v1/cameras/{camera}             remove a managed camera; recorded media stays
  POST  /v1/cameras/probe                 ONVIF profiles and PTZ; no stream is opened; a bare host
                                          is scanned for its ONVIF port first
  POST  /v1/cameras/discover              open ports of one host and what answers on them
  POST  /v1/cameras/test                  read one stream for a few seconds

Only the role ``hub`` may call them (403 ``forbidden`` otherwise).

Where things are written
------------------------
The service cannot write ``/etc`` (``ProtectSystem=strict``), so the API keeps its cameras in
``<state-dir>/config.d/90-ui.toml`` and its credential files in ``<state-dir>/credentials/``
(directory 0700, files 0600, owned by the service user). The drop-in holds whole camera
tables and is rewritten atomically; the previous generation stays next to it as
``90-ui.toml.prev``. A camera that an operator drop-in sorting after ``90-ui.toml`` defines is
pinned and refused with 409 ``defined_by_operator``. A camera from the main file can be
changed: the API copies its table whole into its drop-in, which then overrides it.

Apply and roll back
-------------------
A change is validated against the whole merged configuration before anything is written.
Then the credential file and the drop-in are written, the configuration is reloaded and
``Service.apply_cameras`` restarts only what changed. Unless the request sets ``verify`` to
false, the camera's loopback stream is read for a few seconds; when that fails, the previous
drop-in and credential file are put back, applied again, and the answer is 422
``stream_test_failed`` with ``rolled_back: true``. One change runs at a time (409
``change_in_progress``).

Secrets
-------
A password arrives in the request body, is written once to its file and is never logged,
returned or put into an exception message. ``use_login_of`` points the camera at the
credential name of another camera on this node; the secret is not sent again.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import secrets
import subprocess
import time
import tomllib
import urllib.parse
from pathlib import Path
from typing import Any, Callable

from . import cameras as commands, config as config_module, onvif, portscan, ptz_node as ptz_node_module
from .node_routes import IDENTIFIER, NodeContext
from .server import ApiError, Request, Response, Router

MAX_BODY_BYTES = 16 * 1024
VERIFY_SECONDS = 20.0         # how long a stream may take to answer after an apply
PROBE_READ_SECONDS = 3        # ffprobe read interval of one verification attempt
TEST_SECONDS_DEFAULT = 5
ADDRESS = re.compile(r"^[A-Za-z0-9.\-\[\]:]{1,253}\Z")
USERNAME = re.compile(r"^[^:\r\n]{1,128}\Z")
PASSWORD = re.compile(r"^[^\r\n]{1,256}\Z")
TOKEN = re.compile(r"^[A-Za-z0-9_.:-]{1,64}\Z")
DEFAULT_ONVIF_PORT = 80

Verifier = Callable[[str, float], tuple[bool, str]]


# -- request checks ------------------------------------------------------------------------

def _context(request: Request) -> NodeContext:
    if request.peer is None or request.peer.role != "hub":
        raise ApiError(403, "forbidden", "only the hub may manage cameras")
    context: NodeContext = request.context
    if context.service is None or getattr(context.service, "config_path", None) is None:
        raise ApiError(409, "not_managed", "this node was started without a configuration path to manage")
    return context


def _object(request: Request) -> dict:
    body = request.json()
    if not isinstance(body, dict):
        raise ApiError(400, "invalid_body", "the body must be a JSON object")
    return body


def _only(body: dict, allowed: set[str], where: str = "") -> None:
    unknown = set(body) - allowed
    if unknown:
        raise ApiError(400, "unknown_field", f"{where}unknown fields: {', '.join(sorted(unknown))}")


def _text(value: Any, name: str, low: int, high: int) -> str:
    if not isinstance(value, str) or not low <= len(value) <= high:
        raise ApiError(400, "invalid_field", f"{name} must be {low} to {high} characters")
    return value


def _bool(body: dict, name: str, default: bool) -> bool:
    value = body.get(name, default)
    if not isinstance(value, bool):
        raise ApiError(400, "invalid_field", f"{name} must be true or false")
    return value


def _bad_address() -> ApiError:
    return ApiError(400, "invalid_field", "address must be a host or host:port")


def _split_address(value: Any) -> tuple[str, int | None]:
    """(host, port) of a host or host:port; the port is None for a bare host."""
    if not isinstance(value, str) or not ADDRESS.match(value):
        raise _bad_address()
    if value.startswith("["):
        host, sep, rest = value.partition("]")
        if not sep or len(host) < 2 or (rest and not rest.startswith(":")):
            raise _bad_address()
        host, port_text = host + "]", (rest[1:] if rest else None)
    elif value.count(":") > 1:
        raise _bad_address()            # an IPv6 literal goes in brackets
    elif ":" in value:
        host, port_text = value.split(":", 1)
    else:
        host, port_text = value, None
    if port_text is not None and not re.fullmatch(r"[0-9]{1,5}", port_text):
        raise _bad_address()
    if port_text is not None and not 1 <= int(port_text) <= 65535:
        raise _bad_address()
    return host, (int(port_text) if port_text is not None else None)


def _address(value: Any, *, default_port: int | None = None) -> str:
    """host:port for a camera. A bare host is refused with 400 port_required unless the
    caller gives a default port."""
    host, port = _split_address(value)
    if port is None:
        if default_port is None:
            raise ApiError(400, "port_required", "the address needs its port: give host:port")
        port = default_port
    return f"{host}:{port}"


def _profile(value: Any) -> str:
    profile = config_module.canonical_profile(value)
    if profile is None:
        raise ApiError(400, "invalid_field", "profile must be main or sub (or primary or secondary)")
    return profile


def _ptz_profile(value: Any) -> str:
    if not isinstance(value, str) or value not in onvif.PTZ_PROFILES:
        raise ApiError(400, "invalid_field", "ptz_profile must be one of " + ", ".join(sorted(onvif.PTZ_PROFILES)))
    return value


def _path(value: Any, name: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not config_module.STREAM_PATH.match(value) \
            or ".." in value.split("?", 1)[0].split("/"):
        raise ApiError(400, "invalid_field", f"{name} must be an RTSP path starting with / and no '..'")
    return value


def _login(value: Any) -> dict:
    """{"username", "password"} or {"use_login_of"}; never both."""
    if not isinstance(value, dict):
        raise ApiError(400, "invalid_field", "login must be an object")
    _only(value, {"username", "password", "use_login_of"}, "login: ")
    if "use_login_of" in value:
        if "username" in value or "password" in value:
            raise ApiError(400, "invalid_field", "give username and password, or use_login_of, not both")
        if not isinstance(value["use_login_of"], str) or not IDENTIFIER.match(value["use_login_of"]):
            raise ApiError(400, "invalid_field", "use_login_of must be a camera identifier")
        return {"use_login_of": value["use_login_of"]}
    username, password = value.get("username"), value.get("password")
    if not isinstance(username, str) or not USERNAME.match(username):
        raise ApiError(400, "invalid_field", "username must be 1 to 128 characters without ':' or a line break")
    if not isinstance(password, str) or not PASSWORD.match(password):
        raise ApiError(400, "invalid_field", "password must be 1 to 256 characters without a line break")
    return {"username": username, "password": password}


# -- files ---------------------------------------------------------------------------------

def _read_managed(path: Path) -> list[dict]:
    if not path.exists():
        return []
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        raise ApiError(409, "config_unreadable", f"{path.name} in the state directory is unreadable") from None
    cameras = data.get("camera", [])
    if set(data) - {"camera"} or not isinstance(cameras, list) or any(not isinstance(c, dict) for c in cameras):
        raise ApiError(409, "config_unreadable", f"{path.name} in the state directory holds more than cameras")
    return cameras


def _snapshot(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def _restore(path: Path, data: bytes | None, mode: int) -> None:
    if data is None:
        with contextlib.suppress(FileNotFoundError):
            path.unlink()
    else:
        commands.atomic_write(path, data, mode)


def _private_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    os.chmod(path, 0o700)


def _entry(camera: config_module.Camera) -> dict:
    entry = {key: getattr(camera, key) for key in commands.CAMERA_KEYS}
    for key in commands.OPTIONAL_CAMERA_KEYS:
        if getattr(camera, key) is not None:
            entry[key] = getattr(camera, key)
    return entry


class Manager:
    """The file and apply steps of one camera change. Holds the service's change lock."""

    def __init__(self, context: NodeContext, verifier: Verifier | None = None) -> None:
        self.context = context
        self.service = context.service
        self.main: Path = self.service.config_path
        self.dropin_dir: Path = self.service.dropin_dir or self.main.with_suffix(".d")
        self.managed_dir: Path = self.service.managed_dir
        self.managed_file = self.managed_dir / config_module.MANAGED_DROPIN
        self.credentials_dir: Path = self.service.managed_credentials_dir
        self.verifier = verifier or context.extra.get("camera_verifier") or ffprobe_verifier

    # -- what the operator owns ------------------------------------------------------------

    def pinned_by(self, camera_id: str) -> str | None:
        """The operator drop-in that defines this camera after the managed file, if any."""
        if not self.dropin_dir.is_dir():
            return None
        for path in sorted(self.dropin_dir.glob("*.toml")):
            if path.name <= config_module.MANAGED_DROPIN:
                continue
            try:
                data = config_module._read(path)
            except config_module.ConfigError:
                continue
            if any(isinstance(c, dict) and c.get("id") == camera_id for c in data.get("camera", []) or []):
                return path.name
        return None

    def proposed(self, cameras: list[dict]) -> config_module.Config:
        replace = {self.managed_file: {"camera": cameras} if cameras else None}
        try:
            data = config_module.merged_tables(self.main, self.dropin_dir, self.managed_dir, replace=replace)
            return config_module.parse(data)
        except config_module.ConfigError as exc:
            raise ApiError(422, "config_refused", f"the change was refused: {exc}") from None

    # -- the change ------------------------------------------------------------------------

    def apply(self, camera_id: str, cameras: list[dict], credential: tuple[str, str] | None,
              verify: bool, credential_name: str | None = None) -> dict:
        """Write, reload, apply, verify; roll back on a failed verification."""
        new_config = self.proposed(cameras)
        target = next(c for c in new_config.cameras if c.id == camera_id)
        before_config = self.service.config
        previous_entry = next((c for c in before_config.cameras if c.id == camera_id), None)
        # A new camera or a new credential name needs an existing file; a rename does not.
        if credential is None and (previous_entry is None or previous_entry.credential != target.credential) \
                and config_module.find_credential(self.service.credential_dirs, target.credential) is None:
            raise ApiError(422, "unknown_login", "the camera's credential file does not exist")
        cred_path = self.credentials_dir / (credential_name or target.credential)
        saved_dropin = _snapshot(self.managed_file)
        saved_credential = _snapshot(cred_path) if credential is not None else None
        credential_changed = False
        if credential is not None:
            text = f"{credential[0]}:{credential[1]}\n".encode("utf-8")
            credential_changed = saved_credential != text
            _private_dir(self.credentials_dir)
            if credential_changed:
                commands.atomic_write(cred_path, text, 0o600)
        changed = credential_changed or previous_entry != target or saved_dropin is None
        if not changed and previous_entry == target:
            return self._applied(target, False, {"recorder_restarted": [], "restreamer_restarted": False}, False)
        self.managed_dir.mkdir(parents=True, exist_ok=True)
        os.chmod(self.managed_dir, 0o750)
        if saved_dropin is not None:
            commands.atomic_write(self.managed_dir / (config_module.MANAGED_DROPIN + ".prev"), saved_dropin, 0o640)
        commands.atomic_write(self.managed_file, commands.render_dropin(cameras).encode("utf-8"), 0o640)
        touched = frozenset({camera_id} if credential_changed else set())
        # Cameras that share the rewritten credential file also need the new login.
        if credential_changed:
            touched |= {c.id for c in new_config.cameras if c.credential == cred_path.name}
        try:
            outcome = self.service.apply_cameras(new_config, credentials_changed=touched)
        except Exception:
            # The files are written but the running node did not take them. Put the files
            # back so the disk and the node agree, then let the error be reported.
            self._rollback(saved_dropin, cred_path if credential is not None else None, saved_credential,
                           before_config, touched, reapply=False)
            raise
        verified = False
        if verify and self._recording():
            ok, why = self.verifier(self.service.camera_source(target), VERIFY_SECONDS)
            if not ok:
                self._rollback(saved_dropin, cred_path if credential is not None else None, saved_credential,
                               before_config, touched)
                error = ApiError(422, "stream_test_failed",
                                 f"the camera's stream could not be read after the change ({why}); "
                                 "the previous configuration was restored")
                error.extra = {"rolled_back": True}
                raise error
            verified = True
        self._retire_credential(previous_entry, target, new_config)
        self._sweep_credentials(new_config)
        return self._applied(target, True, outcome, verified)

    def _retire_credential(self, previous: config_module.Camera | None, target: config_module.Camera,
                           config: config_module.Config) -> None:
        """Delete the managed credential file a camera no longer uses, once no camera of the node
        uses it. Only files of this node's own naming (camera-*) in the managed directory go."""
        if previous is None or previous.credential == target.credential:
            return
        old = previous.credential
        if not old.startswith("camera-") or old in _referenced_credentials(config):
            return
        self._delete_managed(old)

    def _delete_managed(self, name: str) -> None:
        path = self.credentials_dir / name
        if path.parent == self.credentials_dir and path.is_file() and not path.is_symlink():
            path.unlink()
            commands._fsync_dir(self.credentials_dir)

    def _sweep_credentials(self, config: config_module.Config) -> None:
        """Delete the node's own camera-* credential files that no camera, ntfy token or TLS key names.
        Runs after a successful change, under the change lock. Files of other names are never touched."""
        try:
            names = os.listdir(self.credentials_dir)
        except FileNotFoundError:
            return
        referenced = _referenced_credentials(config)
        for name in names:
            if name.startswith("camera-") and name not in referenced:
                self._delete_managed(name)

    def remove(self, camera: config_module.Camera, remaining: list[dict]) -> dict:
        """Take one camera out of the managed drop-in, stop it and delete its own credential
        file. Recorded media is not touched. Raises ApiError 409 when the camera would stay
        configured by the main file."""
        new_config = self.proposed(remaining)
        if any(c.id == camera.id for c in new_config.cameras):
            raise ApiError(409, "defined_by_main_file",
                           "the camera is defined in the node's main configuration file; remove it there")
        self.managed_dir.mkdir(parents=True, exist_ok=True)
        os.chmod(self.managed_dir, 0o750)
        saved = _snapshot(self.managed_file)
        if saved is not None:
            commands.atomic_write(self.managed_dir / (config_module.MANAGED_DROPIN + ".prev"), saved, 0o640)
        if remaining:
            commands.atomic_write(self.managed_file, commands.render_dropin(remaining).encode("utf-8"), 0o640)
        else:
            with contextlib.suppress(FileNotFoundError):
                self.managed_file.unlink()
            commands._fsync_dir(self.managed_dir)
        outcome = self.service.apply_cameras(new_config)
        credential_removed = False
        if camera.credential.startswith("camera-") and camera.credential not in _referenced_credentials(new_config):
            credential_removed = (self.credentials_dir / camera.credential).is_file()
            self._delete_managed(camera.credential)
        self._sweep_credentials(new_config)
        return {"camera_id": camera.id, "removed": True,
                "recorder_stopped": camera.id in outcome.get("removed", []),
                "restreamer_restarted": bool(outcome.get("restreamer_restarted")),
                "credential_removed": credential_removed, "media": "retained"}

    def _recording(self) -> bool:
        return self.service.index is not None and not self.service.stop.is_set()

    def _rollback(self, saved_dropin: bytes | None, cred_path: Path | None, saved_credential: bytes | None,
                  before: config_module.Config, touched: frozenset[str], reapply: bool = True) -> None:
        _restore(self.managed_file, saved_dropin, 0o640)
        if cred_path is not None:
            _restore(cred_path, saved_credential, 0o600)
        if reapply:
            self.service.apply_cameras(before, credentials_changed=touched)
        else:
            with contextlib.suppress(Exception):   # best effort: the first failure is the one to report
                self.service.apply_cameras(before, credentials_changed=touched)

    def _applied(self, camera: config_module.Camera, changed: bool, outcome: dict, verified: bool) -> dict:
        return {"camera": camera_view(self.service, camera),
                "applied": {"changed": changed,
                            "recorder_restarted": camera.id in outcome.get("recorder_restarted", []),
                            "restreamer_restarted": bool(outcome.get("restreamer_restarted")),
                            "verified": verified, "effective": "new_segments"}}


def camera_view(service, camera: config_module.Camera) -> dict:
    """The contract's Camera: no address, no credential."""
    managed_file = service.managed_dir / config_module.MANAGED_DROPIN if service is not None else None
    managed = False
    credential_set = False
    if service is not None:
        try:
            managed = any(c.get("id") == camera.id for c in _read_managed(managed_file))
        except ApiError:
            managed = False
        credential_set = config_module.find_credential(service.credential_dirs, camera.credential) is not None
    return {"id": camera.id, "name": camera.name, "profile": camera.profile, "vendor": camera.vendor,
            "ptz_profile": camera.ptz_profile or onvif.DEFAULT_PTZ_PROFILE, "managed": managed, "credential_set": credential_set,
            "capabilities": ptz_node_module.camera_capabilities(service, camera.id)}


@contextlib.contextmanager
def _change_lock(service):
    if not service.cameras_lock.acquire(blocking=False):
        raise ApiError(409, "change_in_progress", "another camera change is being applied")
    try:
        yield
    finally:
        service.cameras_lock.release()


def _login_credential(manager: Manager, config: config_module.Config, login: dict) -> tuple[str | None, tuple[str, str] | None]:
    """(credential name to use, (user, password) to write or None)."""
    if "use_login_of" in login:
        other = next((c for c in config.cameras if c.id == login["use_login_of"]), None)
        if other is None:
            raise ApiError(422, "unknown_login", "use_login_of names no camera of this node")
        if config_module.find_credential(manager.service.credential_dirs, other.credential) is None:
            raise ApiError(422, "unknown_login", "the other camera has no credential file")
        return other.credential, None
    return None, (login["username"], login["password"])


def _referenced_credentials(config: config_module.Config) -> set[str]:
    """Every credential name the node's configuration uses: the cameras', the ntfy token and the TLS key."""
    names = {camera.credential for camera in config.cameras}
    if config.ntfy and config.ntfy.get("token_credential"):
        names.add(config.ntfy["token_credential"])
    tls_key = (config.raw.get("listen") or {}).get("tls_key_credential")
    if isinstance(tls_key, str):
        names.add(tls_key)
    return names


def _own_credential(config: config_module.Config, camera_id: str) -> str:
    """The credential file for a camera's own login. It is camera-<id>, unless another camera of
    this node uses that file through use_login_of: then the file gets a fresh name, so the other
    camera keeps the login it has. The name stays within the 63 characters the config accepts."""
    base = f"camera-{camera_id}"
    if any(c.credential == base and c.id != camera_id for c in config.cameras):
        return f"{base}-{secrets.token_hex(4)}"
    return base


# -- handlers ------------------------------------------------------------------------------

CREATE_FIELDS = {"id", "name", "vendor", "ptz_profile", "address", "profile", "main_path", "sub_path", "login", "verify"}
LOGIN_FIELDS = {"username", "password", "use_login_of"}   # PATCH takes them flat, as put_credentials does
PATCH_FIELDS = {"name", "vendor", "ptz_profile", "address", "profile", "main_path", "sub_path", "verify"} | LOGIN_FIELDS


def _respond(request: Request, status: int, body: dict) -> Response:
    request.context.config = request.context.service.config
    return Response(status, body)


def create_camera(request: Request) -> Response:
    context = _context(request)
    body = _object(request)
    _only(body, CREATE_FIELDS)
    for key in ("id", "name", "address", "login"):
        if key not in body:
            raise ApiError(400, "missing_field", f"{key} is required")
    camera_id = body["id"]
    if not isinstance(camera_id, str) or not IDENTIFIER.match(camera_id):
        raise ApiError(400, "invalid_field", "id must be lowercase letters, digits and dashes")
    entry = {"id": camera_id, "name": _text(body["name"], "name", 1, 100),
             "vendor": _text(body.get("vendor", "generic"), "vendor", 1, 40),
             "onvif": _address(body["address"]), "profile": _profile(body.get("profile", "sub"))}
    for key in ("main_path", "sub_path"):
        if body.get(key) is not None:
            entry[key] = _path(body[key], key)
    if body.get("ptz_profile") is not None:
        entry["ptz_profile"] = _ptz_profile(body["ptz_profile"])
    login = _login(body["login"])
    verify = _bool(body, "verify", True)
    service = context.service
    with _change_lock(service):
        manager = Manager(context)
        if any(c.id == camera_id for c in service.config.cameras):
            raise ApiError(409, "camera_exists", "a camera with this id exists")
        name, credential = _login_credential(manager, service.config, login)
        entry["credential"] = name or _own_credential(service.config, camera_id)
        entry = {key: entry[key] for key in commands.CAMERA_KEYS + commands.OPTIONAL_CAMERA_KEYS if key in entry}
        cameras = manager_cameras(manager) + [entry]
        result = manager.apply(camera_id, cameras, credential, verify)
    return _respond(request, 201, result)


def manager_cameras(manager: Manager) -> list[dict]:
    return _read_managed(manager.managed_file)


def _managed_entry(manager: Manager, camera_id: str) -> tuple[list[dict], dict]:
    """The managed camera list and this camera's entry, copied from the effective
    configuration when it comes from the main file."""
    service = manager.service
    current = next((c for c in service.config.cameras if c.id == camera_id), None)
    if current is None:
        raise ApiError(404, "not_found", "no such camera")
    pinned = manager.pinned_by(camera_id)
    if pinned:
        raise ApiError(409, "defined_by_operator", f"the camera is pinned by the operator drop-in {pinned}")
    cameras = manager_cameras(manager)
    entry = next((dict(c) for c in cameras if c.get("id") == camera_id), None)
    if entry is None:
        entry = _entry(current)
        cameras = cameras + [entry]
    return cameras, entry


def _replace(cameras: list[dict], entry: dict) -> list[dict]:
    return [entry if c.get("id") == entry["id"] else c for c in cameras]


def patch_camera(request: Request) -> Response:
    context = _context(request)
    camera_id = request.params["camera"]
    if not IDENTIFIER.match(camera_id):
        raise ApiError(400, "invalid_identifier", "camera is not a valid identifier")
    body = _object(request)
    _only(body, PATCH_FIELDS)
    if not set(body) - {"verify"}:
        raise ApiError(400, "empty_change", "give at least one field to change")
    verify = _bool(body, "verify", True)
    login = _login({k: body[k] for k in LOGIN_FIELDS if k in body}) if set(body) & LOGIN_FIELDS else None
    service = context.service
    with _change_lock(service):
        manager = Manager(context)
        cameras, entry = _managed_entry(manager, camera_id)
        previous_host = _split_address(entry["onvif"])[0].lower()
        host_changed = False
        if "name" in body:
            entry["name"] = _text(body["name"], "name", 1, 100)
        if "vendor" in body:
            entry["vendor"] = _text(body["vendor"], "vendor", 1, 40)
        if "ptz_profile" in body:
            entry["ptz_profile"] = _ptz_profile(body["ptz_profile"])
        if "address" in body:
            entry["onvif"] = _address(body["address"])
            # A port or path change keeps the stored login. A new host is another machine, so
            # the stored login is not sent there: the request has to name a login.
            host_changed = _split_address(entry["onvif"])[0].lower() != previous_host
        if "profile" in body:
            entry["profile"] = _profile(body["profile"])
        else:
            entry["profile"] = _profile(entry["profile"])
        for key in ("main_path", "sub_path"):
            if key in body:
                value = _path(body[key], key)
                if value is None:
                    entry.pop(key, None)
                else:
                    entry[key] = value
        credential = credential_name = None
        if login is not None:
            if login.get("use_login_of") == camera_id:
                raise ApiError(400, "invalid_field", "use_login_of names this camera")
            name, credential = _login_credential(manager, service.config, login)
            own = _own_credential(service.config, camera_id)
            entry["credential"] = name or own
            credential_name = None if name else own
        elif host_changed:
            raise ApiError(422, "login_required",
                           "a new host needs a login: give username and password, or use_login_of")
        entry = {key: entry[key] for key in commands.CAMERA_KEYS + commands.OPTIONAL_CAMERA_KEYS if key in entry}
        result = manager.apply(camera_id, _replace(cameras, entry), credential, verify,
                               credential_name=credential_name)
    return _respond(request, 200, result)


def put_credentials(request: Request) -> Response:
    context = _context(request)
    camera_id = request.params["camera"]
    if not IDENTIFIER.match(camera_id):
        raise ApiError(400, "invalid_identifier", "camera is not a valid identifier")
    body = _object(request)
    _only(body, {"username", "password", "use_login_of", "verify"})
    verify = _bool(body, "verify", True)
    login = _login({k: v for k, v in body.items() if k != "verify"})
    service = context.service
    with _change_lock(service):
        manager = Manager(context)
        cameras, entry = _managed_entry(manager, camera_id)
        if login.get("use_login_of") == camera_id:
            raise ApiError(400, "invalid_field", "use_login_of names this camera")
        name, credential = _login_credential(manager, service.config, login)
        # A new login gets this camera's own file. Cameras that share the old file keep it.
        own = _own_credential(service.config, camera_id)
        entry["credential"] = name or own
        entry["profile"] = _profile(entry["profile"])
        result = manager.apply(camera_id, _replace(cameras, entry), credential, verify,
                               credential_name=None if name else own)
    return _respond(request, 200, result)


def delete_camera(request: Request) -> Response:
    context = _context(request)
    camera_id = request.params["camera"]
    if not IDENTIFIER.match(camera_id):
        raise ApiError(400, "invalid_identifier", "camera is not a valid identifier")
    service = context.service
    with _change_lock(service):
        manager = Manager(context)
        current = next((c for c in service.config.cameras if c.id == camera_id), None)
        if current is None:
            raise ApiError(404, "not_found", "no such camera")
        pinned = manager.pinned_by(camera_id)
        if pinned:
            raise ApiError(409, "defined_by_operator", f"the camera is pinned by the operator drop-in {pinned}")
        remaining = [c for c in manager_cameras(manager) if c.get("id") != camera_id]
        result = manager.remove(current, remaining)
    return _respond(request, 200, result)


# -- probe and test ------------------------------------------------------------------------

def _target(context: NodeContext, body: dict) -> commands.Target:
    """A configured camera, or an address with a login, as a command target."""
    service = context.service
    camera = None
    if "camera_id" in body:
        camera_id = body["camera_id"]
        if not isinstance(camera_id, str) or not IDENTIFIER.match(camera_id):
            raise ApiError(400, "invalid_field", "camera_id is not a valid identifier")
        camera = next((c for c in service.config.cameras if c.id == camera_id), None)
        if camera is None:
            raise ApiError(404, "not_found", "no such camera")
    if "address" not in body and camera is None:
        raise ApiError(400, "missing_field", "give camera_id, or address and login")
    if "address" in body and "login" not in body and camera is None:
        raise ApiError(400, "missing_field", "an address needs a login")
    address = _address(body["address"], default_port=DEFAULT_ONVIF_PORT) if "address" in body else camera.onvif
    if "vendor" in body:
        _text(body["vendor"], "vendor", 1, 40)   # a label only: it selects no behavior
    ptz_profile = _ptz_profile(body["ptz_profile"]) if "ptz_profile" in body else (camera.ptz_profile if camera else None)
    if "login" in body:
        login = _login(body["login"])
        if "use_login_of" in login:
            other = next((c for c in service.config.cameras if c.id == login["use_login_of"]), None)
            if other is None:
                raise ApiError(422, "unknown_login", "use_login_of names no camera of this node")
            user, password = _read_login(service, other)
        else:
            user, password = login["username"], login["password"]
    elif "address" in body:
        user, password = _read_login(service, camera)
    else:   # a configured camera read from the loopback stream needs no login
        user, password = "", ""
    key = camera.id if camera is not None and "address" not in body else address
    return commands.Target(key, address, ptz_profile, user, password, camera if "address" not in body else None)


def _read_login(service, camera: config_module.Camera) -> tuple[str, str]:
    path = config_module.find_credential(service.credential_dirs, camera.credential)
    if path is None:
        raise ApiError(422, "unknown_login", "the camera has no credential file")
    try:
        return commands.parse_credential(path.read_text(encoding="utf-8"))
    except (OSError, commands.CommandError):
        raise ApiError(422, "unknown_login", "the camera's credential file is not user:password") from None


def _stream_path(uri: str | None) -> str | None:
    if not uri:
        return None
    parts = urllib.parse.urlsplit(uri)
    path = parts.path + (f"?{parts.query}" if parts.query else "")
    return path if config_module.STREAM_PATH.match(path or "") else None


def probe_result(raw: dict) -> dict:
    profiles = []
    for p in raw["profiles"][:16]:
        if not TOKEN.match(str(p["token"])):
            continue
        profiles.append({"token": p["token"], "name": str(p["name"] or "")[:100],
                         "codec": (str(p["codec"]).lower()[:16] if p["codec"] else None),
                         "width": p["width"] or None, "height": p["height"] or None,
                         "frame_rate": p["fps"], "bit_rate_bps": p["bitrate_kbps"] * 1000 if p["bitrate_kbps"] else None,
                         "audio": (str(p["audio"]).lower()[:16] if p["audio"] else None),
                         "path": _stream_path(p["stream_uri"])})
    area = lambda p: (p["width"] or 0) * (p["height"] or 0)  # noqa: E731
    suggested = {"main": max(profiles, key=area)["token"] if profiles else None,
                 "sub": min(profiles, key=area)["token"] if profiles else None}
    return {"profiles": profiles, "ptz": bool(raw["ptz"]["supported"]), "suggested": suggested}


def _discoverer(context: NodeContext) -> Callable[..., portscan.Discovery]:
    return context.extra.get("port_discovery") or portscan.discover


def _find_onvif_port(context: NodeContext, host: str) -> portscan.Discovery:
    found = _discoverer(context)(host)
    if found.onvif_port is None:
        raise ApiError(422, "onvif_port_not_found",
                       "no ONVIF port answered on this host; give the camera's address as host:port")
    return found


def probe_camera(request: Request) -> Response:
    context = _context(request)
    body = _object(request)
    _only(body, {"camera_id", "address", "vendor", "ptz_profile", "login"})
    discovery = None
    if "address" in body:
        host, port = _split_address(body["address"])
        if port is None:
            if "login" not in body and "camera_id" not in body:
                raise ApiError(400, "missing_field", "an address needs a login")
            discovery = _find_onvif_port(context, host)
            body = {**body, "address": f"{host}:{discovery.onvif_port}"}
    target = _target(context, body)
    client_factory = context.extra.get("onvif_client_factory") or commands.make_client
    try:
        with commands.camera_lock(context.service.state_dir, target.key, required=False):
            raw = commands.probe(client_factory(target, onvif.DEFAULT_TIMEOUT))
    except commands.CommandError as exc:
        raise ApiError(409, "probe_in_progress", "another probe or test of this camera is running") from exc
    except onvif.OnvifAuthError:
        raise ApiError(422, "camera_auth_failed", "the camera rejected the login") from None
    except (onvif.OnvifError, OSError):
        raise ApiError(422, "camera_unreachable", "the camera did not answer over ONVIF") from None
    return Response(200, {**probe_result(raw), "discovery": discovery.to_dict() if discovery else None})


def discover_camera(request: Request) -> Response:
    """Open ports of one host. Only the fixed port table is tried; no credential is sent."""
    context = _context(request)
    body = _object(request)
    _only(body, {"address"})
    if "address" not in body:
        raise ApiError(400, "missing_field", "address is required")
    host, port = _split_address(body["address"])
    return Response(200, _discoverer(context)(host, port).to_dict())


def _test_view(summary: dict, mode: str, began: float) -> dict:
    video, audio = summary["video"], summary["audio"]
    out: dict = {"ok": True, "mode": mode, "duration_ms": int((time.monotonic() - began) * 1000),
                 "audio": audio["codec"] if audio else None}
    if video.get("codec"):
        out["codec"] = str(video["codec"])[:16]
    for key, name in (("width", "width"), ("height", "height")):
        if isinstance(video.get(key), int) and video[key] > 0:
            out[name] = video[key]
    if isinstance(video.get("fps"), (int, float)):
        out["frame_rate"] = video["fps"]
    if isinstance(video.get("bitrate_kbps"), int):
        out["bit_rate_bps"] = video["bitrate_kbps"] * 1000
    return out


def test_camera(request: Request) -> Response:
    context = _context(request)
    body = _object(request)
    _only(body, {"camera_id", "address", "vendor", "ptz_profile", "login", "profile", "profile_token", "seconds"})
    if "address" in body:
        # A stream test reads the port it is given: a bare host would silently use the default port.
        _address(body["address"])
    seconds = body.get("seconds", TEST_SECONDS_DEFAULT)
    if isinstance(seconds, bool) or not isinstance(seconds, int) or not 1 <= seconds <= 15:
        raise ApiError(400, "invalid_field", "seconds must be 1 to 15")
    token = body.get("profile_token")
    if token is not None and (not isinstance(token, str) or not TOKEN.match(token)):
        raise ApiError(400, "invalid_field", "profile_token is not valid")
    wants = _profile(body.get("profile", "sub"))
    service = context.service
    with _change_lock(service):   # the login file and the camera list are read while no change is writing them
        target = _target(context, body)
    runner = context.extra.get("command_runner") or commands.run_process
    began = time.monotonic()
    try:
        if target.camera is not None:
            with commands.camera_lock(service.state_dir, target.key, required=True):
                url = service.camera_source(target.camera)
                code, out, err = runner(commands.ffprobe_args(seconds, url), None, seconds + 20)
                if code != 0:
                    raise commands.CommandError(commands.stream_reason(err.decode("utf-8", "replace"), target.secrets()))
                return Response(200, _test_view(commands.summarize(out, seconds), "restreamer", began))
        client_factory = context.extra.get("onvif_client_factory") or commands.make_client
        result = run_direct(target, service, seconds, token, wants, runner, client_factory)
        return Response(200, {**_test_view(result, "direct", began)})
    except commands.CommandError as exc:
        if exc.code == commands.REFUSED:
            message = str(exc)
            code = "session_budget" if "session" in message else "probe_in_progress"
            raise ApiError(409, code, message[:200]) from None
        return Response(200, {"ok": False, "mode": "restreamer" if target.camera is not None else "direct",
                              "duration_ms": int((time.monotonic() - began) * 1000),
                              "failure": {"code": "stream_unreadable", "message": str(exc)[:500],
                                          "request_id": request.request_id}})
    except onvif.OnvifAuthError:
        return Response(200, {"ok": False, "mode": "direct", "duration_ms": int((time.monotonic() - began) * 1000),
                              "failure": {"code": "camera_auth_failed", "message": "the camera rejected the login",
                                          "request_id": request.request_id}})
    except (onvif.OnvifError, OSError):
        return Response(200, {"ok": False, "mode": "direct", "duration_ms": int((time.monotonic() - began) * 1000),
                              "failure": {"code": "camera_unreachable", "message": "the camera did not answer",
                                          "request_id": request.request_id}})


def run_direct(target: commands.Target, service, seconds: int, token: str | None, wants: str,
               runner, client_factory) -> dict:
    """One direct session under the budget (ADR-0008); returns the ffprobe summary."""
    budget = commands.Budget(service.state_dir)
    with commands.camera_lock(service.state_dir, target.key, required=True):
        budget.check_direct(target.key, False)
        client = client_factory(target, onvif.DEFAULT_TIMEOUT)
        chosen = commands.choose_profile(client.get_profiles(), token, wants)
        uri = client.get_stream_uri(chosen.token)
        script = commands.ffconcat_script(uri, target.user, target.password, "tcp", seconds)
        code, out, err = runner(commands.ffprobe_args(seconds, None), script, seconds + 25)
        if code != 0:
            text = commands.redact(err.decode("utf-8", "replace"), target.secrets())
            if re.search(r"\b453\b|not enough bandwidth", text, re.I):
                budget.record_at_limit(target.key)
                raise commands.CommandError("the camera refused the session: it is at its session limit",
                                            commands.REFUSED)
            raise commands.CommandError(commands.stream_reason(text, target.secrets()))
        return commands.summarize(out, seconds)


# -- verification --------------------------------------------------------------------------

def ffprobe_verifier(url: str, deadline_seconds: float) -> tuple[bool, str]:
    """Read the loopback stream until video packets arrive or the deadline passes. The URL
    is a loopback address and holds no credential."""
    deadline = time.monotonic() + deadline_seconds
    last = "no answer"
    while time.monotonic() < deadline:
        try:
            done = subprocess.run(commands.ffprobe_args(PROBE_READ_SECONDS, url), capture_output=True,
                                  timeout=PROBE_READ_SECONDS + 10)
        except subprocess.TimeoutExpired:
            last = "timed out"
            continue
        except OSError:
            return False, "ffprobe could not be started"
        if done.returncode == 0:
            try:
                commands.summarize(done.stdout, PROBE_READ_SECONDS)
                return True, ""
            except commands.CommandError:
                last = "no video packets"
        else:
            last = "no stream"
        time.sleep(1.0)
    return False, last


def register_camera_routes(router: Router) -> None:
    router.add("POST", "/v1/cameras", create_camera, roles=("hub", "vision"), max_body=MAX_BODY_BYTES)
    router.add("POST", "/v1/cameras/probe", probe_camera, roles=("hub", "vision"), max_body=MAX_BODY_BYTES)
    router.add("POST", "/v1/cameras/discover", discover_camera, roles=("hub", "vision"), max_body=MAX_BODY_BYTES)
    router.add("POST", "/v1/cameras/test", test_camera, roles=("hub", "vision"), max_body=MAX_BODY_BYTES)
    router.add("PATCH", "/v1/cameras/{camera}", patch_camera, roles=("hub", "vision"), max_body=MAX_BODY_BYTES)
    router.add("PUT", "/v1/cameras/{camera}/credentials", put_credentials, roles=("hub", "vision"),
               max_body=MAX_BODY_BYTES)
    router.add("DELETE", "/v1/cameras/{camera}", delete_camera, roles=("hub", "vision"))
