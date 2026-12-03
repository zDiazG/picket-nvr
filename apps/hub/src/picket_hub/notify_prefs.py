"""A user's event notification settings (contract 0.9.0, `/me/notifications`).

One row per user in `user_notify`. The hub stores what the user wants to hear about; the browser
watches camera and node state and shows the notifications itself. Whether a browser shows them
at all is chosen on each device, because the permission belongs to the browser, so it is not
stored here.

A document stored before a category existed reads that category with its default, and a write
without `categories`, or without one of them, keeps the stored value. The ntfy channel is
stored but cannot be turned on while the hub has no ntfy server, and the delivery status of
every channel is empty because the hub delivers nothing yet.
"""

import json
import time
from typing import Annotated

from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StringConstraints

from .auth import utc
from .db import Database
from .preferences import IDENTIFIER, known_time_zone

DEFAULT_CATEGORIES = {"camera_offline": True, "recording_stopped": True, "capture_activity": False,
                      "node_health": True, "account_pending": True}
DEFAULT_QUIET_HOURS = {"enabled": False, "start": "22:00", "end": "07:00", "timezone": "UTC"}
DEFAULT_SETTINGS = {"ntfy": {"enabled": False, "thumbnails": False},
                    "browser": {"toast": True, "thumbnails": False},
                    "categories": DEFAULT_CATEGORIES, "camera_ids": [], "labels": [], "zones": [],
                    "quiet_hours": DEFAULT_QUIET_HOURS}
EMPTY_STATUS = {"last_delivery_utc": None, "last_failure_utc": None, "last_failure_code": None}

Identifier = Annotated[str, StringConstraints(pattern=IDENTIFIER)]
Label = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_ ]{0,39}$")]
ClockTime = Annotated[str, StringConstraints(pattern=r"^([01][0-9]|2[0-3]):[0-5][0-9]$")]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class NtfyIn(Strict):
    enabled: StrictBool
    thumbnails: StrictBool


class BrowserIn(Strict):
    toast: StrictBool
    thumbnails: StrictBool


class CategoriesIn(Strict):
    camera_offline: StrictBool | None = None
    recording_stopped: StrictBool | None = None
    capture_activity: StrictBool | None = None
    node_health: StrictBool | None = None
    account_pending: StrictBool | None = None


class QuietHoursIn(Strict):
    enabled: StrictBool
    start: ClockTime
    end: ClockTime
    timezone: Annotated[str, StringConstraints(max_length=64)]


class NotifySettingsIn(Strict):
    ntfy: NtfyIn
    browser: BrowserIn
    categories: CategoriesIn | None = None
    camera_ids: list[Identifier] = Field(max_length=200)
    labels: list[Label] = Field(max_length=64)
    zones: list[Identifier] = Field(max_length=64)
    quiet_hours: QuietHoursIn


def copy(value):
    return json.loads(json.dumps(value))


class NotifyPreferences:
    def __init__(self, db: Database, now=time.time) -> None:
        self.db, self.now = db, now

    def stored(self, user_id: str) -> dict:
        """The stored document with defaults for anything it lacks."""
        with self.db.connect() as conn:
            row = conn.execute("SELECT value FROM user_notify WHERE user_id=?", (user_id,)).fetchone()
        document = copy(DEFAULT_SETTINGS)
        if row:
            saved = json.loads(row["value"])
            for key, value in saved.items():
                if key == "categories":
                    document["categories"].update({k: v for k, v in value.items() if k in DEFAULT_CATEGORIES})
                elif key in document:
                    document[key] = value
        return document

    def read(self, user_id: str) -> dict:
        """The document as GET answers it, with the delivery status of each channel."""
        document = self.stored(user_id)
        document["ntfy"] = {**document["ntfy"], "server": None, "topic_set": False, "status": dict(EMPTY_STATUS)}
        document["browser"] = {**document["browser"], "status": dict(EMPTY_STATUS)}
        return document

    def write(self, user_id: str, document: dict) -> None:
        with self.db.connect() as conn:
            conn.execute("INSERT INTO user_notify(user_id, value, updated_utc) VALUES (?,?,?) "
                         "ON CONFLICT(user_id) DO UPDATE SET value=excluded.value, updated_utc=excluded.updated_utc",
                         (user_id, json.dumps(document), utc(self.now())))


def notify_routes(api: APIRouter, *, hub_ref, ApiError, SessionDep) -> None:
    @api.get("/me/notifications")
    def get_my_notifications(session: SessionDep):
        return hub_ref().notify.read(session.user.id)

    @api.put("/me/notifications")
    def put_my_notifications(body: NotifySettingsIn, session: SessionDep):
        hub = hub_ref()
        if body.ntfy.enabled:
            raise ApiError(422, "channel_unavailable", "this hub has no ntfy server")
        unknown = sorted({cid for cid in body.camera_ids if not hub.accounts.actions_for(session.user, cid)})
        if unknown:
            # A camera without a grant looks the same as one that does not exist.
            raise ApiError(422, "unknown_camera", "no such camera", extra={"camera_ids": unknown})
        if not known_time_zone(body.quiet_hours.timezone):
            raise ApiError(422, "invalid_settings", f"unknown time zone {body.quiet_hours.timezone}")
        stored = hub.notify.stored(session.user.id)
        document = body.model_dump(exclude={"categories"})
        categories = dict(stored["categories"])
        if body.categories is not None:
            categories.update({k: v for k, v in body.categories.model_dump().items() if v is not None})
        document["categories"] = categories
        hub.notify.write(session.user.id, document)
        return hub.notify.read(session.user.id)
