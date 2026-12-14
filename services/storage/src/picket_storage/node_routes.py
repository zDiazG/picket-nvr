"""Node routes of the storage API (OpenAPI ``storage.openapi.yaml``, contracts 0.9.0).

  GET /v1/health      hub, vision   role, instance, readiness, recorders, reserve, open alerts
  GET /v1/cameras     hub, vision   IDs, names, profile (main or sub), vendor, ptz_profile, managed, credential_set;
                                    no address, no credential
  GET /v1/coverage    hub           recorded, gap and uncertain intervals, paged by cursor
  GET /v1/changes     hub           published and deleted items after a cursor
  PUT /v1/clips/{id}                vision (ingest.py)
  PUT /v1/segments/{id}             vision (ingest.py)
  GET /v1/media/{id}      hub           (media_route.py)
  POST /v1/activity        vision        (activity.py)

Camera writes, probe and test are in camera_api.py (hub only, ADR-0028).
PTZ for the hub is in ptz_node.py. Not here: PUT /v1/notify (a later milestone).
Handlers take the shared ``NodeContext`` from ``request.context``.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from . import config as config_module, retention
from .identity_snapshot import register_identity_route
from .index import Index
from .server import ApiError, Request, Response, Router
from .state import CursorExpired, CursorInvalid, StateDb
from .timeutil import format_utc, parse_utc

NODE_VERSION = "0.1.0"
MAX_WINDOW = timedelta(days=31)
PAGE_ITEMS = 500
COVERAGE_CURSOR_TTL_SECONDS = 15 * 60
IDENTIFIER = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")
TIMESTAMP = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,6})?Z$")


@dataclass
class NodeContext:
    """What the handlers need from the running node. ``service`` supplies recorder state,
    open alerts and the stop flag; tests may pass any object with those attributes."""

    config: config_module.Config
    index: Index
    state: StateDb
    root: Path
    service: Any = None
    ffmpeg_probe_timeout: float = 60.0
    extra: dict = field(default_factory=dict)


def timestamp(text: str | None, name: str) -> datetime:
    if text is None:
        raise ApiError(400, "missing_parameter", f"{name} is required")
    if not TIMESTAMP.match(text):
        raise ApiError(400, "invalid_timestamp", f"{name} must be a UTC time ending in Z")
    try:
        return parse_utc(text)
    except ValueError as exc:
        raise ApiError(400, "invalid_timestamp", f"{name} is not a valid time") from exc


def camera_of(context: NodeContext, name: str | None) -> config_module.Camera:
    if name is None:
        raise ApiError(400, "missing_parameter", "camera is required")
    if not IDENTIFIER.match(name):
        raise ApiError(400, "invalid_identifier", "camera is not a valid identifier")
    for camera in context.config.cameras:
        if camera.id == name:
            return camera
    raise ApiError(404, "not_found", "no such camera")


# -- health and cameras --------------------------------------------------------------------------

def recorder_states(context: NodeContext) -> list[dict]:
    service = context.service
    newest: dict[str, str] = {}
    with context.index.lock:
        for camera, end in context.index.db.execute(
                "SELECT camera_id, MAX(end_utc) FROM segments WHERE kind='continuous' GROUP BY camera_id"):
            newest[camera] = end
    open_alerts = set(service.alert_state.data["open"]) if service is not None else set()
    running = service is not None and not service.stop.is_set()
    states = []
    for camera in context.config.cameras:
        if not running or camera.id not in service.recorders:
            state = "stopped"
        elif f"recorder-stopped:{camera.id}" in open_alerts:
            state = "unreachable"
        else:
            state = "recording"
        states.append({"camera_id": camera.id, "state": state, "last_segment_utc": newest.get(camera.id)})
    return states


def health(request: Request) -> Response:
    context: NodeContext = request.context
    service = context.service
    open_alerts = len(service.alert_state.data["open"]) if service is not None else 0
    return Response(200, {
        "role": "storage",
        "instance_id": context.config.instance_id,
        "version": NODE_VERSION,
        "ready": service is not None and not service.stop.is_set(),
        "recorders": recorder_states(context),
        "reserve": {"free_bytes": retention.free_bytes(context.root),
                    "reserve_bytes": context.config.reserve_bytes},
        "open_alerts": open_alerts,
    })


def cameras(request: Request) -> Response:
    context: NodeContext = request.context
    from .camera_api import camera_view   # late: camera_api imports this module
    # ptz, zoom and presets come from the node's ONVIF probe (ptz_node.py).
    return Response(200, {"cameras": [camera_view(context.service, camera) for camera in context.config.cameras]})


# -- coverage ------------------------------------------------------------------------------------

STATE_RANK = {"recorded": 0, "uncertain": 1, "gap": 2}


def _query_hash(camera: str, start: datetime, end: datetime) -> str:
    return hashlib.sha256(f"{camera}|{format_utc(start)}|{format_utc(end)}".encode()).hexdigest()[:12]


def _encode_cursor(query: str, item: dict) -> str:
    payload = {"q": query, "t": int(time.time()), "k": [format_utc(item["start"]), format_utc(item["end"]),
                                                          STATE_RANK[item["state"]]]}
    return base64.urlsafe_b64encode(json.dumps(payload, separators=(",", ":")).encode()).decode().rstrip("=")


def _decode_cursor(text: str, query: str) -> tuple[str, str, int]:
    try:
        padded = text + "=" * (-len(text) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded.encode()))
        issued, key, cursor_query = int(payload["t"]), payload["k"], payload["q"]
        position = (str(key[0]), str(key[1]), int(key[2]))
    except (ValueError, KeyError, TypeError, IndexError) as exc:
        raise ApiError(400, "invalid_cursor", "the cursor is not valid") from exc
    if cursor_query != query:
        raise ApiError(400, "invalid_cursor", "the cursor belongs to another query")
    if time.time() - issued > COVERAGE_CURSOR_TTL_SECONDS:
        raise ApiError(410, "cursor_expired", "the cursor expired; run a bounded rescan")
    return position


def _audio_complete(state: str | None) -> bool | None:
    """The contract's audio_complete: null without an audio track; false when the track is short
    or not measured yet."""
    if state == "none":
        return None
    return state == "complete"


def _interval(item: dict) -> dict:
    body = {"start_utc": format_utc(item["start"]), "end_utc": format_utc(item["end"]), "state": item["state"]}
    if "media_ids" in item:
        body["media_ids"] = item["media_ids"]
    if "segments" in item:
        body["segments"] = [{"media_id": s["media_id"], "start_utc": format_utc(s["start"]),
                             "duration_ms": s["duration_ms"], "audio_complete": _audio_complete(s["audio_state"])}
                            for s in item["segments"]]
    if item.get("origin"):
        body["origin"] = item["origin"]
        body["source_node_id"] = item["source_node_id"]
    return body


def coverage(request: Request) -> Response:
    context: NodeContext = request.context
    query = request.query
    camera = camera_of(context, query.get("camera"))
    start, end = timestamp(query.get("from"), "from"), timestamp(query.get("to"), "to")
    if end <= start:
        raise ApiError(400, "invalid_window", "to must be after from")
    if end - start > MAX_WINDOW:
        raise ApiError(400, "window_too_large", "a coverage query spans at most 31 days")
    qhash = _query_hash(camera.id, start, end)
    if len(query.get("cursor", "")) > 512:
        raise ApiError(400, "invalid_cursor", "the cursor is too long")
    after = _decode_cursor(query["cursor"], qhash) if query.get("cursor") else None

    context.index.measure_missing(camera.id, start, end, context.root)
    items = context.index.coverage_detail(camera.id, start, end)
    if after is not None:
        items = [item for item in items
                 if (format_utc(item["start"]), format_utc(item["end"]), STATE_RANK[item["state"]]) > after]
    page, rest = items[:PAGE_ITEMS], items[PAGE_ITEMS:]
    return Response(200, {
        "camera_id": camera.id,
        "intervals": [_interval(item) for item in page],
        "next_cursor": _encode_cursor(qhash, page[-1]) if rest else None,
    })


# -- changes -------------------------------------------------------------------------------------

def changes(request: Request) -> Response:
    context: NodeContext = request.context
    limit_text = request.query.get("limit", "100")
    if not limit_text.isdigit() or not 1 <= int(limit_text) <= PAGE_ITEMS:
        raise ApiError(400, "invalid_limit", "limit must be 1 to 500")
    cursor = request.query.get("cursor")
    if cursor is not None and len(cursor) > 512:
        raise ApiError(400, "invalid_cursor", "the cursor is too long")
    try:
        rows, next_cursor = context.state.changes_after(cursor, int(limit_text))
    except CursorInvalid as exc:
        raise ApiError(400, "invalid_cursor", "the cursor is not valid") from exc
    except CursorExpired as exc:
        raise ApiError(410, "cursor_expired", "the cursor expired; run a bounded rescan of coverage") from exc
    return Response(200, {"changes": rows, "next_cursor": next_cursor})


def register_node_routes(router: Router) -> None:
    register_identity_route(router)
    router.add("GET", "/v1/health", health, roles=("hub", "vision"))
    router.add("GET", "/v1/cameras", cameras, roles=("hub", "vision"))
    router.add("GET", "/v1/coverage", coverage, roles=("hub",))
    router.add("GET", "/v1/changes", changes, roles=("hub",))
