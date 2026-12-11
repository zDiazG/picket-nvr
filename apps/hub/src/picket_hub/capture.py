"""Manual capture from the browser (ADR-0033). The Hub authorizes each request and relays it to the
storage node, which owns the session and writes the parts (contracts 0.9.0, unreleased).

Routes, for a user who holds the live grant on the camera (a camera the user cannot see is 404; one
they see without the grant is 403 capture_grant_required):

  POST   /cameras/{camera_id}/capture   start a session of duration_seconds (the instance default when
                                        omitted), or return the active one
  GET    /cameras/{camera_id}/capture   the active session, or 404 capture_not_active
  DELETE /cameras/{camera_id}/capture   stop the active session
  GET    /cameras/{camera_id}/clips     clips and manual parts of the camera, by category and time

The Hub computes the deadline from the length it accepted (5 to 28800 seconds) and sends it with the
part length of the instance capture defaults (15 minutes unless an admin changed it). The storage node keeps the deadline as the limit. Node refusals
pass through with their codes: 404 capture_not_active, 503 capture_source_unavailable (no session
started). Other failures have their own codes: 409 node_conflict, 504 node_timeout (no answer in time;
the request may have been applied), 503 node_unreachable (connection refused, nothing sent), 503
node_untrusted (identity not proven), and 502 node_error for any other status or an unreadable answer.

Clips: the live grant lists and plays the clips that ended within the last 24 hours, the archive grant
lists and plays all of them, and an admin holds both. Listing a clip is how the hub learns its camera,
so `GET /media/{clip_id}` plays the clips of the last listing.
"""


import re
from datetime import datetime, timedelta, timezone
from typing import Annotated, Literal

from fastapi import APIRouter, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, StrictInt, StringConstraints
from starlette.concurrency import run_in_threadpool

from .auth import RECENT_CLIP_SECONDS, Session
from .storage_client import StorageRefused, StorageStatus, StorageUnavailable

UUID = r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"
CODE = re.compile(r"^[a-z][a-z0-9_]*$")
MIN_SECONDS, MAX_SECONDS = 5, 28800
CATEGORIES = ("motion", "object", "manual", "segment")


class CaptureRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: Annotated[str, StringConstraints(pattern=UUID)]
    duration_seconds: StrictInt | None = None   # omitted: the instance default


def _format(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.") + f"{moment.microsecond // 1000:03d}Z"


def recorded_by(clip: dict, owners: dict[str, str | None]) -> dict:
    """Who made the clip: a person for a manual recording, Vision for a detection, the system otherwise.
    A manual part whose starter is no longer known (made before this was recorded) says so."""
    session = clip.get("capture_session_id")
    if isinstance(session, str):
        name = owners.get(session)
        return {"kind": "user", "name": name} if name else {"kind": "unknown", "name": None}
    if clip.get("category") in ("motion", "object"):
        return {"kind": "vision", "name": None}
    return {"kind": "system", "name": None}


def _moment(text: object) -> datetime | None:
    """A UTC timestamp of the contract, or None when it is not one."""
    if not isinstance(text, str):
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).astimezone(timezone.utc)
    except ValueError:
        return None


def node_failure(exc: Exception, ApiError) -> Exception:
    """The browser-facing error for a capture the node refused, could not serve or did not answer.

    Each cause has its own code. `node_unreachable` means the connection was refused, so nothing
    reached the node. A timeout may have left the request applied, so it is `node_timeout`.
    """
    if isinstance(exc, StorageStatus):
        code = exc.code if CODE.match(exc.code or "") else "node_error"
        message = (exc.message or "the node refused the request")[:300]
        if exc.status == 404 and code == "capture_not_active":
            return ApiError(404, "capture_not_active", "no capture session is active for this camera")
        if exc.status == 503 and code == "capture_source_unavailable":
            return ApiError(503, "capture_source_unavailable", message, {"Retry-After": "5"})
        if exc.status == 404:
            return ApiError(404, "not_found", message)
        if exc.status == 400:
            return ApiError(400, "invalid_request", message)
        if exc.status == 409:
            return ApiError(409, "node_conflict", message)
        return ApiError(502, "node_error", message)   # a 5xx, or a status the hub does not know
    if isinstance(exc, StorageRefused):
        return ApiError(503, "node_untrusted", "the storage node did not prove its identity")
    if isinstance(exc, StorageUnavailable):
        if exc.reason == "refused":
            return ApiError(503, "node_unreachable", "the storage node cannot be reached; nothing was sent",
                            {"Retry-After": "5"})
        if exc.reason == "timed_out":
            return ApiError(504, "node_timeout", "the storage node did not answer in time; the request may have been applied")
    return ApiError(502, "node_error", "the storage node sent an interrupted or unreadable answer")


def capture_routes(api: APIRouter, *, hub_ref, ApiError, SessionDep, client_key) -> None:
    def hub():
        return hub_ref()

    def audit(request: Request, session: Session, action: str, camera_id: str, outcome: str) -> None:
        hub().accounts.audit(action, outcome, actor=session.user, address=client_key(request),
                             target=("camera", camera_id), request_id=request.state.request_id)

    async def authorize(camera_id: str, session: Session, need: tuple[str, ...] = ("view_live",)) -> None:
        """404 for a camera the caller cannot see; 403 capture_grant_required without any grant in `need`."""
        visible = await run_in_threadpool(hub().camera, camera_id) is not None
        actions = await run_in_threadpool(hub().accounts.actions_for, session.user, camera_id) if visible else []
        if not actions:
            raise ApiError(404, "not_found", "no such camera")
        if not set(need) & set(actions):
            raise ApiError(403, "capture_grant_required", "you do not hold the live grant on this camera")

    @api.post("/cameras/{camera_id}/capture")
    async def start_capture(camera_id: str, body: CaptureRequest, request: Request, session: SessionDep):
        await authorize(camera_id, session)
        defaults = await run_in_threadpool(hub().preferences.capture_defaults)
        duration = body.duration_seconds if body.duration_seconds is not None else defaults["default_duration_seconds"]
        if not MIN_SECONDS <= duration <= MAX_SECONDS:
            raise ApiError(400, "capture_duration_out_of_range", "duration_seconds must be from 5 to 28800")
        try:
            active = await hub().storage.get_json(f"/v1/capture/{camera_id}")
        except StorageStatus as exc:
            if exc.status != 404:
                raise node_failure(exc, ApiError) from None
            active = None
        except StorageUnavailable as exc:
            raise node_failure(exc, ApiError) from None
        if active is not None:
            return JSONResponse(active, status_code=200)   # the session already active; nothing changed
        deadline = datetime.now(timezone.utc) + timedelta(seconds=duration)
        payload = {"request_id": body.request_id, "deadline": _format(deadline),
                   "part_seconds": defaults["default_part_seconds"], "requested_profile": "main"}
        try:
            status, created = await hub().storage.write_json_status(
                "POST", f"/v1/capture/{camera_id}", payload, ok=(200, 201))
        except (StorageStatus, StorageUnavailable) as exc:
            audit(request, session, "capture.start", camera_id, "failure")
            raise node_failure(exc, ApiError) from None
        audit(request, session, "capture.start", camera_id, "success")
        if isinstance(created, dict) and isinstance(created.get("session_id"), str):
            await run_in_threadpool(hub().accounts.remember_capture_owner, created["session_id"], session.user.id, camera_id)
        return JSONResponse(created, status_code=status)   # 200 for a repeated request_id, 201 for a new session

    @api.get("/cameras/{camera_id}/capture")
    async def get_capture(camera_id: str, session: SessionDep):
        await authorize(camera_id, session)
        try:
            return await hub().storage.get_json(f"/v1/capture/{camera_id}")
        except (StorageStatus, StorageUnavailable) as exc:
            raise node_failure(exc, ApiError) from None

    @api.delete("/cameras/{camera_id}/capture")
    async def stop_capture(camera_id: str, request: Request, session: SessionDep):
        await authorize(camera_id, session)
        try:
            stopped = await hub().storage.write_json("DELETE", f"/v1/capture/{camera_id}", None, ok=(200,))
        except (StorageStatus, StorageUnavailable) as exc:
            audit(request, session, "capture.stop", camera_id, "failure")
            raise node_failure(exc, ApiError) from None
        audit(request, session, "capture.stop", camera_id, "success")
        return stopped

    @api.get("/cameras/{camera_id}/clips")
    async def list_clips(camera_id: str, session: SessionDep,
                         category: Literal["motion", "object", "manual", "segment"] | None = None,
                         from_: Annotated[str | None, Query(alias="from")] = None,
                         to: str | None = None, cursor: Annotated[str | None, Query(max_length=512)] = None,
                         limit: Annotated[int, Query(ge=1, le=500)] = 100):
        # Either grant lists clips: the archive grant all of them, the live grant the last day.
        await authorize(camera_id, session, ("view_live", "view_archive"))
        full = "view_archive" in await run_in_threadpool(hub().accounts.actions_for, session.user, camera_id)
        if not full:   # the live grant sees only the recent clips
            floor = datetime.now(timezone.utc) - timedelta(seconds=RECENT_CLIP_SECONDS)
            if from_ is None or _moment(from_) is None or _moment(from_) < floor:
                from_ = _format(floor)
        params: dict[str, str | int] = {"camera": camera_id, "limit": limit}
        if category is not None:
            params["category"] = category
        if from_ is not None:
            params["from"] = from_
        if to is not None:
            params["to"] = to
        if cursor is not None:
            params["cursor"] = cursor
        try:
            page = await hub().storage.get_json("/v1/clips", params)
        except (StorageStatus, StorageUnavailable) as exc:
            raise node_failure(exc, ApiError) from None
        if not isinstance(page, dict) or not isinstance(page.get("clips"), list):
            raise ApiError(502, "node_error", "the storage node sent an unreadable answer")
        owners = await run_in_threadpool(
            hub().accounts.capture_owners, [c.get("capture_session_id") for c in page["clips"] if isinstance(c, dict)])
        for clip in page["clips"]:
            if isinstance(clip, dict):
                clip["recorded_by"] = recorded_by(clip, owners)
        # Learn the camera of each clip, so the player can open it, and how long the live grant may.
        recent: dict[str, int] = {}
        for clip in page["clips"]:
            ends = _moment(clip.get("end")) if isinstance(clip, dict) else None
            if isinstance(clip, dict) and isinstance(clip.get("clip_id"), str) and ends is not None:
                recent[clip["clip_id"]] = int(ends.timestamp()) + RECENT_CLIP_SECONDS
        await run_in_threadpool(hub().accounts.remember_media, camera_id, list(recent), recent)
        return page
