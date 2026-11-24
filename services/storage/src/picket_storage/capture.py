"""Manual capture sessions on the storage node (ADR-0033, contract 0.9.0 unreleased).

The Hub asks for a session with a request ID and a deadline it has computed. This node owns
the session. It reads the shared ``main`` restream, so the capture opens no camera session,
and it publishes one clip part per ``part_seconds`` of the session, measured from its start.
A part shorter than five seconds (a tail at the deadline or at a stop) is never published.

Each session runs in its own thread. A repeated request ID returns the same session. A start
while a session is active returns that session and changes nothing. The deadline is the
limit: the node never extends it. A stop ends the part being written at the stop, and it is
published with its actual end. Sessions and their parts are kept in one JSON file, written
atomically; a restart marks the active sessions and their writing parts ``interrupted``, and
never resumes them.

Not in this version: assembling an interval from the ``sub`` archive when ``main`` is down.
A session whose part cannot record after the retries ends ``failed``; no fallback is claimed.

Routes (hub role only; anything else gets 403):

  POST   /v1/capture/{camera}   start, or return the active session; 201 new, 200 otherwise
  GET    /v1/capture/{camera}   the active session, or 404 capture_not_active
  DELETE /v1/capture/{camera}   stop the active session; 200, or 404 capture_not_active
  GET    /v1/clips              published clips and clip parts of one camera, by time
"""

from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

from . import media, publish
from .ids import uuid7
from .node_routes import NodeContext, camera_of
from .recorder import AUDIO_BITRATE, RTSP_TIMEOUT_US, SEGMENT_MOVFLAGS
from .server import ApiError, Request, Response, Router
from .timeutil import format_utc, parse_utc

TAIL_MIN_SECONDS = 5.0
CAPTURE_START_BODY_BYTES = 4096
PART_SECONDS_BOUNDS = (300, 3600)
RECORD_ATTEMPTS = 3
RETRY_PAUSE_SECONDS = 2.0
STOP_GRACE_SECONDS = 20.0
PROFILES = ("main",)
ACTIVE_STATES = ("starting", "recording", "stopping")
UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
CATEGORY = "manual"


class CaptureError(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def main_stream_url(port: int, camera_id: str) -> str:
    """The loopback restream of the camera's main profile. The restreamer holds the camera login."""
    return f"rtsp://127.0.0.1:{port}/{camera_id}_main"


@dataclass
class Part:
    clip_id: str
    index: int
    start: datetime
    end: datetime
    state: str = "writing"          # writing | published | interrupted | discarded
    sha256: str | None = None

    def view(self) -> dict:
        return {"clip_id": self.clip_id, "index": self.index, "start": format_utc(self.start),
                "end": format_utc(self.end), "state": self.state, "sha256": self.sha256}


@dataclass
class Session:
    session_id: str
    camera_id: str
    request_id: str
    state: str
    started_at: datetime
    deadline: datetime
    part_seconds: int
    requested_profile: str = "main"
    actual_profile: str | None = None
    fallback_reason: str | None = None
    stop_reason: str | None = None
    parts: list[Part] = field(default_factory=list)

    @property
    def active(self) -> bool:
        return self.state in ACTIVE_STATES

    def view(self) -> dict:
        return {
            "session_id": self.session_id, "camera_id": self.camera_id, "request_id": self.request_id,
            "state": self.state, "started_at": format_utc(self.started_at), "deadline": format_utc(self.deadline),
            "part_seconds": self.part_seconds, "requested_profile": self.requested_profile,
            "actual_profile": self.actual_profile, "fallback_reason": self.fallback_reason,
            "stop_reason": self.stop_reason, "parts": [part.view() for part in self.parts],
        }

    def stored(self) -> dict:
        return {"session_id": self.session_id, "camera_id": self.camera_id, "request_id": self.request_id,
                "state": self.state, "started_at": format_utc(self.started_at),
                "deadline": format_utc(self.deadline), "part_seconds": self.part_seconds,
                "requested_profile": self.requested_profile, "actual_profile": self.actual_profile,
                "fallback_reason": self.fallback_reason, "stop_reason": self.stop_reason,
                "parts": [{"clip_id": p.clip_id, "index": p.index, "start": format_utc(p.start),
                           "end": format_utc(p.end), "state": p.state, "sha256": p.sha256} for p in self.parts]}

    @classmethod
    def load(cls, data: dict) -> "Session":
        parts = [Part(clip_id=p["clip_id"], index=p["index"], start=parse_utc(p["start"]), end=parse_utc(p["end"]),
                      state=p["state"], sha256=p["sha256"]) for p in data["parts"]]
        return cls(session_id=data["session_id"], camera_id=data["camera_id"], request_id=data["request_id"],
                   state=data["state"], started_at=parse_utc(data["started_at"]), deadline=parse_utc(data["deadline"]),
                   part_seconds=data["part_seconds"], requested_profile=data["requested_profile"],
                   actual_profile=data["actual_profile"], fallback_reason=data["fallback_reason"],
                   stop_reason=data["stop_reason"], parts=parts)


class CaptureManager:
    """Owns the sessions of one node. ``source_for(camera_id)`` names the main restream or None."""

    def __init__(self, *, root: Path, state_path: Path, instance_id: str, node_id: str,
                 source_for: Callable[[str], str | None], on_publish: Callable[[dict], None] | None = None,
                 ffmpeg: str = "ffmpeg", clock: Callable[[], datetime] | None = None,
                 command_for: Callable[[str, Path, float], list[str]] | None = None) -> None:
        self.root, self.state_path = Path(root), Path(state_path)
        self.instance_id, self.node_id = instance_id, node_id
        self.source_for, self.on_publish, self.ffmpeg = source_for, on_publish, ffmpeg
        # Builds the recording command. Production reads the restream; tests read a synthetic source.
        self.command_for = command_for or self._restream_command
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.lock = threading.RLock()
        self.sessions: dict[str, Session] = {}
        self.by_request: dict[str, str] = {}
        self.by_camera: dict[str, str] = {}
        self.stops: dict[str, threading.Event] = {}
        self.threads: dict[str, threading.Thread] = {}
        self._load()

    # -- persistence ----------------------------------------------------------------------------

    def _load(self) -> None:
        if not self.state_path.exists():
            return
        data = json.loads(self.state_path.read_text(encoding="utf-8"))
        for item in data.get("sessions", []):
            session = Session.load(item)
            if session.active:   # the process that ran it is gone: never resume a user's capture
                session.state, session.stop_reason = "interrupted", "restart"
                for part in session.parts:
                    if part.state == "writing":
                        part.state = "interrupted"
            self.sessions[session.session_id] = session
            self.by_request[session.request_id] = session.session_id
        if any(s.stop_reason == "restart" and s.state == "interrupted" for s in self.sessions.values()):
            self._save()

    def _save(self) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.state_path.with_suffix(".tmp")
        payload = {"version": 1, "sessions": [s.stored() for s in self.sessions.values()]}
        with temporary.open("w", encoding="utf-8") as stream:
            json.dump(payload, stream, sort_keys=True, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, 0o600)
        os.replace(temporary, self.state_path)
        media.fsync_dir(self.state_path.parent)

    # -- the operations the routes call ----------------------------------------------------------

    def start(self, camera_id: str, request_id: str, deadline: datetime, part_seconds: int,
              requested_profile: str = "main") -> tuple[Session, bool]:
        """(session, created). A known request ID or an active session is returned unchanged."""
        with self.lock:
            if request_id in self.by_request:
                return self.sessions[self.by_request[request_id]], False
            active_id = self.by_camera.get(camera_id)
            if active_id is not None:
                return self.sessions[active_id], False
            now = self.clock()
            if deadline <= now:
                raise CaptureError(400, "invalid_field", "the deadline is not in the future")
            if requested_profile not in PROFILES:
                raise CaptureError(400, "invalid_field", "requested_profile must be main")
            source = self.source_for(camera_id)
            if source is None:
                raise CaptureError(503, "capture_source_unavailable", "the main stream of this camera is not available")
            session = Session(session_id=uuid7(), camera_id=camera_id, request_id=request_id, state="starting",
                              started_at=now, deadline=deadline, part_seconds=part_seconds,
                              requested_profile=requested_profile)
            self.sessions[session.session_id] = session
            self.by_request[request_id] = session.session_id
            self.by_camera[camera_id] = session.session_id
            stop = threading.Event()
            self.stops[session.session_id] = stop
            self._save()
            thread = threading.Thread(target=self._run, args=(session.session_id, source),
                                      name=f"capture-{camera_id}", daemon=True)
            self.threads[session.session_id] = thread
            thread.start()
            return session, True

    def status(self, camera_id: str) -> Session | None:
        with self.lock:
            active_id = self.by_camera.get(camera_id)
            return self.sessions[active_id] if active_id else None

    def stop(self, camera_id: str) -> Session:
        with self.lock:
            active_id = self.by_camera.get(camera_id)
            if active_id is None:
                raise CaptureError(404, "capture_not_active", "no capture session is active for this camera")
            session = self.sessions[active_id]
            if session.state != "stopping":
                session.state, session.stop_reason = "stopping", "user"
                self._save()
            self.stops[active_id].set()
            return session

    def close(self) -> None:
        """Stop every session for a shutdown. Their parts are published up to the stop."""
        with self.lock:
            active = [s for s in self.sessions.values() if s.active]
            for session in active:
                self.stops[session.session_id].set()
            threads = [self.threads[s.session_id] for s in active if s.session_id in self.threads]
        for thread in threads:
            thread.join(timeout=STOP_GRACE_SECONDS + 10)
        with self.lock:
            for session in active:
                if session.active:
                    session.state, session.stop_reason = "interrupted", "restart"
                    self.by_camera.pop(session.camera_id, None)
            self._save()

    # -- one session ------------------------------------------------------------------------------

    def _run(self, session_id: str, source: str) -> None:
        session, stop = self.sessions[session_id], self.stops[session_id]
        index, failures, reason = 0, 0, "deadline"
        try:
            while True:
                now = self.clock()
                if stop.is_set():
                    reason = "user"
                    break
                start = session.started_at + timedelta(seconds=index * session.part_seconds)
                if now >= session.deadline or start >= session.deadline:
                    reason = "deadline"
                    break
                end = min(start + timedelta(seconds=session.part_seconds), session.deadline)
                part = Part(clip_id=uuid7(), index=index, start=start, end=end)
                with self.lock:
                    session.parts.append(part)
                    session.state = "stopping" if stop.is_set() else "recording"
                    self._save()
                staged = self._staged_path(session, part)
                outcome = self._record(source, staged, part, stop)
                if outcome == "failed":
                    failures += 1
                    part.state = "interrupted"
                    with self.lock:
                        self._save()
                    if failures >= RECORD_ATTEMPTS:
                        reason = "error"
                        break
                    stop.wait(RETRY_PAUSE_SECONDS)
                    index += 1
                    continue
                failures = 0
                self._finish_part(session, part, staged, stop)
                index += 1
                if stop.is_set() and part.state != "discarded":
                    reason = "user"
                    break
        finally:
            with self.lock:
                if reason == "error":
                    session.state = "failed"
                elif reason == "user":
                    session.state = "completed"
                else:
                    session.state = "completed"
                session.stop_reason = reason
                if self.by_camera.get(session.camera_id) == session.session_id:
                    del self.by_camera[session.camera_id]
                self._save()

    def _staged_path(self, session: Session, part: Part) -> Path:
        folder = self.root / ".staging" / "_capture"
        folder.mkdir(parents=True, exist_ok=True)
        return folder / f"{session.session_id}-{part.index:04d}.mp4"

    def _record(self, source: str, staged: Path, part: Part, stop: threading.Event) -> str:
        """Record one part from the restream. Returns 'complete', 'stopped' or 'failed'."""
        seconds = max(0.1, (part.end - part.start).total_seconds())
        command = self.command_for(source, staged, seconds)
        try:
            process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                       stderr=subprocess.PIPE)
        except OSError:
            return "failed"
        due = part.start + timedelta(seconds=seconds)
        interrupted = False
        while process.poll() is None:
            if stop.is_set() and not interrupted:
                process.send_signal(signal.SIGINT)   # finishes the file: the trailer is written
                interrupted = True
                grace_end = time.monotonic() + STOP_GRACE_SECONDS
            if interrupted and time.monotonic() > grace_end:
                process.kill()
                break
            if not interrupted and self.clock() > due + timedelta(seconds=30):
                process.kill()
                break
            time.sleep(0.2)
        process.wait()
        if stop.is_set():
            part.end = min(part.end, self.clock())
        if process.returncode not in (0, None) and not interrupted:
            return "failed"
        if not staged.exists() or staged.stat().st_size == 0:
            return "failed"
        return "stopped" if interrupted else "complete"

    def _restream_command(self, source: str, staged: Path, seconds: float) -> list[str]:
        return [self.ffmpeg, "-nostdin", "-v", "error", "-rtsp_transport", "tcp",
                "-timeout", str(RTSP_TIMEOUT_US), "-i", source,
                "-map", "0:v:0", "-map", "0:a:0?", "-c:v", "copy", "-c:a", "aac", "-b:a", AUDIO_BITRATE,
                "-t", f"{seconds:.3f}", "-movflags", SEGMENT_MOVFLAGS, "-f", "mp4", str(staged)]

    def _finish_part(self, session: Session, part: Part, staged: Path, stop: threading.Event) -> None:
        length = (part.end - part.start).total_seconds()
        if length < TAIL_MIN_SECONDS:
            part.state = "discarded"
            staged.unlink(missing_ok=True)
            with self.lock:
                self._save()
            return
        try:
            sidecar = publish.publish_segment(
                root=self.root, staged=staged, camera_id=session.camera_id, instance_id=self.instance_id,
                node_id=self.node_id, start_utc=part.start, end_utc=part.end, profile="main",
                kind="clip", clip_id=part.clip_id, producer_id=session.session_id, max_window_skew_s=5.0,
                extra={"category": CATEGORY,
                       "capture": {"session_id": session.session_id, "part_index": part.index,
                                   "requested_profile": session.requested_profile, "fallback_reason": None}})
        except media.MediaError:
            part.state = "interrupted"
            with self.lock:
                self._save()
            return
        part.state, part.sha256 = "published", sidecar["sha256"]
        if self.on_publish is not None:
            self.on_publish(sidecar)
        with self.lock:
            session.actual_profile = session.actual_profile or "main"
            self._save()


# -- routes -----------------------------------------------------------------------------------------

def _manager(request: Request) -> CaptureManager:
    if request.peer is None or request.peer.role != "hub":
        raise ApiError(403, "forbidden", "only the hub may use manual capture")
    context: NodeContext = request.context
    manager = getattr(context.service, "capture", None)
    if manager is None:
        raise ApiError(503, "capture_source_unavailable", "manual capture is not running on this node")
    return manager


def _start_body(body: object) -> tuple[str, datetime, int, str]:
    if not isinstance(body, dict):
        raise ApiError(400, "invalid_body", "the body must be a JSON object")
    unknown = set(body) - {"request_id", "deadline", "part_seconds", "requested_profile"}
    if unknown:
        raise ApiError(400, "unknown_field", f"unknown fields: {', '.join(sorted(unknown))}")
    request_id = body.get("request_id")
    if not isinstance(request_id, str) or not UUID.match(request_id):
        raise ApiError(400, "invalid_field", "request_id must be a UUID")
    try:
        deadline = parse_utc(body.get("deadline", ""))
    except (TypeError, ValueError):
        raise ApiError(400, "invalid_field", "deadline must be a UTC timestamp with a zone") from None
    part_seconds = body.get("part_seconds")
    low, high = PART_SECONDS_BOUNDS
    if isinstance(part_seconds, bool) or not isinstance(part_seconds, int) or not low <= part_seconds <= high:
        raise ApiError(400, "invalid_field", f"part_seconds must be an integer from {low} to {high}")
    profile = body.get("requested_profile", "main")
    if profile not in PROFILES:
        raise ApiError(400, "invalid_field", "requested_profile must be main")
    return request_id, deadline, part_seconds, profile


def _error(exc: CaptureError) -> ApiError:
    return ApiError(exc.status, exc.code, exc.message, {"Retry-After": "5"} if exc.status == 503 else None)


def post_capture(request: Request) -> Response:
    manager = _manager(request)
    camera = camera_of(request.context, request.params["camera"])
    request_id, deadline, part_seconds, profile = _start_body(request.json())
    try:
        session, created = manager.start(camera.id, request_id, deadline, part_seconds, profile)
    except CaptureError as exc:
        raise _error(exc) from None
    return Response(201 if created else 200, session.view())


def get_capture(request: Request) -> Response:
    manager = _manager(request)
    camera = camera_of(request.context, request.params["camera"])
    session = manager.status(camera.id)
    if session is None:
        raise ApiError(404, "capture_not_active", "no capture session is active for this camera")
    return Response(200, session.view())


def delete_capture(request: Request) -> Response:
    manager = _manager(request)
    camera = camera_of(request.context, request.params["camera"])
    try:
        session = manager.stop(camera.id)
    except CaptureError as exc:
        raise _error(exc) from None
    return Response(200, session.view())


CATEGORIES = ("motion", "object", "manual", "segment")
PROFILE_NAMES = {"primary": "main", "secondary": "sub", "main": "main", "sub": "sub"}


def _clip_item(sidecar: dict) -> dict:
    capture = sidecar.get("capture")
    return {
        "clip_id": sidecar["clip_id"], "camera_id": sidecar["camera_id"],
        "category": sidecar.get("category"), "start": sidecar["start_utc"], "end": sidecar["end_utc"],
        "state": "published",
        "requested_profile": capture["requested_profile"] if capture else PROFILE_NAMES.get(
            sidecar["source"]["profile"], "main"),
        "actual_profile": PROFILE_NAMES.get(sidecar["source"]["profile"], "main"),
        "fallback_reason": capture["fallback_reason"] if capture else None,
        "sha256": sidecar["sha256"],
        "capture_session_id": capture["session_id"] if capture else None,
        "part_index": capture["part_index"] if capture else None,
    }


def get_clips(request: Request) -> Response:
    if request.peer is None or request.peer.role != "hub":
        raise ApiError(403, "forbidden", "only the hub may list clips")
    context: NodeContext = request.context
    camera = camera_of(context, request.query.get("camera"))
    category = request.query.get("category")
    if category is not None and category not in CATEGORIES:
        raise ApiError(400, "invalid_field", "category must be motion, object, manual or segment")
    try:
        start = parse_utc(request.query["from"]) if "from" in request.query else None
        end = parse_utc(request.query["to"]) if "to" in request.query else None
    except ValueError:
        raise ApiError(400, "invalid_field", "from and to must be UTC timestamps with a zone") from None
    if start is not None and end is not None and end <= start:
        raise ApiError(400, "invalid_window", "to must be after from")
    try:
        limit = int(request.query.get("limit", "100"))
    except ValueError:
        limit = 0
    if not 1 <= limit <= 500:
        raise ApiError(400, "invalid_field", "limit must be from 1 to 500")
    after = None
    if request.query.get("cursor"):
        parts = request.query["cursor"].split("|")
        if len(parts) != 2 or not UUID.match(parts[1]):
            raise ApiError(400, "invalid_cursor", "the cursor is not one this listing returned")
        after = (parts[0], parts[1])
    service = context.service
    start_text, end_text = (format_utc(start) if start else None), (format_utc(end) if end else None)
    # The category lives in the sidecar, not the index, and an unreadable sidecar is skipped, so
    # one index batch can hold fewer listable clips than the page needs. Read batches until the
    # page is full and one more listable clip shows that a next page exists, or the index ends.
    items: list[dict] = []
    last_listed: tuple[str, str] | None = None
    more = False
    scan_after = after
    while not more:
        rows = service.index.clips_window(camera.id, start_text, end_text, scan_after, limit)
        for segment_id, relative, row_start, _end in rows:
            scan_after = (row_start, segment_id)
            sidecar_path = (service.root / relative).with_suffix(".json")
            try:
                sidecar = json.loads(sidecar_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue   # an index row without a readable sidecar is not listed
            if category is not None and sidecar.get("category") != category:
                continue
            if len(items) == limit:
                more = True
                break
            items.append(_clip_item(sidecar))
            last_listed = (row_start, segment_id)
        if len(rows) < limit:
            break
    next_cursor = f"{last_listed[0]}|{last_listed[1]}" if more and last_listed else None
    return Response(200, {"clips": items, "next_cursor": next_cursor})


def register_capture_routes(router: Router) -> None:
    # Both roles reach the handlers so that the wrong one gets 403, not the router's 401.
    # The start route takes a small JSON body (request_id, deadline, part_seconds); without
    # max_body the server refuses any body with "this route takes no body".
    router.add("POST", "/v1/capture/{camera}", post_capture, roles=("hub", "vision"),
               max_body=CAPTURE_START_BODY_BYTES)
    router.add("GET", "/v1/capture/{camera}", get_capture, roles=("hub", "vision"))
    router.add("DELETE", "/v1/capture/{camera}", delete_capture, roles=("hub", "vision"))
    router.add("GET", "/v1/clips", get_clips, roles=("hub", "vision"))
