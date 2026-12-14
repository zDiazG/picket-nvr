"""Camera management for admins (contract 0.7.0, ADR-0028).

  POST  /cameras                         add a camera on the storage node
  PATCH /cameras/{camera_id}             name and group here; profile, address, vendor, ptz_profile and login on the node
  PUT   /cameras/{camera_id}/credentials replace the login, or reuse another camera's
  DELETE /cameras/{camera_id}            remove the camera on the storage node; footage stays under retention
  POST  /cameras/probe                   ONVIF profiles and capabilities through the node
  POST  /cameras/discover                open ports of one host through the node
  POST  /cameras/test                    a few seconds of one stream through the node

An address may be a bare host. The hub passes it on unchanged: the node refuses a bare host on
create and PATCH with ``port_required``, and probe with a bare host finds the ONVIF port first.

Nodes hold camera credentials. A login in a request body is forwarded once to the storage node
over mTLS and then dropped: it is never stored, logged, audited or returned. ``use_login_of``
names another camera on the same node, which the node resolves. The hub keeps only the camera
ID, name, group, storage node and the 24/7 profile the node reported, in the ``cameras`` table.

Every route needs the admin role; create, credentials, probe, discover and test also need a recent
sign-in, and so does a PATCH that changes the address, vendor or verification. Changes are audited
with the camera as target and without the body. Discovery holds no login: it touches one host the
admin names, on the fixed ports the node lists.
"""


import re
import time
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator
from starlette.concurrency import run_in_threadpool

from .access_journal import JournalError
from .auth import Session, utc
from .node_errors import failure_parts, redact
from .storage_client import StorageStatus, StorageUnavailable

Identifier = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9-]{0,31}$")]
Address = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9.-]{1,253}(:[0-9]{1,5})?$")]
Token = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_.:-]{1,64}$")]
Profile = Literal["main", "sub", "primary", "secondary"]
CANONICAL = {"main": "main", "sub": "sub", "primary": "main", "secondary": "sub"}
CODE = re.compile(r"^[a-z][a-z0-9_]*$")
# The storage node's limits on a camera login, the same in the contract. The end anchor is \z: pydantic
# compiles these with the Rust regex engine, which has no \Z. The contract uses a lookahead instead, because
# "$" matches before a final line break in Python, see hub.openapi.yaml.
USERNAME_PATTERN = r"^[^:\r\n]{1,128}\z"
PASSWORD_PATTERN = r"^[^\r\n]{1,256}\z"
# PATCH fields that change where the node connects, how it verifies the connection or the login it uses.
RECENT_FIELDS = frozenset({"address", "vendor", "verify", "username", "password", "use_login_of"})


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Login(Strict):
    username: Annotated[str, StringConstraints(pattern=USERNAME_PATTERN)] | None = None
    password: Annotated[str, StringConstraints(pattern=PASSWORD_PATTERN)] | None = None
    use_login_of: Identifier | None = None

    @model_validator(mode="after")
    def one_form(self):
        pair = self.username is not None or self.password is not None
        if self.use_login_of is not None and pair:
            raise ValueError("give username and password, or use_login_of, not both")
        if self.use_login_of is None and (self.username is None or self.password is None):
            raise ValueError("give username and password, or use_login_of")
        return self

    def for_node(self) -> dict:
        if self.use_login_of is not None:
            return {"use_login_of": self.use_login_of}
        return {"username": self.username, "password": self.password}


class Connection(Login):
    address: Address


class DiscoverRequest(Strict):
    address: Address
    node_id: Identifier | None = None


class NodeChoice(Strict):
    node_id: Identifier
    profile_token: Token | None = None


class StorageChoice(NodeChoice):
    profile: Profile | None = None


class CameraCreate(Strict):
    id: Identifier
    name: Annotated[str, StringConstraints(min_length=1, max_length=100)]
    group_id: Identifier | None = None
    connection: Connection
    vision: NodeChoice | None = None
    storage: StorageChoice
    verify: bool | None = None


class CameraPatch(Strict):
    name: Annotated[str, StringConstraints(min_length=1, max_length=100)] | None = None
    group_id: Identifier | None = None
    storage_profile: Profile | None = None
    address: Address | None = None
    vendor: Annotated[str, StringConstraints(min_length=1, max_length=40)] | None = None
    ptz_profile: Literal["standard", "timed-step-ptz"] | None = None
    verify: bool | None = None
    # Flat, as the node takes them. A new host needs a login: the node refuses the change otherwise.
    username: Annotated[str, StringConstraints(pattern=USERNAME_PATTERN)] | None = None
    password: Annotated[str, StringConstraints(pattern=PASSWORD_PATTERN)] | None = None
    use_login_of: Identifier | None = None

    @model_validator(mode="after")
    def login_form(self):
        pair = self.username is not None or self.password is not None
        if not pair and self.use_login_of is None:
            return self
        if pair and self.use_login_of is not None:
            raise ValueError("give username and password, or use_login_of, not both")
        if self.use_login_of is None and (self.username is None or self.password is None):
            raise ValueError("give username and password, or use_login_of")
        return self


class Credentials(Login):
    verify: bool | None = None


class ProbeRequest(Strict):
    connection: Connection | None = None
    camera_id: Identifier | None = None
    node_id: Identifier | None = None

    @model_validator(mode="after")
    def target(self):
        if self.connection is None and self.camera_id is None:
            raise ValueError("give connection or camera_id")
        return self


class TestRequest(ProbeRequest):
    node_id: Identifier
    profile_token: Token | None = None
    profile: Profile | None = None


def node_parts(exc: Exception) -> tuple[int, str, str, dict]:
    """(status, code, message, headers) for a failed node call on a camera route. The node's own code is kept for
    the statuses that carry one for a camera change (400, 409, 422). A 404 with the node's not_found code means the
    camera is not there, and only when the node says "no such camera" (the other 404s on a camera route are node
    failures: an unknown_route, or a route the node does not have). Everything else uses node_errors.py."""
    if isinstance(exc, StorageStatus) and exc.status in (400, 409, 422) and CODE.match(exc.code or ""):
        return exc.status, exc.code, redact(exc.message or "the storage node refused the request")[:500], {}
    if isinstance(exc, StorageStatus) and exc.status == 404 and exc.code == "not_found" \
            and (exc.message or "") == "no such camera":
        return 404, "not_found", "no such camera", {}
    status, code, message, headers = failure_parts(exc)
    return status, code, message, headers


def node_target(body: ProbeRequest) -> dict:
    target: dict = {}
    if body.camera_id is not None:
        target["camera_id"] = body.camera_id
    if body.connection is not None:
        target["address"] = body.connection.address
        target["login"] = body.connection.for_node()
    return target


DISCOVERY_PROTOCOLS = ("rtsp", "onvif", "http", "https", "unknown")


def whole_number(value) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def discovery_view(raw) -> dict | None:
    """The node's discovery result, checked field by field; anything malformed is dropped."""
    if not isinstance(raw, dict):
        return None
    ports = []
    listed = raw.get("ports") if isinstance(raw.get("ports"), list) else []
    for entry in listed[:16]:
        if not isinstance(entry, dict):
            continue
        port, protocol = whole_number(entry.get("port")), entry.get("protocol")
        if port is None or not 1 <= port <= 65535 or protocol not in DISCOVERY_PROTOCOLS:
            continue
        ports.append({"port": port, "protocol": protocol, "function": str(entry.get("function") or "")[:120],
                      "detail": str(entry.get("detail") or "")[:120]})
    address = raw.get("address") if isinstance(raw.get("address"), str) else None
    return {"address": address, "onvif_port": whole_number(raw.get("onvif_port")), "ports": ports}


def camera_routes(api: APIRouter, *, hub_ref, config, ApiError, client_key, SessionDep, camera_body) -> None:
    def hub():
        return hub_ref()

    def audit(request: Request, session: Session, action: str, camera_id: str | None, outcome: str = "success"):
        hub().accounts.audit(action, outcome, actor=session.user, address=client_key(request),
                             target=("camera", camera_id) if camera_id else None, request_id=request.state.request_id)

    def audit_reach(request: Request, session: Session, action: str, body, outcome: str):
        """Probe, discover and test make the storage node connect to an address the admin names,
        so each call is audited with the camera or the address it reached."""
        camera_id = getattr(body, "camera_id", None)
        connection = getattr(body, "connection", None)
        address = getattr(body, "address", None) or (connection.address if connection is not None else None)
        target = ("camera", camera_id) if camera_id else (("address", str(address)) if address else None)
        hub().accounts.audit(action, outcome, actor=session.user, address=client_key(request), target=target,
                             request_id=request.state.request_id)

    def require_admin(session: SessionDep) -> Session:
        if not session.user.is_admin:
            raise ApiError(403, "forbidden", "this needs the admin role")
        return session

    def require_recent_admin(session: Annotated[Session, Depends(require_admin)]) -> Session:
        import time
        if session.recent_until <= time.time():
            raise ApiError(403, "recent_sign_in_required", "confirm your password first")
        return session

    Admin = Annotated[Session, Depends(require_admin)]
    RecentAdmin = Annotated[Session, Depends(require_recent_admin)]

    def storage_node(node_id: str | None) -> None:
        if node_id is not None and node_id != config.storage.node_id:
            raise ApiError(422, "unknown_node", "no such storage node")

    def node_failure(exc: Exception) -> tuple[str, str, str]:
        """(outcome, code, message) for an apply result; the message is the node's, which holds no secret."""
        _status, code, message, _headers = node_parts(exc)
        return ("refused" if isinstance(exc, StorageStatus) else "unreachable"), code, message

    def raise_node(exc: Exception):
        status, code, message, headers = node_parts(exc)
        raise ApiError(status, code, message, headers)

    def remember(camera_id: str, name: str, group_id, profile: str | None) -> None:
        now = utc(__import__("time").time())
        with hub().db.connect() as db:
            db.execute("INSERT INTO cameras(id, name, group_id, storage_node_id, storage_profile, created_utc, "
                       "updated_utc) VALUES (?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET name=excluded.name, "
                       "group_id=excluded.group_id, storage_profile=COALESCE(excluded.storage_profile, "
                       "cameras.storage_profile), updated_utc=excluded.updated_utc",
                       (camera_id, name, group_id, config.storage.node_id, profile, now, now))

    async def applied_camera(session: Session, camera_id: str) -> dict:
        return await camera_body(session, camera_id, await hub().storage_health())

    @api.post("/cameras")
    async def create_camera(body: CameraCreate, request: Request, response: Response, session: RecentAdmin):
        storage_node(body.storage.node_id)
        if await run_in_threadpool(hub().camera, body.id) is not None:
            raise ApiError(409, "camera_exists", "a camera with this id exists")
        node_body = {"id": body.id, "name": body.name, "address": body.connection.address,
                     "profile": CANONICAL[body.storage.profile or "sub"], "login": body.connection.for_node()}
        if body.verify is not None:
            node_body["verify"] = body.verify
        nodes = []
        camera = None
        try:
            answer = await hub().storage.write_json("POST", "/v1/cameras", node_body, ok=(201,))
            profile = answer.get("camera", {}).get("profile")
            await run_in_threadpool(remember, body.id, body.name, body.group_id,
                                    CANONICAL.get(profile, CANONICAL[body.storage.profile or "sub"]))
            nodes.append({"node_id": config.storage.node_id, "role": "storage", "outcome": "accepted"})
            camera = await applied_camera(session, body.id)
        except (StorageStatus, StorageUnavailable) as exc:
            if isinstance(exc, StorageStatus) and exc.status == 409 and exc.code == "camera_exists":
                # The node has it and the hub does not: an earlier create reached the node and its
                # answer was lost. List it here, or it could never be changed or removed.
                await run_in_threadpool(remember, body.id, body.name, body.group_id, None)
                await run_in_threadpool(audit, request, session, "camera.create", body.id, "failure")
                raise ApiError(409, "camera_exists", "the storage node already has a camera with this id; it is "
                               "now listed here with the node's settings, so review or remove it") from None
            outcome, code, message = node_failure(exc)
            nodes.append({"node_id": config.storage.node_id, "role": "storage", "outcome": outcome,
                          "code": code, "message": message})
        if body.vision is not None:
            nodes.append({"node_id": body.vision.node_id, "role": "vision", "outcome": "refused",
                          "code": "not_supported", "message": "this hub does not manage vision nodes yet"})
        accepted = [n for n in nodes if n["outcome"] == "accepted"]
        status = "complete" if len(accepted) == len(nodes) else ("partial" if accepted else "failed")
        await run_in_threadpool(audit, request, session, "camera.create", body.id,
                                "success" if accepted else "failure")
        response.status_code = 201 if status == "complete" else 207
        return {"status": status, "camera": camera, "nodes": nodes}

    @api.patch("/cameras/{camera_id}")
    async def patch_camera(camera_id: str, body: CameraPatch, request: Request, session: Admin):
        known = await run_in_threadpool(hub().camera, camera_id)
        if known is None:
            raise ApiError(404, "not_found", "no such camera")
        fields = body.model_fields_set
        if not fields - {"verify"}:
            raise ApiError(400, "invalid_request", "give at least one field to change")
        # Where the node connects and how it verifies that connection need a fresh password check.
        if fields & RECENT_FIELDS and session.recent_until <= time.time():
            raise ApiError(403, "recent_sign_in_required", "confirm your password first")
        node_body = {}
        for key in ("name", "address", "vendor", "ptz_profile"):
            if key in fields and getattr(body, key) is not None:
                node_body[key] = getattr(body, key)
        if body.storage_profile is not None:
            node_body["profile"] = CANONICAL[body.storage_profile]
        for key in ("username", "password", "use_login_of"):
            if getattr(body, key) is not None:
                node_body[key] = getattr(body, key)
        profile = None
        if node_body:
            if body.verify is not None:
                node_body["verify"] = body.verify
            try:
                answer = await hub().storage.write_json("PATCH", f"/v1/cameras/{camera_id}", node_body, ok=(200,))
            except (StorageStatus, StorageUnavailable) as exc:
                await run_in_threadpool(audit, request, session, "camera.update", camera_id, "failure")
                raise_node(exc)
            profile = CANONICAL.get(answer.get("camera", {}).get("profile"))
        name = body.name if body.name is not None else known.name
        group = body.group_id if "group_id" in fields else await run_in_threadpool(hub().camera_group, camera_id)
        await run_in_threadpool(remember, camera_id, name, group, profile)
        await run_in_threadpool(audit, request, session, "camera.update", camera_id)
        return await applied_camera(session, camera_id)

    def forget(camera_id: str) -> None:
        with hub().db.connect() as db:
            hub().accounts.revoke_camera_grants(db, camera_id)
            db.execute("DELETE FROM cameras WHERE id=?", (camera_id,))

    @api.delete("/cameras/{camera_id}")
    async def delete_camera(camera_id: str, keep_footage: bool, request: Request, response: Response,
                            session: RecentAdmin):
        if await run_in_threadpool(hub().camera, camera_id) is None:
            raise ApiError(404, "not_found", "no such camera")
        if not keep_footage:
            raise ApiError(422, "footage_removal_unsupported",
                           "removing footage with a camera is not available; retention removes it")
        if config.camera(camera_id) is not None:
            raise ApiError(409, "camera_configured", "the hub's configuration file defines this camera")
        try:
            await hub().storage.write_json("DELETE", f"/v1/cameras/{camera_id}", None, ok=(200,))
            nodes = [{"node_id": config.storage.node_id, "role": "storage", "outcome": "accepted"}]
        except (StorageStatus, StorageUnavailable) as exc:
            if isinstance(exc, StorageStatus) and exc.status == 409 and CODE.match(exc.code or ""):
                await run_in_threadpool(audit, request, session, "camera.delete", camera_id, "failure")
                raise ApiError(409, exc.code, (exc.message or "the storage node refused the removal")[:500]) from None
            # Only the node's "no such camera" means the camera is not there. Any other 404 is a node failure: an
            # unknown_route, or a node that answers not_found for a route it does not have, must not look removed.
            if isinstance(exc, StorageStatus) and exc.status == 404 and exc.code == "not_found" \
                    and (exc.message or "") == "no such camera":
                nodes = [{"node_id": config.storage.node_id, "role": "storage", "outcome": "accepted"}]   # already gone
            else:
                outcome, code, message = node_failure(exc)
                nodes = [{"node_id": config.storage.node_id, "role": "storage", "outcome": outcome,
                          "code": code, "message": message}]
        done = nodes[0]["outcome"] == "accepted"
        pending = False
        if done:
            try:
                await run_in_threadpool(forget, camera_id)
            except JournalError:
                # The node has removed the camera, but the grants stay until the journal can record their
                # revocation. The camera stays listed, so repeating the request finishes the removal.
                pending = True
                nodes[0]["code"] = "journal_unavailable"
                nodes[0]["message"] = ("the camera is removed from the storage node; its grant revocation is pending "
                                       "because the access journal cannot be written; repeat the request")
            await hub().live.forget(camera_id)
        ok = done and not pending
        await run_in_threadpool(audit, request, session, "camera.delete", camera_id, "success" if ok else "failure")
        status = "complete" if ok else "partial" if done else "failed"
        response.status_code = 200 if ok else 207
        return {"status": status, "camera": None, "nodes": nodes}

    @api.put("/cameras/{camera_id}/credentials")
    async def put_credentials(camera_id: str, body: Credentials, request: Request, session: RecentAdmin):
        if await run_in_threadpool(hub().camera, camera_id) is None:
            raise ApiError(404, "not_found", "no such camera")
        node_body = body.for_node()
        if body.verify is not None:
            node_body["verify"] = body.verify
        try:
            await hub().storage.write_json("PUT", f"/v1/cameras/{camera_id}/credentials", node_body, ok=(200,))
            nodes = [{"node_id": config.storage.node_id, "role": "storage", "outcome": "accepted"}]
            status = "complete"
        except (StorageStatus, StorageUnavailable) as exc:
            if isinstance(exc, StorageStatus) and exc.status == 404:
                raise ApiError(404, "not_found", "no such camera") from None
            outcome, code, message = node_failure(exc)
            nodes = [{"node_id": config.storage.node_id, "role": "storage", "outcome": outcome, "code": code,
                      "message": message}]
            status = "failed"
        await run_in_threadpool(audit, request, session, "camera.credentials", camera_id,
                                "success" if status == "complete" else "failure")
        return {"status": status, "camera": await applied_camera(session, camera_id), "nodes": nodes}

    @api.post("/cameras/probe")
    async def probe_camera(body: ProbeRequest, request: Request, session: RecentAdmin):
        storage_node(body.node_id)
        try:
            raw = await hub().storage.write_json("POST", "/v1/cameras/probe", node_target(body), ok=(200,))
        except (StorageStatus, StorageUnavailable) as exc:
            await run_in_threadpool(audit_reach, request, session, "camera.probe", body, "failure")
            raise_node(exc)
        await run_in_threadpool(audit_reach, request, session, "camera.probe", body, "success")
        profiles = []
        listed = raw.get("profiles") if isinstance(raw.get("profiles"), list) else []
        for p in listed[:16]:
            if not isinstance(p, dict):
                continue
            codec = p.get("codec")
            if not (isinstance(codec, str) and re.fullmatch(r"[a-z0-9]{2,16}", codec)
                    and isinstance(p.get("width"), int) and isinstance(p.get("height"), int)
                    and isinstance(p.get("token"), str) and re.fullmatch(r"[A-Za-z0-9_.:-]{1,64}", p["token"])):
                continue
            item = {"token": p["token"], "name": str(p.get("name") or "")[:100], "codec": codec,
                    "width": p["width"], "height": p["height"]}
            if isinstance(p.get("frame_rate"), (int, float)):
                item["frame_rate"] = p["frame_rate"]
            if isinstance(p.get("bit_rate_bps"), int):
                item["bit_rate_bps"] = p["bit_rate_bps"]
            profiles.append(item)
        suggested = raw.get("suggested") if isinstance(raw.get("suggested"), dict) else {}
        return {"probed_by_node_id": config.storage.node_id, "profiles": profiles,
                "capabilities": {"ptz": bool(raw.get("ptz")), "zoom": False, "presets": False,
                                 "audio": any(isinstance(p, dict) and p.get("audio") for p in listed)},
                "suggested": {"main": suggested.get("main"), "sub": suggested.get("sub")},
                "discovery": discovery_view(raw.get("discovery"))}

    @api.post("/cameras/discover")
    async def discover_camera(body: DiscoverRequest, request: Request, session: RecentAdmin):
        storage_node(body.node_id)
        try:
            raw = await hub().storage.write_json("POST", "/v1/cameras/discover", {"address": body.address},
                                                 ok=(200,))
        except (StorageStatus, StorageUnavailable) as exc:
            await run_in_threadpool(audit_reach, request, session, "camera.discover", body, "failure")
            raise_node(exc)
        await run_in_threadpool(audit_reach, request, session, "camera.discover", body, "success")
        view = discovery_view(raw)
        if view is None:
            raise ApiError(503, "node_error", "the storage node sent an unreadable answer")
        return view

    @api.post("/cameras/test")
    async def test_camera(body: TestRequest, request: Request, session: RecentAdmin):
        storage_node(body.node_id)
        node_body = node_target(body)
        if body.profile_token is not None:
            node_body["profile_token"] = body.profile_token
        if body.profile is not None:
            node_body["profile"] = CANONICAL[body.profile]
        try:
            raw = await hub().storage.write_json("POST", "/v1/cameras/test", node_body, ok=(200,))
        except (StorageStatus, StorageUnavailable) as exc:
            await run_in_threadpool(audit_reach, request, session, "camera.test", body, "failure")
            raise_node(exc)
        await run_in_threadpool(audit_reach, request, session, "camera.test", body,
                                "success" if raw.get("ok") else "failure")
        out = {"node_id": config.storage.node_id, "ok": bool(raw.get("ok")),
               "duration_ms": int(raw.get("duration_ms") or 0)}
        for key in ("codec", "width", "height", "frame_rate", "bit_rate_bps"):
            if raw.get(key) is not None:
                out[key] = raw[key]
        failure = raw.get("failure")
        if isinstance(failure, dict):
            code = failure.get("code")
            out["failure"] = {"code": code if isinstance(code, str) and CODE.match(code) else "stream_unreadable",
                              "message": str(failure.get("message", ""))[:500]}
        return out
