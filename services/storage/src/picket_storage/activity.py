"""``POST /v1/activity``: where the vision node saw motion, an object or an event.

Windows arrive per camera with a window ID and a revision (contract ``ActivityWindow``). Storage
keeps the highest revision of each window in ``state.sqlite3`` and ignores an equal or lower one,
so a vision node that was away may resend its outbox in any order. A repeated report ID returns
the stored receipt. A report is validated whole before anything is written, and applied in one
transaction.

An unknown camera is 404 ``unknown_camera``: the vision node treats it as temporary because a
camera is added to the two nodes one after the other. Only the role ``vision`` may call (403
otherwise). The windows are not in the change feed.
"""

from __future__ import annotations

import re

from .ids import valid_uuid
from .node_routes import IDENTIFIER, NodeContext, TIMESTAMP, timestamp
from .server import ApiError, Request, Response, Router

MAX_WINDOWS = 500
MAX_BODY_BYTES = 512 * 1024
KINDS = ("motion", "object", "event")
LABEL = re.compile(r"^[a-z][a-z0-9_ ]{0,39}$")
REPORT_KEYS = {"report_id", "camera_id", "windows"}
REQUIRED = {"window_id", "revision", "kind", "start_utc", "end_utc"}
ALLOWED = REQUIRED | {"label", "event_id"}


def _window(item, number: int) -> dict:
    where = f"windows[{number}]"
    if not isinstance(item, dict) or REQUIRED - set(item) or set(item) - ALLOWED:
        raise ApiError(400, "invalid_window", f"{where} needs {', '.join(sorted(REQUIRED))}")
    if not isinstance(item["window_id"], str) or not valid_uuid(item["window_id"]):
        raise ApiError(400, "invalid_window", f"{where}.window_id must be a lowercase UUID")
    revision = item["revision"]
    if isinstance(revision, bool) or not isinstance(revision, int) or not 1 <= revision <= 2**53:
        raise ApiError(400, "invalid_window", f"{where}.revision must be a positive integer")
    if item["kind"] not in KINDS:
        raise ApiError(400, "invalid_window", f"{where}.kind must be motion, object or event")
    start = _time(item["start_utc"], f"{where}.start_utc")
    if item["end_utc"] is not None and _time(item["end_utc"], f"{where}.end_utc") < start:
        raise ApiError(400, "invalid_window", f"{where} ends before it starts")
    if "label" in item and (not isinstance(item["label"], str) or not LABEL.match(item["label"])):
        raise ApiError(400, "invalid_window", f"{where}.label is not a valid label")
    if "event_id" in item and (not isinstance(item["event_id"], str) or not valid_uuid(item["event_id"])):
        raise ApiError(400, "invalid_window", f"{where}.event_id must be a lowercase UUID")
    return item


def _time(value, name: str):
    if not isinstance(value, str) or not TIMESTAMP.match(value):
        raise ApiError(400, "invalid_window", f"{name} must be a UTC time ending in Z")
    return timestamp(value, name)


def post_activity(request: Request) -> Response:
    context: NodeContext = request.context
    if request.peer is None or request.peer.role != "vision":
        raise ApiError(403, "forbidden", "only a vision node may report activity")
    body = request.json()
    if not isinstance(body, dict) or set(body) != REPORT_KEYS:
        raise ApiError(400, "invalid_report", "the body needs report_id, camera_id and windows")
    report_id, camera_id, windows = body["report_id"], body["camera_id"], body["windows"]
    if not isinstance(report_id, str) or not valid_uuid(report_id):
        raise ApiError(400, "invalid_report", "report_id must be a lowercase UUID")
    if not isinstance(camera_id, str) or not IDENTIFIER.match(camera_id):
        raise ApiError(400, "invalid_report", "camera_id is not a valid identifier")
    if not isinstance(windows, list) or not 1 <= len(windows) <= MAX_WINDOWS:
        raise ApiError(400, "invalid_report", f"windows holds 1 to {MAX_WINDOWS} items")
    checked = [_window(item, number) for number, item in enumerate(windows)]
    if camera_id not in {camera.id for camera in context.config.cameras}:
        raise ApiError(404, "unknown_camera", "storage does not record this camera")
    try:
        receipt = context.state.apply_activity(report_id, camera_id, checked)
    except ValueError as exc:
        raise ApiError(400, "window_conflict", str(exc)) from exc
    return Response(200, receipt)


def register_activity_routes(router: Router) -> None:
    router.add("POST", "/v1/activity", post_activity, roles=("hub", "vision"), max_body=MAX_BODY_BYTES)
