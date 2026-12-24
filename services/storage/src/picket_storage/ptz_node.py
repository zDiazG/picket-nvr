"""PTZ for the hub: ``/v1/ptz/{camera}`` and the probe that decides what each camera can do (ADR-0030).

Until a vision node is enrolled the hub sends the browser's PTZ commands here, because this
node holds the camera login and the only ONVIF client. Routes (hub role only, anything else
gets 403):

  POST /v1/ptz/{camera}                 move, stop or recall_preset; 202
  GET  /v1/ptz/{camera}/capabilities    what the last probe found
  GET  /v1/ptz/{camera}/presets         the camera's presets, read from the camera
  POST /v1/ptz/{camera}/presets         save the current position as a preset; 201
  DELETE /v1/ptz/{camera}/presets/{preset}   remove a preset; 200

The commands run on the emergency pages' ``PtzController``: a move carries its duration as
the ONVIF timeout, a timer stops the camera when the time is up, and a stop, a newer command
or shutdown stops it too. A camera that turns in fixed steps gets steps instead and no stop. The stop that opens a lease reaches the camera only while it is moving.
One command runs per camera at a time. Nothing is guessed: a camera
whose probe found no PTZ, zoom or presets is refused with a code that names what is missing,
and the camera is sent nothing. A camera that did not answer its probe is 503
``ptz_unavailable``; the probe repeats every minute and on a request, at most every few seconds.

The probe reads each camera over ONVIF off the request path: at start, when a camera is added
or changed, and again while it fails. Its result also fills ``capabilities`` of the camera list.
"""

from __future__ import annotations

import logging
import math
import re
import sys
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Callable

from . import config as config_module, onvif
from .emergency.ptz import MAX_SECONDS, PtzController, PtzError, PtzTarget
from .node_routes import NodeContext, camera_of
from .server import ApiError, Request, Response, Router

LOG = logging.getLogger("picket_storage.ptz_node")
PROBE_TIMEOUT = 5.0
RETRY_FAILED_SECONDS = 60.0
RETRY_NO_PTZ_SECONDS = 600.0
REQUEST_REPROBE_SECONDS = 5.0     # a request may bring a failed probe forward, not more often than this
LOOP_SECONDS = 5.0
MAX_DURATION_MS = int(MAX_SECONDS * 1000)
COMMAND_MEMORY_SECONDS = 120.0
COMMAND_MEMORY_LIMIT = 2048
CONTROL_LEASE_SECONDS = 30.0
AUDIT_REPEAT_SECONDS = 2.0
MAX_PRESETS = 256
MAX_BODY_BYTES = 4096

UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
PRESET_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
COMMAND_FIELDS = {"command_id", "lease_id", "sequence", "action", "pan", "tilt", "zoom", "duration_ms", "preset_id"}
PRESET_FIELDS = {"name", "preset_id"}
READY, NO_PTZ, FAILED = "ready", "no_ptz", "failed"
NO_CAPABILITIES = {"ptz": False, "zoom": False, "presets": False}


@dataclass
class Probe:
    outcome: str
    at: float
    capabilities: dict = field(default_factory=lambda: dict(NO_CAPABILITIES))


def read_login(credential_dirs, camera: config_module.Camera) -> tuple[str, str] | None:
    path = config_module.find_credential(
        [credential_dirs] if not isinstance(credential_dirs, (list, tuple)) else credential_dirs, camera.credential)
    if path is None:
        return None
    user, separator, password = path.read_text(encoding="utf-8").rstrip("\r\n").partition(":")
    return (user, password) if separator and user and password else None


def probe_camera(camera: config_module.Camera, credential_dirs, client_class=onvif.OnvifClient, *,
                 features: bool = False, share_client: bool = False) -> tuple[str, PtzTarget | None]:
    """(outcome, target) for one camera. ``failed`` covers a missing login, a camera that does
    not answer and a refused login; ``no_ptz`` means the camera answered and has no PTZ.
    ``share_client`` gives the target one client for all calls, so the profile's call spacing
    holds across commands. Nothing here raises or logs a secret."""
    try:
        login = read_login(credential_dirs, camera)
        if login is None:
            return FAILED, None
        user, password = login
        client = client_class(camera.onvif, user, password, ptz_profile=camera.ptz_profile, timeout=PROBE_TIMEOUT)
        capabilities = client.probe_capabilities()
        profiles = client.get_profiles()
        chosen = next((p for p in profiles if p.has_ptz), None)
        if chosen is None and capabilities["ptz"] and profiles:
            chosen = profiles[0]
        if chosen is None:
            return NO_PTZ, None
        found = {"ptz": True}
        if features:
            found.update(client.ptz_features(chosen.token))
    except (OSError, onvif.OnvifError) as exc:
        print(f"ptz probe skipped {camera.id}: {type(exc).__name__}", file=sys.stderr, flush=True)
        return FAILED, None
    if share_client:
        shared = client_class(camera.onvif, user, password, ptz_profile=camera.ptz_profile)
        factory: Callable[[], object] = lambda: shared  # noqa: E731
    else:
        factory = lambda c=camera, u=user, w=password: client_class(c.onvif, u, w, ptz_profile=c.ptz_profile)  # noqa: E731
    quirks = onvif.quirks_for(camera.ptz_profile)
    limit = min(onvif.MAX_MOVE_SECONDS, quirks.max_move_seconds)
    return READY, PtzTarget(camera.id, factory, chosen.token, found, max_seconds=limit, quirks=quirks)


class CommandLog:
    """Remember command IDs and the active ordered lease for each camera."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self.clock = clock
        self._seen: OrderedDict[tuple[str, str], float] = OrderedDict()
        self._leases: dict[str, dict] = {}
        self._retired: dict[str, float] = {}
        self._lock = threading.Lock()

    def claim(self, camera_id: str, command_id: str, lease_id: str, sequence: int, action: str) -> str:
        """Return accepted/duplicate or a refusal code; record order before camera I/O."""
        now = self.clock()
        with self._lock:
            while self._seen and (len(self._seen) > COMMAND_MEMORY_LIMIT
                                  or next(iter(self._seen.values())) < now - COMMAND_MEMORY_SECONDS):
                self._seen.popitem(last=False)
            self._retired = {lease: expiry for lease, expiry in self._retired.items() if expiry > now}
            key = (camera_id, command_id)
            if key in self._seen:
                return "duplicate"
            state = self._leases.get(camera_id)
            if state is None:
                if action != "stop":
                    return "ptz_control_expired"
                self._leases[camera_id] = {"id": lease_id, "sequence": sequence,
                                           "command_id": command_id, "expires": now + CONTROL_LEASE_SECONDS}
            elif state["id"] != lease_id:
                if lease_id in self._retired:
                    return "ptz_control_superseded"
                if action != "stop":
                    return "ptz_control_superseded"
                self._retired[state["id"]] = now + COMMAND_MEMORY_SECONDS
                if len(self._retired) > COMMAND_MEMORY_LIMIT:
                    oldest = min(self._retired, key=self._retired.get)
                    self._retired.pop(oldest, None)
                self._leases[camera_id] = {"id": lease_id, "sequence": sequence,
                                           "command_id": command_id, "expires": now + CONTROL_LEASE_SECONDS}
            else:
                if state["expires"] <= now:
                    return "ptz_control_expired"
                if sequence < state["sequence"] or (sequence == state["sequence"]
                                                     and command_id != state["command_id"]):
                    return "stale_ptz_command"
                state.update(sequence=sequence, command_id=command_id,
                             expires=now + CONTROL_LEASE_SECONDS)
            self._seen[key] = now
            return "accepted"

    def takes_control(self, camera_id: str, lease_id: str) -> bool:
        """True when a command with this lease would start a new lease for the camera."""
        with self._lock:
            state = self._leases.get(camera_id)
            return state is None or state["id"] != lease_id

    def release(self, camera_id: str, command_id: str) -> None:
        """A command that was refused or failed may be sent again with the same id."""
        with self._lock:
            self._seen.pop((camera_id, command_id), None)


class PtzNode:
    """The probe results, the controller and the command memory of this node."""

    def __init__(self, service, audit: Callable[[str, str, str, str], None] | None = None,
                 client_class=onvif.OnvifClient, clock: Callable[[], float] = time.monotonic) -> None:
        self.service = service
        self.client_class = client_class
        self.clock = clock
        self.retry_failed = RETRY_FAILED_SECONDS
        self.retry_no_ptz = RETRY_NO_PTZ_SECONDS
        self.commands = CommandLog(clock)
        self._audit_target = audit
        self._recent_audit: dict[tuple, float] = {}
        self._audit_lock = threading.Lock()
        self.controller = PtzController({}, self._audit)
        self.app = None
        self._state: dict[str, Probe] = {}
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._closed = threading.Event()
        self._thread: threading.Thread | None = None

    # -- audit ----------------------------------------------------------------------------

    def _audit(self, event: str, username: str, source: str, detail: str) -> None:
        """One row per movement start: an identical row inside a short window is dropped."""
        if self._audit_target is None:
            return
        key = (event, username, detail)
        now = self.clock()
        with self._audit_lock:
            if now - self._recent_audit.get(key, -1e9) < AUDIT_REPEAT_SECONDS:
                return
            self._recent_audit = {k: t for k, t in self._recent_audit.items() if now - t < AUDIT_REPEAT_SECONDS}
            self._recent_audit[key] = now
        try:
            self._audit_target(event, username, source, detail)
        except Exception as exc:   # an unreadable accounts database never stops a camera
            print(f"ptz audit failed: {type(exc).__name__}", file=sys.stderr, flush=True)

    # -- probing --------------------------------------------------------------------------

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="probe-ptz", daemon=True)
            self._thread.start()   # not in service.threads: shutdown must not wait for a slow camera

    def _run(self) -> None:
        stop = self.service.stop
        while not stop.is_set() and not self._closed.is_set():
            self.probe_due()
            self._wake.wait(LOOP_SECONDS)
            self._wake.clear()

    def _due(self, camera_id: str) -> bool:
        probe = self._state.get(camera_id)
        if probe is None:
            return True
        wait = {READY: None, FAILED: self.retry_failed, NO_PTZ: self.retry_no_ptz}[probe.outcome]
        return wait is not None and self.clock() - probe.at >= wait

    def probe_due(self) -> list[str]:
        """Probe every camera that has no result or whose result is due for a retry."""
        probed = []
        for camera in list(self.service.config.cameras):
            if self._closed.is_set() or self.service.stop.is_set():
                break
            with self._lock:
                due = self._due(camera.id)
            if due:
                self._probe(camera)
                probed.append(camera.id)
        return probed

    def _probe(self, camera: config_module.Camera) -> None:
        outcome, target = probe_camera(camera, self.service.credential_dirs, self.client_class,
                                       features=True, share_client=True)
        current = next((c for c in self.service.config.cameras if c.id == camera.id), None)
        if current != camera or self._closed.is_set():
            return   # the camera changed or went away while the probe ran; the next round redoes it
        with self._lock:
            if outcome == READY and target is not None:
                self.controller.add_target(target)
                self._state[camera.id] = Probe(READY, self.clock(), {
                    "ptz": True, "zoom": bool(target.capabilities.get("zoom")),
                    "presets": bool(target.capabilities.get("presets"))})
            else:
                self._state[camera.id] = Probe(outcome, self.clock())
        if outcome == READY and self.app is not None and getattr(self.app, "ptz", None) is None:
            self.app.ptz = self.controller   # the emergency pages show PTZ once a camera can move

    def forget(self, camera_ids) -> None:
        """Drop what was learned about cameras that were changed or removed, and probe again."""
        for camera_id in camera_ids:
            with self._lock:
                self._state.pop(camera_id, None)
            self.controller.remove_target(camera_id)
        self._wake.set()

    def status(self, camera_id: str) -> Probe | None:
        with self._lock:
            probe = self._state.get(camera_id)
            if probe is not None and probe.outcome == FAILED \
                    and self.clock() - probe.at >= REQUEST_REPROBE_SECONDS:
                probe.at = self.clock() - self.retry_failed   # a request brings the retry forward
                self._wake.set()
            return probe

    def capabilities(self, camera_id: str) -> dict:
        with self._lock:
            probe = self._state.get(camera_id)
        return dict(probe.capabilities) if probe is not None and probe.outcome == READY else dict(NO_CAPABILITIES)

    def close(self) -> None:
        self._closed.set()
        self._wake.set()
        self.controller.close()


def camera_capabilities(service, camera_id: str) -> dict:
    """The probed capabilities for the camera list; all false before a probe found PTZ."""
    node = getattr(service, "ptz_node", None)
    return node.capabilities(camera_id) if node is not None else dict(NO_CAPABILITIES)


# -- routes --------------------------------------------------------------------------------------

def _unavailable(message: str) -> ApiError:
    return ApiError(503, "ptz_unavailable", message, {"Retry-After": "5"})


def _failure(exc: PtzError) -> ApiError:
    if exc.code == "preset-not-found":
        return ApiError(404, "preset_not_found", "the camera reports no such preset")
    if exc.code == "ptz-busy":
        return ApiError(409, "ptz_busy", "another command for this camera is still running")
    if exc.code == "ptz-unavailable":
        # The controller has no PTZ for the camera, the same answer as a probe that found no PTZ.
        return ApiError(409, "ptz_unsupported", "the camera reports no PTZ")
    if exc.code == "presets-unsupported":
        return ApiError(409, "presets_unsupported", "the camera reports no presets")
    if exc.status == 400:
        return ApiError(400, "no_movement" if exc.code == "no-movement" else "invalid_field",
                        "the command is outside what the node accepts")
    return _unavailable("the camera's control connection did not answer")


def _preset_failure(exc: PtzError) -> ApiError:
    if exc.code == "presets-full":
        return ApiError(409, "presets_full", f"the camera already holds {MAX_PRESETS} presets")
    return _failure(exc)


def _resolve(request: Request, need: str | None = None) -> tuple[PtzNode, str, dict]:
    """(node, camera id, capabilities) for a camera that can do ``need``; raises the contract's error."""
    if request.peer is None or request.peer.role != "hub":
        raise ApiError(403, "forbidden", "only the hub may drive a camera")
    context: NodeContext = request.context
    camera = camera_of(context, request.params["camera"])
    node: PtzNode | None = getattr(context.service, "ptz_node", None)
    if node is None:
        raise _unavailable("PTZ is not running on this node")
    probe = node.status(camera.id)
    if probe is None or probe.outcome == FAILED:
        raise _unavailable("the camera has not answered the node's probe")
    if probe.outcome == NO_PTZ:
        raise ApiError(409, "ptz_unsupported", "the camera reports no PTZ")
    found = probe.capabilities
    if need is not None and not found.get(need):
        raise ApiError(409, f"{need}_unsupported", f"the camera reports no {need}")
    return node, camera.id, found


def _speed(body: dict, name: str) -> float:
    value = body.get(name, 0)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) \
            or not -1 <= value <= 1:
        raise ApiError(400, "invalid_field", f"{name} must be a number from -1 to 1")
    return float(value)


def post_command(request: Request) -> Response:
    if request.peer is None or request.peer.role != "hub":
        raise ApiError(403, "forbidden", "only the hub may drive a camera")
    body = request.json()
    if not isinstance(body, dict):
        raise ApiError(400, "invalid_body", "the body must be a JSON object")
    unknown = set(body) - COMMAND_FIELDS
    if unknown:
        raise ApiError(400, "unknown_field", f"unknown fields: {', '.join(sorted(unknown))}")
    command_id, action = body.get("command_id"), body.get("action")
    if not isinstance(command_id, str) or not UUID.match(command_id):
        raise ApiError(400, "invalid_field", "command_id must be a UUID")
    lease_id = body.get("lease_id")
    if not isinstance(lease_id, str) or not UUID.match(lease_id):
        raise ApiError(400, "invalid_field", "lease_id must be a UUID")
    sequence = body.get("sequence")
    if isinstance(sequence, bool) or not isinstance(sequence, int) or not 1 <= sequence <= 9_007_199_254_740_991:
        raise ApiError(400, "invalid_field", "sequence must be a positive safe integer")
    if action not in ("move", "stop", "recall_preset"):
        raise ApiError(400, "invalid_field", "action must be move, stop or recall_preset")
    pan = tilt = zoom = 0.0
    duration_ms = preset_id = None
    if action == "move":
        pan, tilt, zoom = _speed(body, "pan"), _speed(body, "tilt"), _speed(body, "zoom")
        duration_ms = body.get("duration_ms")
        if isinstance(duration_ms, bool) or not isinstance(duration_ms, int) or not 1 <= duration_ms <= MAX_DURATION_MS:
            raise ApiError(400, "invalid_field", f"duration_ms must be 1 to {MAX_DURATION_MS}")
        if pan == tilt == zoom == 0.0:
            raise ApiError(400, "no_movement", "a move needs a non-zero pan, tilt or zoom")
    elif action == "recall_preset":
        preset_id = body.get("preset_id")
        if not isinstance(preset_id, str) or not PRESET_ID.match(preset_id):
            raise ApiError(400, "invalid_field", "preset_id is required and must be a preset token")
    node, camera_id, found = _resolve(request, "presets" if action == "recall_preset" else None)
    if action == "move" and zoom != 0.0 and not found.get("zoom"):
        raise ApiError(409, "zoom_unsupported", "the camera reports no zoom")
    # The stop that takes control only reaches a camera that is moving: an idle one needs no stop, and
    # the user's first press waits for this call.
    idle_takeover = action == "stop" and node.commands.takes_control(camera_id, lease_id) \
        and not node.controller.moving(camera_id)
    claimed = node.commands.claim(camera_id, command_id, lease_id, sequence, action)
    trace: dict = {}
    if claimed == "duplicate":
        _log_command(request, camera_id, action, claimed, "duplicate", trace, "-")
        return Response(202, {"command_id": command_id, "outcome": "duplicate"})
    if claimed != "accepted":
        _log_command(request, camera_id, action, claimed, "refused", trace, "-")
        messages = {
            "ptz_control_expired": "acquire a new control lease before sending commands",
            "ptz_control_superseded": "another lease took control of this camera",
            "stale_ptz_command": "a newer command has already been accepted",
        }
        raise ApiError(409, claimed, messages[claimed])
    who, source = f"hub:{request.peer.node_id}", request.client_ip or "-"
    stop = "skipped" if idle_takeover else "-"
    try:
        if action == "move":
            used = node.controller.move(camera_id, who, source, pan, tilt, zoom, duration_ms / 1000, trace=trace)
            trace["duration"] = used
        elif action == "stop":
            if not idle_takeover:
                node.controller.stop(camera_id, who, source, trace=trace)
                stop = "ok"
        else:
            node.controller.goto_preset(camera_id, who, source, preset_id, trace=trace)   # refuses unknown tokens
    except PtzError as exc:
        node.commands.release(camera_id, command_id)
        refusal = _failure(exc)
        _log_command(request, camera_id, action, claimed, "refused" if refusal.status < 500 else "failed", trace,
                     "failed" if action == "stop" else stop)
        raise refusal from None
    _log_command(request, camera_id, action, claimed, "accepted", trace, stop)
    return Response(202, {"command_id": command_id, "outcome": "accepted"})


def _log_command(request: Request, camera_id: str, action: str, claim: str, outcome: str, trace: dict,
                 stop: str) -> None:
    """One INFO line per command: the claim, the camera's PTZ profile, the waits the node spent
    before the camera, the SOAP time and, for a move, the duration sent after the profile's cap.
    The request id is the hub's when the hub sent one. No lease, token or address."""
    def ms(key: str) -> int:
        return round(trace.get(key, 0.0) * 1000)
    try:
        profile = camera_of(request.context, camera_id).ptz_profile or onvif.DEFAULT_PTZ_PROFILE
    except ApiError:
        profile = "-"
    duration = str(ms("duration")) if "duration" in trace else "-"
    LOG.info("ptz command action=%s camera=%r ptz_profile=%s request=%s claim=%s outcome=%s duration_ms=%s "
             "settle_ms=%d interval_ms=%d soap_ms=%d stop=%s", action, camera_id, profile, request.request_id,
             claim, outcome, duration, ms("settle"), ms("interval"), ms("soap"), stop)


def _presets(node: PtzNode, camera_id: str) -> list[dict]:
    try:
        found = node.controller.presets(camera_id)
    except PtzError as exc:
        raise _failure(exc) from None
    return [{"token": p["token"], "name": p.get("name") or p["token"]} for p in found
            if isinstance(p.get("token"), str) and PRESET_ID.match(p["token"])][:MAX_PRESETS]


def post_preset(request: Request) -> Response:
    """Save the camera's current position as a preset. The camera picks the token unless
    ``preset_id`` names one, which overwrites that preset."""
    if request.peer is None or request.peer.role != "hub":
        raise ApiError(403, "forbidden", "only the hub may save a preset")
    body = request.json()
    if not isinstance(body, dict):
        raise ApiError(400, "invalid_body", "the body must be a JSON object")
    unknown = set(body) - PRESET_FIELDS
    if unknown:
        raise ApiError(400, "unknown_field", f"unknown fields: {', '.join(sorted(unknown))}")
    try:
        name = onvif.check_preset_name(body.get("name"))
    except ValueError:
        raise ApiError(400, "invalid_field", f"name must be 1 to {onvif.MAX_PRESET_NAME} characters, "
                                             "without control characters") from None
    preset_id = body.get("preset_id")
    if preset_id is not None and (not isinstance(preset_id, str) or not PRESET_ID.match(preset_id)):
        raise ApiError(400, "invalid_field", "preset_id must be a preset token")
    node, camera_id, _ = _resolve(request, "presets")
    who, source = f"hub:{request.peer.node_id}", request.client_ip or "-"
    try:
        token = node.controller.save_preset(camera_id, who, source, name, preset_id, max_presets=MAX_PRESETS)
    except PtzError as exc:
        raise _preset_failure(exc) from None
    if not PRESET_ID.match(token):
        raise _unavailable("the camera returned a preset token the node cannot use")
    return Response(201, {"id": token, "name": name})


def delete_preset(request: Request) -> Response:
    if request.peer is None or request.peer.role != "hub":
        raise ApiError(403, "forbidden", "only the hub may remove a preset")
    preset_id = request.params["preset"]
    node, camera_id, _ = _resolve(request, "presets")
    if not PRESET_ID.match(preset_id) or not any(p["token"] == preset_id for p in _presets(node, camera_id)):
        raise ApiError(404, "preset_not_found", "the camera reports no such preset")
    who, source = f"hub:{request.peer.node_id}", request.client_ip or "-"
    try:
        node.controller.remove_preset(camera_id, who, source, preset_id)
    except PtzError as exc:
        raise _preset_failure(exc) from None
    return Response(200, {"id": preset_id})


def get_capabilities(request: Request) -> Response:
    if request.peer is None or request.peer.role != "hub":
        raise ApiError(403, "forbidden", "only the hub may read PTZ capabilities")
    context: NodeContext = request.context
    camera = camera_of(context, request.params["camera"])
    node: PtzNode | None = getattr(context.service, "ptz_node", None)
    probe = node.status(camera.id) if node is not None else None
    found = probe.capabilities if probe is not None and probe.outcome == READY else NO_CAPABILITIES
    return Response(200, {"camera_id": camera.id, "probed": probe is not None and probe.outcome != FAILED,
                          "ptz": found["ptz"], "zoom": found["zoom"], "presets": found["presets"],
                          "max_duration_ms": MAX_DURATION_MS})


def get_presets(request: Request) -> Response:
    node, camera_id, _ = _resolve(request, "presets")
    return Response(200, {"presets": [{"id": p["token"], "name": p["name"][:100]}
                                      for p in _presets(node, camera_id)]})


def register_ptz_routes(router: Router) -> None:
    # Both roles reach the handlers so that the wrong one gets 403, not the router's 401.
    router.add("POST", "/v1/ptz/{camera}", post_command, roles=("hub", "vision"), max_body=MAX_BODY_BYTES)
    router.add("GET", "/v1/ptz/{camera}/capabilities", get_capabilities, roles=("hub", "vision"))
    router.add("GET", "/v1/ptz/{camera}/presets", get_presets, roles=("hub", "vision"))
    router.add("POST", "/v1/ptz/{camera}/presets", post_preset, roles=("hub", "vision"), max_body=MAX_BODY_BYTES)
    router.add("DELETE", "/v1/ptz/{camera}/presets/{preset}", delete_preset, roles=("hub", "vision"))
