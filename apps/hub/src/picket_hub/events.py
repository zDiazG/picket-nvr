"""Events a person marks on the footage, and who reviewed them.

A manual event is a row in the hub database: a time range on one camera with a label, a severity and
an optional description. The hub owns it, so it is created, listed and edited while the storage node
is down. Detector events are not read yet; until then every event has the source `manual`.

- Access. `view_archive` or `review` on the camera lists and reads its events. Creating, editing,
  deleting and reviewing need `review`. An event of a camera the caller cannot read is absent (404), never named.
- Reviewed is kept per user. The other fields belong to the event and are shared.
- `retain` is recorded and shown. It does not hold the footage yet.
- Footage is not looked up: `footage.state` is `unknown` and carries the range to open in the player.
"""

import re
import time
from collections.abc import Callable
from datetime import timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Query, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StringConstraints
from starlette.concurrency import run_in_threadpool

from .archive import iso_ms, parse_utc
from .auth import Session, User, utc
from .db import Database

UUID = r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"
LABEL = r"^[a-z][a-z0-9_ ]{0,39}$"
CURSOR = re.compile(r"^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z)_([0-9a-f-]{36})$")
MAX_EVENT_SPAN = timedelta(hours=24)
CLOCK_ALLOWANCE = timedelta(seconds=60)   # a browser clock slightly ahead of the hub
READ, REVIEW = ("view_archive", "review"), "review"

Uuid = Annotated[str, StringConstraints(pattern=UUID)]
Description = Annotated[str, StringConstraints(max_length=1000)]


class EventTaken(Exception):
    """The ID belongs to an event of another camera."""


def event_body(row) -> dict:
    return {"id": row["id"], "camera_id": row["camera_id"], "producer_node_id": None, "source": "manual",
            "severity": row["severity"], "label": row["label"], "sub_label": None, "attributes": [],
            "description": row["description"], "retain": bool(row["retain"]),
            "false_positive": None if row["false_positive"] is None else bool(row["false_positive"]),
            "zones": [], "start_utc": row["start_utc"], "end_utc": row["end_utc"], "revision": row["revision"],
            "state": "closed",
            "footage": {"state": "unknown", "from_utc": row["start_utc"], "to_utc": row["end_utc"]},
            "has_thumbnail": False, "reviewed": bool(row["reviewed"])}


class Events:
    SELECT = ("SELECT e.*, EXISTS(SELECT 1 FROM event_reviews r WHERE r.event_id = e.id AND r.user_id = ?) AS reviewed "
              "FROM events e WHERE ")

    def __init__(self, db: Database, now: Callable[[], float] = time.time) -> None:
        self.db, self.now = db, now

    def find(self, event_id: str, user: User):
        with self.db.connect() as db:
            return db.execute(self.SELECT + "e.id = ?", (user.id, event_id)).fetchone()

    def listing(self, user: User, cameras: list[str], *, before: tuple[str, str] | None, limit: int,
                start: str | None = None, end: str | None = None, severity: str | None = None,
                label: str | None = None, reviewed: bool | None = None, retained: bool | None = None):
        """One page, newest first, and the cursor of the next one."""
        if not cameras:
            return [], None
        query = f"{self.SELECT}e.camera_id IN ({','.join('?' * len(cameras))})"
        args: list = [user.id, *cameras]
        # An event is in the window when any part of it is.
        for clause, value in (("e.end_utc >= ?", start), ("e.start_utc < ?", end), ("e.severity = ?", severity),
                              ("e.label = ?", label), ("reviewed = ?", reviewed), ("e.retain = ?", retained)):
            if value is not None:
                query, args = f"{query} AND {clause}", [*args, value]
        if before is not None:
            query, args = f"{query} AND (e.start_utc, e.id) < (?, ?)", [*args, *before]
        with self.db.connect() as db:
            rows = db.execute(f"{query} ORDER BY e.start_utc DESC, e.id DESC LIMIT ?", (*args, limit + 1)).fetchall()
        page = rows[:limit]
        more = len(rows) > limit
        return page, f"{page[-1]['start_utc']}_{page[-1]['id']}" if more else None

    def create(self, event_id: str, user: User, camera_id: str, *, label: str, severity: str, start: str, end: str,
               description: str | None, retain: bool):
        """The event and whether this call made it. A repeated ID on the same camera changes nothing."""
        with self.db.connect() as db:
            known = db.execute("SELECT camera_id FROM events WHERE id = ?", (event_id,)).fetchone()
            if known is not None and known["camera_id"] != camera_id:
                raise EventTaken()
            if known is None:
                db.execute("INSERT INTO events(id, camera_id, severity, label, description, retain, start_utc, end_utc, "
                           "created_by, created_utc) VALUES (?,?,?,?,?,?,?,?,?,?)",
                           (event_id, camera_id, severity, label, description, retain, start, end, user.id,
                            utc(self.now())))
            return db.execute(self.SELECT + "e.id = ?", (user.id, event_id)).fetchone(), known is None

    def change(self, event_id: str, user: User, fields: dict):
        """The event after the change, or None when it is gone. `fields` holds only known columns."""
        sets = ", ".join(f"{name} = ?" for name in fields)
        with self.db.connect() as db:
            db.execute(f"UPDATE events SET {sets}, revision = revision + 1 WHERE id = ?", (*fields.values(), event_id))
            return db.execute(self.SELECT + "e.id = ?", (user.id, event_id)).fetchone()

    def delete(self, event_id: str) -> bool:
        with self.db.connect() as db:
            return db.execute("DELETE FROM events WHERE id = ?", (event_id,)).rowcount > 0

    def mark(self, event_ids: list[str], user: User, reviewed: bool, cameras: set[str]) -> tuple[list[str], list[str]]:
        """Mark the events on `cameras`. Returns the marked IDs and the others; marking twice is fine."""
        changed, skipped = [], []
        with self.db.connect() as db:
            for event_id in event_ids:
                row = db.execute("SELECT camera_id FROM events WHERE id = ?", (event_id,)).fetchone()
                if row is None or row["camera_id"] not in cameras:
                    skipped.append(event_id)
                    continue
                if reviewed:
                    db.execute("INSERT OR IGNORE INTO event_reviews(user_id, event_id, reviewed_utc) VALUES (?,?,?)",
                               (user.id, event_id, utc(self.now())))
                else:
                    db.execute("DELETE FROM event_reviews WHERE user_id = ? AND event_id = ?", (user.id, event_id))
                changed.append(event_id)
        return changed, skipped


class ManualEvent(BaseModel):
    model_config = ConfigDict(extra="forbid")
    event_id: Uuid
    label: Annotated[str, StringConstraints(pattern=LABEL)]
    severity: Literal["alert", "detection"]
    start_utc: str
    end_utc: str | None = None
    description: Description | None = None
    retain: StrictBool = False


class EventChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    description: Description | None = None
    retain: StrictBool = False            # null is refused; an omitted field is not in model_fields_set
    false_positive: StrictBool | None = None


class ReviewMark(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reviewed: StrictBool


class BulkReview(BaseModel):
    model_config = ConfigDict(extra="forbid")
    event_ids: Annotated[list[Uuid], Field(min_length=1, max_length=500)]
    reviewed: StrictBool


def event_routes(api: APIRouter, *, hub_ref, ApiError, SessionDep, client_key, timestamp) -> None:
    def hub():
        return hub_ref()

    def cameras_with(user: User, need: tuple[str, ...]) -> list[str]:
        return [c.id for c in hub().cameras() if set(need) & set(hub().accounts.actions_for(user, c.id))]

    def audit(request: Request, session: Session, action: str, event_id: str) -> None:
        hub().accounts.audit(action, "success", actor=session.user, address=client_key(request),
                             target=("event", event_id), request_id=request.state.request_id)

    def readable(event_id: str, session: Session, write: bool = False):
        """The row. 404 when the caller cannot read its camera, 403 when a write needs the review grant."""
        row = hub().events.find(event_id, session.user) if re.match(UUID, event_id) else None
        visible = row is not None and hub().camera(row["camera_id"]) is not None
        actions = hub().accounts.actions_for(session.user, row["camera_id"]) if visible else []
        if not set(READ) & set(actions):
            raise ApiError(404, "not_found", "no such event")
        if write and REVIEW not in actions:
            raise ApiError(403, "forbidden", "you do not hold the review grant on this camera")
        return row

    @api.get("/events")
    def list_events(session: SessionDep, camera_id: str | None = None,
                    severity: Literal["alert", "detection", "motion"] | None = None, label: str | None = None,
                    source: Literal["detector", "motion", "manual"] | None = None, reviewed: bool | None = None,
                    retained: bool | None = None, from_: Annotated[str | None, Query(alias="from")] = None,
                    to: str | None = None, cursor: Annotated[str | None, Query(max_length=512)] = None,
                    limit: Annotated[int, Query(ge=1, le=500)] = 100):
        before = None
        if cursor is not None:
            match = CURSOR.match(cursor)
            if match is None:
                raise ApiError(400, "invalid_cursor", "the cursor is not valid")
            before = (match[1], match[2])
        start = iso_ms(timestamp(from_, "from")) if from_ is not None else None
        end = iso_ms(timestamp(to, "to")) if to is not None else None
        cameras = cameras_with(session.user, READ)
        if camera_id is not None:
            cameras = [c for c in cameras if c == camera_id]
        if source not in (None, "manual"):
            cameras = []   # no such events exist yet
        rows, following = hub().events.listing(session.user, cameras, before=before, limit=limit, start=start, end=end,
                                               severity=severity, label=label, reviewed=reviewed, retained=retained)
        return {"events": [event_body(row) for row in rows], "next_cursor": following}

    @api.post("/events/review")
    def bulk_review(body: BulkReview, session: SessionDep):
        allowed = set(cameras_with(session.user, (REVIEW,)))
        changed, skipped = hub().events.mark(list(dict.fromkeys(body.event_ids)), session.user, body.reviewed, allowed)
        return {"changed": changed, "skipped": skipped}

    @api.get("/events/{event_id}")
    def get_event(event_id: str, session: SessionDep):
        return event_body(readable(event_id, session))

    @api.patch("/events/{event_id}")
    def patch_event(event_id: str, body: EventChange, request: Request, session: SessionDep):
        readable(event_id, session, write=True)
        fields = {name: getattr(body, name) for name in sorted(body.model_fields_set)}
        if not fields:
            raise ApiError(400, "invalid_request", "name at least one field to change")
        if "description" in fields:
            fields["description"] = (fields["description"] or "").strip() or None
        row = hub().events.change(event_id, session.user, fields)
        audit(request, session, "event.update", event_id)
        return event_body(row)

    @api.delete("/events/{event_id}", status_code=204)
    def delete_event(event_id: str, request: Request, session: SessionDep):
        readable(event_id, session, write=True)
        if hub().events.delete(event_id):
            audit(request, session, "event.delete", event_id)
        return Response(status_code=204)

    @api.put("/events/{event_id}/review")
    def put_review(event_id: str, body: ReviewMark, session: SessionDep):
        row = readable(event_id, session, write=True)
        hub().events.mark([event_id], session.user, body.reviewed, {row["camera_id"]})
        return event_body(hub().events.find(event_id, session.user))

    @api.post("/cameras/{camera_id}/events")
    async def create_event(camera_id: str, body: ManualEvent, request: Request, session: SessionDep):
        actions = await run_in_threadpool(hub().accounts.actions_for, session.user, camera_id)
        if await run_in_threadpool(hub().camera, camera_id) is None or not actions:
            raise ApiError(404, "not_found", "no such camera")
        if REVIEW not in actions:
            raise ApiError(403, "forbidden", "you do not hold the review grant on this camera")
        start = timestamp(body.start_utc, "start_utc")
        end = timestamp(body.end_utc, "end_utc") if body.end_utc is not None else start   # a single moment
        if end < start:
            raise ApiError(400, "invalid_window", "end_utc must not be before start_utc")
        if end - start > MAX_EVENT_SPAN:
            raise ApiError(400, "window_too_large", "an event covers at most 24 hours")
        if end > parse_utc(utc(hub().events.now())) + CLOCK_ALLOWANCE:
            raise ApiError(400, "invalid_window", "an event cannot be in the future")
        try:
            row, created = await run_in_threadpool(
                lambda: hub().events.create(body.event_id, session.user, camera_id, label=body.label,
                                            severity=body.severity, start=iso_ms(start), end=iso_ms(end),
                                            description=(body.description or "").strip() or None, retain=body.retain))
        except EventTaken:
            raise ApiError(409, "event_exists", "that event ID is in use") from None
        if created:
            await run_in_threadpool(audit, request, session, "event.create", body.event_id)
        return JSONResponse(event_body(row), status_code=201 if created else 200)
