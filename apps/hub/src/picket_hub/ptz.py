"""PTZ from the browser to the camera's node (contract 0.9.0, ADR-0030).

  POST /cameras/{camera_id}/ptz       move, stop or recall_preset; 202
  GET  /cameras/{camera_id}/presets   the presets the camera reports
  POST /cameras/{camera_id}/presets   save the current position as a preset; 201
  DELETE /cameras/{camera_id}/presets/{preset_id}   remove a preset; 204

The hub never contacts a camera and holds no camera login. A command goes to the vision node
assigned to the camera when one is enrolled, otherwise to the camera's storage node, which holds
the login and the only ONVIF client. This hub knows no vision node yet, so ``PtzRouter.vision_for``
answers None and every command goes to the storage node; enrolling vision nodes fills that hook.

Access: a camera the caller cannot see is 404, a visible camera without the ``ptz`` grant is 403
(an admin holds every grant). Move and preset recall are rate limited per user and camera;
stop bypasses the movement limit. A move is audited
once per movement start, not per repeat: a move that arrives before the previous one would have
ended, with no stop or preset between them, continues the movement and writes no row. Stop and
preset recall are audited each time. The row of an accepted command is written after the answer
is sent: a disk commit can take longer than the camera, and the next press must not wait for it.

The node decides what the camera can do. Its codes pass through: 409 ``ptz_unsupported``,
``zoom_unsupported``, ``presets_unsupported``, ``ptz_busy``, ``ptz_control_expired``,
``ptz_control_superseded``, ``stale_ptz_command``, ``presets_full``, and
``ptz_busy`` (a save while the camera moves); taking control of a camera another user moved
less than 15 s ago is 409 ``ptz_control_held`` with Retry-After, unless the caller is an admin and
that user is not; 404 ``preset_not_found``; 503 ``ptz_unavailable`` with Retry-After when the node answers but
cannot reach the camera. Other node failures use the
shared codes of node_errors.py (503 ``node_unreachable`` when the connection is refused, 504
``node_timeout``, 502 ``node_error``).
"""

import asyncio
import logging
import math
import re
import time
import uuid
from collections import defaultdict, deque
from contextlib import contextmanager
from typing import Annotated, Callable, Literal

from fastapi import APIRouter, BackgroundTasks, Request
from pydantic import BaseModel, ConfigDict, Field, StrictInt, StringConstraints, model_validator
from starlette.concurrency import run_in_threadpool

from .auth import Session
from .node_errors import failure_parts
from .storage_client import StorageClient, StorageStatus, StorageUnavailable

log = logging.getLogger("picket_hub.ptz")
UUID = r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"
PRESET_ID = r"^[A-Za-z0-9_-]{1,64}$"
CODE = re.compile(r"^[a-z][a-z0-9_]*$")
NO_CAPABILITIES = {"ptz": False, "zoom": False, "presets": False}
CAPABILITY_TTL = 10.0         # how long a node's camera list is reused
CAPABILITY_STALE = 60.0       # a failed refresh keeps the last list this long, then reads false
CONTINUE_GRACE = 0.5          # a repeated move this long after the previous one ended still continues it
BURST = (10, 1.0)             # at most 10 commands per second per user and camera
SUSTAINED = (100, 60.0)       # and 100 per minute
PRESET_LISTS = (10, 10.0)     # preset lists per user and camera
MAX_PRESETS = 256
KEY_LIMIT = 10_000
CONTROL_LEASE_SECONDS = 30.0
CONTROL_HOLD_SECONDS = 15.0   # after its last command a controller keeps the camera from equal or lower ranks
NODE_SECONDS = 20.0           # a node that has not answered a command by then is treated as unreachable


def control_rank(user) -> int:
    """Who may take a held camera: an admin outranks a viewer; equal ranks wait for the hold to end."""
    return 2 if user.is_admin else 1


class ControlHeld(Exception):
    def __init__(self, seconds: int) -> None:
        super().__init__(seconds)
        self.seconds = seconds


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PtzCommand(Strict):
    command_id: Annotated[str, StringConstraints(pattern=UUID)]
    lease_id: Annotated[str, StringConstraints(pattern=UUID)]
    sequence: Annotated[StrictInt, Field(ge=1, le=9_007_199_254_740_991)]
    action: Literal["move", "stop", "recall_preset"]
    pan: Annotated[float, Field(ge=-1, le=1)] | None = None
    tilt: Annotated[float, Field(ge=-1, le=1)] | None = None
    zoom: Annotated[float, Field(ge=-1, le=1)] | None = None
    duration_ms: Annotated[int, Field(ge=1, le=5000)] | None = None
    preset_id: Annotated[str, StringConstraints(pattern=PRESET_ID)] | None = None

    @model_validator(mode="after")
    def needs(self):
        if self.action == "move" and self.duration_ms is None:
            raise ValueError("duration_ms is required for move")
        if self.action == "recall_preset" and self.preset_id is None:
            raise ValueError("preset_id is required for recall_preset")
        return self

    def moves(self) -> bool:
        return any(v for v in (self.pan, self.tilt, self.zoom))

    def for_node(self) -> dict:
        body: dict = {"command_id": self.command_id, "lease_id": self.lease_id,
                      "sequence": self.sequence, "action": self.action}
        if self.action == "move":
            body.update({k: getattr(self, k) for k in ("pan", "tilt", "zoom") if getattr(self, k) is not None})
            body["duration_ms"] = self.duration_ms
        elif self.action == "recall_preset":
            body["preset_id"] = self.preset_id
        return body


class PresetCreate(Strict):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
    preset_id: Annotated[str, StringConstraints(pattern=PRESET_ID)] | None = None


class RateLimit:
    """Calls per key inside a sliding window. ``check`` records the call it allows."""

    def __init__(self, limit: int, window: float, now: Callable[[], float] = time.monotonic) -> None:
        self.limit, self.window, self.now = limit, window, now
        self._calls: dict[str, deque[float]] = defaultdict(deque)

    def check(self, key: str) -> int:
        """0 when the call is allowed (and counted), else the seconds to wait."""
        now = self.now()
        if len(self._calls) > KEY_LIMIT:
            for other in list(self._calls):
                self._trim(other, now)
        calls = self._trim(key, now)
        if len(calls) >= self.limit:
            return max(1, math.ceil(calls[0] + self.window - now))
        self._calls[key].append(now)
        return 0

    def _trim(self, key: str, now: float) -> deque[float]:
        calls = self._calls[key]
        while calls and calls[0] <= now - self.window:
            calls.popleft()
        if not calls:
            self._calls.pop(key, None)
            return deque()
        return calls


class PtzRouter:
    """Where a camera's commands go, what the node says it can do, and who is mid-movement."""

    def __init__(self, storage: StorageClient, now: Callable[[], float] = time.monotonic) -> None:
        self.storage = storage
        self.now = now
        self.vision_for: Callable[[str], object | None] = lambda camera_id: None   # no vision nodes are enrolled yet
        self.burst, self.sustained = RateLimit(*BURST, now), RateLimit(*SUSTAINED, now)
        self.lists = RateLimit(*PRESET_LISTS, now)
        self._capabilities: dict[str, dict] = {}
        self._profiles: dict[str, str] = {}   # camera -> PTZ profile the node stores, when it reports one
        self._fetched = 0.0
        self._good = 0.0
        self._lock = asyncio.Lock()
        self._moving: dict[tuple[str, str], float] = {}   # (user, camera) -> when the last move would end
        self._leases: dict[str, dict] = {}  # camera -> active browser session and command lease
        self._command_locks: dict[str, asyncio.Lock] = {}

    def acquire_control(self, camera_id: str, key: str, user_id: str = "", rank: int = 1) -> str:
        """Replace the camera's active controller; the route stops the old move first.

        A controller holds the camera for CONTROL_HOLD_SECONDS after its last command: another
        user of the same or a lower rank gets ControlHeld with the seconds left, a higher rank
        takes over at once, and the same user (another tab) always may. Nothing runs in the
        background: the hold is a time stamp, so a closed browser frees the camera by itself."""
        now = self.now()
        if len(self._leases) > KEY_LIMIT:
            self._leases = {k: v for k, v in self._leases.items() if v["expires"] > now}
        held = self._leases.get(camera_id)
        if held is not None and held["user"] != user_id and rank <= held["rank"]:
            left = held["active"] + CONTROL_HOLD_SECONDS - now
            if left > 0 and held["expires"] > now:
                raise ControlHeld(max(1, math.ceil(left)))
        lease_id = str(uuid.uuid4())
        self._leases[camera_id] = {"owner": key, "user": user_id, "rank": rank, "id": lease_id, "sequence": 1,
                                   "active": now, "expires": now + CONTROL_LEASE_SECONDS}
        return lease_id

    def accept_command(self, camera_id: str, key: str, lease_id: str, sequence: int) -> str | None:
        """Record a strictly newer command before it waits for the camera's command lock."""
        state = self._leases.get(camera_id)
        now = self.now()
        if state is None or state["owner"] != key or state["id"] != lease_id:
            return "ptz_control_superseded"
        if state["expires"] <= now:
            return "ptz_control_expired"
        if sequence <= state["sequence"]:
            return "stale_ptz_command"
        state["sequence"] = sequence
        state["active"] = now
        state["expires"] = now + CONTROL_LEASE_SECONDS
        return None

    def command_is_current(self, camera_id: str, key: str, lease_id: str, sequence: int) -> bool:
        state = self._leases.get(camera_id)
        return (state is not None and state["owner"] == key and state["id"] == lease_id
                and state["sequence"] == sequence
                and state["expires"] > self.now())

    def lease_is_current(self, camera_id: str, key: str, lease_id: str) -> bool:
        state = self._leases.get(camera_id)
        return (state is not None and state["owner"] == key and state["id"] == lease_id
                and state["expires"] > self.now())

    def abandon_control(self, camera_id: str, key: str, lease_id: str) -> None:
        state = self._leases.get(camera_id)
        if state is not None and state["owner"] == key and state["id"] == lease_id:
            self._leases.pop(camera_id, None)

    def command_lock(self, camera_id: str) -> asyncio.Lock:
        """Serialize all hub commands for a camera through the node."""
        return self._command_locks.setdefault(camera_id, asyncio.Lock())

    # -- capabilities -----------------------------------------------------------------------
    async def capabilities(self, camera_id: str) -> dict:
        """What the camera's node reports for ptz, zoom and presets; false when it cannot be asked."""
        async with self._lock:
            now = self.now()
            if now - self._fetched >= CAPABILITY_TTL:
                self._fetched = now
                try:
                    listing = await self.storage.cameras()
                except (StorageUnavailable, StorageStatus):
                    if now - self._good >= CAPABILITY_STALE:
                        self._capabilities = {}
                        self._profiles = {}
                else:
                    self._capabilities = clean_capabilities(listing)
                    self._profiles = clean_profiles(listing)
                    self._good = now
            return dict(self._capabilities.get(camera_id, NO_CAPABILITIES))

    def profile_of(self, camera_id: str) -> str | None:
        """The PTZ profile the node stores for the camera, as of the last capabilities() call."""
        return self._profiles.get(camera_id)

    # -- movement bookkeeping for the audit -------------------------------------------------
    def continues(self, user_id: str, camera_id: str) -> bool:
        """True when a move now continues one that has not ended yet (plus the grace)."""
        ends = self._moving.get((user_id, camera_id))
        return ends is not None and self.now() <= ends + CONTINUE_GRACE

    def moved(self, user_id: str, camera_id: str, duration_ms: int) -> None:
        if len(self._moving) > KEY_LIMIT:
            cutoff = self.now() - CONTINUE_GRACE
            self._moving = {k: v for k, v in self._moving.items() if v > cutoff}
        self._moving[(user_id, camera_id)] = self.now() + duration_ms / 1000

    def settled(self, user_id: str, camera_id: str) -> None:
        self._moving.pop((user_id, camera_id), None)


def clean_capabilities(listing: object) -> dict[str, dict]:
    """camera id -> {ptz, zoom, presets} from the node's camera list; only booleans pass."""
    found: dict[str, dict] = {}
    cameras = listing.get("cameras") if isinstance(listing, dict) else None
    for item in cameras if isinstance(cameras, list) else []:
        caps = item.get("capabilities") if isinstance(item, dict) else None
        if isinstance(item, dict) and isinstance(item.get("id"), str) and isinstance(caps, dict):
            found[item["id"]] = {name: caps.get(name) is True for name in ("ptz", "zoom", "presets")}
    return found


PTZ_PROFILE_NAMES = frozenset({"standard", "timed-step-ptz"})


def clean_profiles(listing: object) -> dict[str, str]:
    """camera id -> PTZ profile name from the node's camera list; unknown names are left out."""
    found: dict[str, str] = {}
    cameras = listing.get("cameras") if isinstance(listing, dict) else None
    for item in cameras if isinstance(cameras, list) else []:
        if isinstance(item, dict) and isinstance(item.get("id"), str) and item.get("ptz_profile") in PTZ_PROFILE_NAMES:
            found[item["id"]] = item["ptz_profile"]
    return found


def node_failure(exc: Exception, ApiError) -> Exception:
    """The browser-facing error for a node that refused or did not answer."""
    if isinstance(exc, StorageStatus):
        code = exc.code if CODE.match(exc.code or "") else "node_error"
        message = (exc.message or "the node refused the command")[:300]
        if exc.status == 400:
            return ApiError(400, code if code in ("no_movement", "invalid_field") else "invalid_request", message)
        if exc.status == 404:
            return ApiError(404, "preset_not_found" if code == "preset_not_found" else "not_found", message)
        if exc.status == 409:
            return ApiError(409, code, message)
        if exc.status == 503 and code == "ptz_unavailable":
            return ApiError(503, "ptz_unavailable", message, {"Retry-After": "5"})
    return ApiError(*failure_parts(exc))


def ptz_routes(api: APIRouter, *, hub_ref, ApiError, SessionDep, client_key) -> None:
    def hub():
        return hub_ref()

    def audit(request: Request, session: Session, action: str, camera_id: str, outcome: str) -> None:
        hub().accounts.audit(action, outcome, actor=session.user, address=client_key(request),
                             target=("camera", camera_id), request_id=request.state.request_id)

    async def authorize(camera_id: str, session: Session) -> None:
        """404 for a camera the caller cannot see, 403 for one they see without the ptz grant."""
        actions = await run_in_threadpool(hub().accounts.actions_for, session.user, camera_id) \
            if await run_in_threadpool(hub().camera, camera_id) is not None else []
        if not actions:
            raise ApiError(404, "not_found", "no such camera")
        if "ptz" not in actions:
            raise ApiError(403, "forbidden", "you do not hold the ptz grant on this camera")

    @contextmanager
    def traced(request: Request, action: str, camera_id: str):
        """One INFO line per PTZ call: action, camera, request id, outcome, refusal code and elapsed
        time. It never holds a lease, a session, an address or a camera login."""
        started = time.monotonic()
        fields: dict = {"outcome": "failed", "code": "-"}
        try:
            yield fields
        except ApiError as exc:
            fields["outcome"] = "unavailable" if exc.status >= 500 else "refused"
            fields["code"] = exc.code
            raise
        finally:
            # The camera ID is the caller's text until authorize has run, so it is cut before it is logged.
            log.info("ptz call action=%s camera=%r request=%s outcome=%s code=%s elapsed_ms=%d",
                     action, camera_id[:64], getattr(request.state, "request_id", "-"), fields["outcome"],
                     fields["code"], round((time.monotonic() - started) * 1000))

    async def to_node(camera_id: str, body: dict | None, path: str | None = None, method: str = "POST",
                      ok: tuple[int, ...] = (202,), request_id: str | None = None) -> dict:
        """One command to the node, bounded so a stuck node cannot hold the camera's command lock.
        The hub's request id travels in a header so the node's log line can be matched to this call."""
        headers = {"X-Request-Id": request_id} if request_id else None
        try:
            return await asyncio.wait_for(
                hub().storage.write_json(method, path or f"/v1/ptz/{camera_id}", body, ok=ok, headers=headers),
                NODE_SECONDS)
        except TimeoutError:
            raise StorageUnavailable("the storage node did not answer in time", reason="timed_out") from None

    def limit(wait: int) -> None:
        if wait:
            raise ApiError(429, "too_many_requests", "too many PTZ commands; slow down", {"Retry-After": str(wait)})

    @api.post("/cameras/{camera_id}/ptz/control", status_code=201)
    async def acquire_ptz_control(camera_id: str, request: Request, session: SessionDep, after: BackgroundTasks):
        with traced(request, "control", camera_id) as fields:
            await authorize(camera_id, session)
            router: PtzRouter = hub().ptz
            key = f"{session.token_hash}|{camera_id}"
            try:
                lease_id = router.acquire_control(camera_id, key, session.user.id, control_rank(session.user))
            except ControlHeld as held:
                raise ApiError(409, "ptz_control_held", f"another user is moving this camera; try again in {held.seconds} s",
                               {"Retry-After": str(held.seconds)}) from None
            async with router.command_lock(camera_id):
                if not router.lease_is_current(camera_id, key, lease_id):
                    raise ApiError(409, "ptz_control_superseded", "another browser took control")
                stop = PtzCommand(command_id=str(uuid.uuid4()), lease_id=lease_id, sequence=1, action="stop")
                try:
                    answer = await to_node(camera_id, stop.for_node(), request_id=request.state.request_id)
                except (StorageStatus, StorageUnavailable) as exc:
                    router.abandon_control(camera_id, key, lease_id)
                    raise node_failure(exc, ApiError) from None
                if not isinstance(answer, dict) or answer.get("outcome") not in ("accepted", "duplicate"):
                    router.abandon_control(camera_id, key, lease_id)
                    raise ApiError(502, "node_error", "the storage node sent an unreadable answer")
                router.settled(session.user.id, camera_id)
                fields["outcome"] = answer.get("outcome")
                if answer.get("outcome") == "accepted":
                    after.add_task(audit, request, session, "ptz.stop", camera_id, "success")
            return {"lease_id": lease_id, "sequence": 1}

    @api.post("/cameras/{camera_id}/ptz", status_code=202)
    async def post_ptz(camera_id: str, body: PtzCommand, request: Request, session: SessionDep, after: BackgroundTasks):
        with traced(request, body.action, camera_id) as fields:
            await authorize(camera_id, session)
            if body.action == "move" and not body.moves():
                raise ApiError(400, "no_movement", "a move needs a non-zero pan, tilt or zoom")
            router: PtzRouter = hub().ptz
            key = f"{session.token_hash}|{camera_id}"
            refusal = router.accept_command(camera_id, key, body.lease_id, body.sequence)
            if refusal:
                message = ("take control again before sending PTZ commands" if refusal == "ptz_control_expired"
                           else "another browser took control or a newer PTZ command superseded this one")
                raise ApiError(409, refusal, message)
            rate_key = f"{session.user.id}|{camera_id}"
            if body.action != "stop":
                limit(max(router.burst.check(rate_key), router.sustained.check(rate_key)))
            user_id = session.user.id
            starts = body.action == "move" and not router.continues(user_id, camera_id)
            async with router.command_lock(camera_id):
                if not router.command_is_current(camera_id, key, body.lease_id, body.sequence):
                    raise ApiError(409, "stale_ptz_command", "a newer PTZ command superseded this one")
                try:
                    answer = await to_node(camera_id, body.for_node(), request_id=request.state.request_id)
                except (StorageStatus, StorageUnavailable) as exc:
                    if starts or body.action != "move":
                        await run_in_threadpool(audit, request, session, f"ptz.{audit_name(body)}", camera_id, "failure")
                    raise node_failure(exc, ApiError) from None
                outcome = answer.get("outcome") if isinstance(answer, dict) else None
                if outcome not in ("accepted", "duplicate"):
                    raise ApiError(502, "node_error", "the storage node sent an unreadable answer")
                if body.action == "move":
                    router.moved(user_id, camera_id, body.duration_ms)
                    if starts and outcome == "accepted":
                        after.add_task(audit, request, session, "ptz.move", camera_id, "success")
                else:
                    router.settled(user_id, camera_id)
                    if outcome == "accepted":
                        after.add_task(audit, request, session, f"ptz.{audit_name(body)}", camera_id, "success")
                fields["outcome"] = outcome
            return {"command_id": body.command_id, "outcome": outcome}

    def audit_name(body: PtzCommand) -> str:
        return {"move": "move", "stop": "stop", "recall_preset": "preset"}[body.action]

    @api.post("/cameras/{camera_id}/presets", status_code=201)
    async def create_ptz_preset(camera_id: str, body: PresetCreate, request: Request, session: SessionDep):
        """Save the camera's current position. The camera picks the token unless ``preset_id`` names one."""
        with traced(request, "preset_create", camera_id) as fields:
            await authorize(camera_id, session)
            router: PtzRouter = hub().ptz
            rate_key = f"{session.user.id}|{camera_id}"
            limit(max(router.burst.check(rate_key), router.sustained.check(rate_key)))
            async with router.command_lock(camera_id):
                try:
                    answer = await to_node(camera_id, body.model_dump(exclude_none=True),
                                           f"/v1/ptz/{camera_id}/presets", "POST", (201,),
                                           request_id=request.state.request_id)
                except (StorageStatus, StorageUnavailable) as exc:
                    await run_in_threadpool(audit, request, session, "ptz.preset_create", camera_id, "failure")
                    raise node_failure(exc, ApiError) from None
                if not isinstance(answer, dict) or not isinstance(answer.get("id"), str) \
                        or not re.fullmatch(PRESET_ID, answer["id"]):
                    raise ApiError(502, "node_error", "the storage node sent an unreadable answer")
                await run_in_threadpool(audit, request, session, "ptz.preset_create", camera_id, "success")
                fields["outcome"] = "saved"
            return {"id": answer["id"], "name": str(answer.get("name") or answer["id"])[:100]}

    @api.delete("/cameras/{camera_id}/presets/{preset_id}", status_code=204)
    async def delete_ptz_preset(camera_id: str, preset_id: str, request: Request, session: SessionDep):
        with traced(request, "preset_delete", camera_id) as fields:
            await authorize(camera_id, session)
            if not re.fullmatch(PRESET_ID, preset_id):
                raise ApiError(404, "preset_not_found", "the camera reports no such preset")
            router: PtzRouter = hub().ptz
            rate_key = f"{session.user.id}|{camera_id}"
            limit(max(router.burst.check(rate_key), router.sustained.check(rate_key)))
            async with router.command_lock(camera_id):
                try:
                    await to_node(camera_id, None, f"/v1/ptz/{camera_id}/presets/{preset_id}", "DELETE", (200,),
                                  request_id=request.state.request_id)
                except (StorageStatus, StorageUnavailable) as exc:
                    await run_in_threadpool(audit, request, session, "ptz.preset_delete", camera_id, "failure")
                    raise node_failure(exc, ApiError) from None
                await run_in_threadpool(audit, request, session, "ptz.preset_delete", camera_id, "success")
                fields["outcome"] = "removed"

    @api.get("/cameras/{camera_id}/presets")
    async def get_presets(camera_id: str, session: SessionDep):
        await authorize(camera_id, session)
        limit(hub().ptz.lists.check(f"{session.user.id}|{camera_id}"))
        try:
            raw = await hub().storage.get_json(f"/v1/ptz/{camera_id}/presets")
        except (StorageStatus, StorageUnavailable) as exc:
            raise node_failure(exc, ApiError) from None
        presets = []
        for item in (raw.get("presets") if isinstance(raw, dict) else None) or []:
            if isinstance(item, dict) and isinstance(item.get("id"), str) and re.fullmatch(PRESET_ID, item["id"]):
                presets.append({"id": item["id"], "name": str(item.get("name") or item["id"])[:100]})
        return {"presets": presets[:MAX_PRESETS]}
