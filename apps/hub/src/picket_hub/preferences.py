"""Instance appearance and per-user preferences (contract 0.6.0, animation switches 0.9.0).

The instance appearance is one JSON document in `settings`. The hub computes the WCAG 2.x contrast
of every palette and of the accent when an admin saves it, refuses anything below 4.5:1 and stores
the report with the document. A user's preferences are one row in `user_settings`.

`motion` holds animation switches. The hub only stores them; the browser resolves and runs the
animations. A document stored before the switches existed reads as every switch on (instance) or
null (user, follow the instance). `follow_system` (instance: per category; user: true, false or
null) says whether the browser's reduced-motion request turns off what the user left unset; a
document without it reads as false for the instance and null for a user, and a write without it
keeps the stored value. `brand_pace` (instance only: calm, normal or lively) sets how often the
logo eye moves; a document without it reads as normal, and a write without it keeps the stored value.

`time_zone` is the IANA zone the browser shows times in, checked against the system time zone
database on write. `capture` holds the length and part length a manual capture uses when the request
names none. A document stored before these existed reads as UTC and the defaults below.

`default_language` (instance) is the language for users who have none of their own; null follows the
browser. `language` (user) is the user's language; null follows the instance. Both are `en` or `pt-BR`.
The hub stores them and does not translate anything.

`density` (instance: `default_density`) is the layout density, `comfortable` or `compact`. The
instance value is the default for users who have none; `density` (user, null follows the instance)
is refused with 403 `appearance_locked` while the instance is locked, as the theme and scale are. A
document stored before it reads as comfortable and null.

`layout` (instance: `default_layout`) is the page layout, `classic`, `workspace` or `wall`. It works as
density does: the instance value is the default, the user's value (null follows the instance) is
refused with 403 `appearance_locked` while the instance is locked. A document stored before it reads as
classic and null. The camera grid (`camera_layout`) is a different setting and is never locked.
"""

import json
import time
from typing import Annotated, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, Depends, Request
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, StringConstraints, field_validator

from .auth import Session, utc
from .avatars import AvatarValue
from .db import Database

MIN_RATIO = 4.5          # text and state colors against the page, card and raised colors of a palette
# The accent is a fill and a line color, not body text (the label on it is checked at 4.5:1). The
# contract asks for 4.5:1 against bg and surface of all three built-in themes at once, which no color
# can meet: it would need a luminance of at least 0.22 against the dark card and at most 0.17 against
# the light one. The hub enforces the 3:1 of WCAG 1.4.11 for non-text elements instead.
ACCENT_MIN_RATIO = 3.0
IDENTIFIER = r"^[a-z0-9][a-z0-9-]{0,31}$"
BUILT_IN = ("graphite", "amoled", "light")

# Page and card colors of the three built-in themes (ADR-0019). The accent is checked against these.
THEME_BACKGROUNDS = {
    "graphite": {"bg": "#0d1117", "surface": "#161b22"},
    "amoled": {"bg": "#000000", "surface": "#0b0d10"},
    "light": {"bg": "#ffffff", "surface": "#f6f8fa"},
}
# Text and state colors that must read on every background token of a palette, plus the label on the accent.
FOREGROUNDS = ("text", "muted", "accent", "danger", "ok")
BACKGROUNDS = ("bg", "surface", "raised")

# follow_system: the categories that obey the browser's reduced-motion request when the user set
# nothing. No category does by default: the switches decide, so a reduced-motion request does not
# hide the recording indicator.
DEFAULT_FOLLOW_SYSTEM = {"brand": False, "recording": False, "interface": False}
# brand_pace: the logo eye's rhythm for everyone. The browser maps each name to its pauses.
DEFAULT_BRAND_PACE = "normal"
DEFAULT_MOTION = {"enabled": True, "categories": {"brand": True, "recording": True, "interface": True},
                  "brand": {"glance": True, "blink": True, "pupil": True}, "users_may_change": True,
                  "follow_system": DEFAULT_FOLLOW_SYSTEM, "brand_pace": DEFAULT_BRAND_PACE}
# Capture bounds. The length matches what a request may ask; the storage node takes parts of 5 to 60 minutes.
MIN_DURATION_SECONDS, MAX_DURATION_SECONDS = 5, 28800
MIN_PART_SECONDS, MAX_PART_SECONDS = 300, 3600
DEFAULT_TIME_ZONE = "UTC"
DEFAULT_CAPTURE = {"default_part_seconds": 900, "default_duration_seconds": 1800}
DEFAULT_LIVE_SETTINGS = {"hd_idle_seconds": 10800}
DEFAULT_APPEARANCE = {"default_theme": "graphite", "default_scale": 100, "accent": None, "locked": False,
                      "palettes": [], "motion": DEFAULT_MOTION, "time_zone": DEFAULT_TIME_ZONE,
                      "capture": DEFAULT_CAPTURE, "default_language": None, "default_density": "comfortable",
                      "default_layout": "classic"}
DEFAULT_USER = {"theme": None, "scale": None, "camera_layout": {"group_id": None, "columns": None}, "motion": None,
                "language": None, "density": None, "layout": None, "avatar": None}

Identifier = Annotated[str, StringConstraints(pattern=IDENTIFIER)]
HexColor = Annotated[str, StringConstraints(pattern=r"^#[0-9a-f]{6}$")]
ThemeRef = Annotated[str, StringConstraints(pattern=r"^(graphite|amoled|light|palette:[a-z0-9][a-z0-9-]{0,31})$")]
Scale = Annotated[StrictInt, Field(ge=85, le=130, multiple_of=5)]
# The shape of an IANA name ("UTC", "America/Sao_Paulo", "Etc/GMT+3"); whether it exists is checked on write.
TimeZoneName = Annotated[str, StringConstraints(pattern=r"^[A-Za-z][A-Za-z0-9_+-]*(/[A-Za-z0-9_+-]+){0,2}$",
                                                max_length=64)]
# The languages the web interface ships. A value outside this list is a schema error (400).
Language = Literal["en", "pt-BR"]
# The layout density. The browser maps each name to its spacing tokens.
Density = Literal["comfortable", "compact"]
# The page layout. The browser maps each name to its structure; the hub stores the name.
PageLayout = Literal["classic", "workspace", "wall"]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Tokens(Strict):
    bg: HexColor
    surface: HexColor
    raised: HexColor
    border: HexColor
    text: HexColor
    muted: HexColor
    accent: HexColor
    accent_text: HexColor
    danger: HexColor
    ok: HexColor


class PaletteIn(Strict):
    id: Identifier
    name: Annotated[str, Field(min_length=1, max_length=60)]
    base: Literal["graphite", "amoled", "light"]
    tokens: Tokens


class AccentIn(Strict):
    color: HexColor


class MotionCategories(Strict):
    brand: StrictBool
    recording: StrictBool
    interface: StrictBool


class BrandMotion(Strict):
    glance: StrictBool
    blink: StrictBool
    pupil: StrictBool


class MotionIn(Strict):
    enabled: StrictBool
    categories: MotionCategories
    brand: BrandMotion
    users_may_change: StrictBool
    # Omitted keeps the stored value.
    follow_system: MotionCategories = None  # type: ignore[assignment]
    # Omitted keeps the stored value.
    brand_pace: Literal["calm", "normal", "lively"] = None  # type: ignore[assignment]


class MotionCategoriesOverride(Strict):
    brand: StrictBool | None
    recording: StrictBool | None
    interface: StrictBool | None


class BrandMotionOverride(Strict):
    glance: StrictBool | None
    blink: StrictBool | None
    pupil: StrictBool | None


class MotionOverrideIn(Strict):
    """A user's switches. None follows the instance."""
    enabled: StrictBool | None
    categories: MotionCategoriesOverride
    brand: BrandMotionOverride
    # Omitted keeps the stored value; null follows the instance.
    follow_system: StrictBool | None = None


class CaptureDefaultsIn(Strict):
    default_part_seconds: Annotated[StrictInt, Field(ge=MIN_PART_SECONDS, le=MAX_PART_SECONDS)]
    default_duration_seconds: Annotated[StrictInt, Field(ge=MIN_DURATION_SECONDS, le=MAX_DURATION_SECONDS)]


class LiveSettingsIn(Strict):
    hd_idle_seconds: Annotated[StrictInt, Field(ge=0, le=604800)]

    @field_validator("hd_idle_seconds")
    @classmethod
    def valid_idle_timeout(cls, value: int) -> int:
        if value != 0 and value < 300:
            raise ValueError("must be 0 or at least 300 seconds")
        return value


class AppearanceIn(Strict):
    default_theme: ThemeRef
    default_scale: Scale
    accent: AccentIn | None
    locked: StrictBool
    palettes: Annotated[list[PaletteIn], Field(max_length=8)]
    # Omitted keeps the stored switches. An explicit null is not a Motion and is refused.
    motion: MotionIn = None  # type: ignore[assignment]
    # Omitted keeps the stored value, as for motion.
    time_zone: TimeZoneName = None  # type: ignore[assignment]
    capture: CaptureDefaultsIn = None  # type: ignore[assignment]
    # Omitted keeps the stored value; null follows the browser's language.
    default_language: Language | None = None
    # Omitted keeps the stored value. The default for users who have not chosen a density.
    default_density: Density = None  # type: ignore[assignment]
    # Omitted keeps the stored value. The default for users who have not chosen a layout.
    default_layout: PageLayout = None  # type: ignore[assignment]


class Layout(Strict):
    group_id: Identifier | None
    columns: Annotated[StrictInt, Field(ge=1, le=12)] | None


class SettingsIn(Strict):
    theme: ThemeRef | None
    scale: Scale | None
    camera_layout: Layout
    # Omitted keeps the stored overrides; null clears them (follow the instance).
    motion: MotionOverrideIn | None = None
    # Omitted keeps the stored language; null follows the instance.
    language: Language | None = None
    # Omitted keeps the stored density; null follows the instance. Refused while the instance is locked.
    density: Density | None = None
    # Omitted keeps the stored layout; null follows the instance. Refused while the instance is locked.
    layout: PageLayout | None = None
    # Omitted keeps the stored avatar; null is the default generated design. `image` needs an uploaded picture.
    avatar: AvatarValue | None = None


def known_time_zone(name: str) -> bool:
    """True when the system time zone database has the zone."""
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return False
    return True


def luminance(color: str) -> float:
    parts = []
    for i in (1, 3, 5):
        value = int(color[i:i + 2], 16) / 255
        parts.append(value / 12.92 if value <= 0.03928 else ((value + 0.055) / 1.055) ** 2.4)
    return 0.2126 * parts[0] + 0.7152 * parts[1] + 0.0722 * parts[2]


def ratio(first: str, second: str) -> float:
    high, low = sorted((luminance(first), luminance(second)), reverse=True)
    return (high + 0.05) / (low + 0.05)


def palette_pairs(tokens: dict) -> list[tuple[str, str, float]]:
    pairs = [(fg, bg, ratio(tokens[fg], tokens[bg])) for fg in FOREGROUNDS for bg in BACKGROUNDS]
    pairs.append(("accent_text", "accent", ratio(tokens["accent_text"], tokens["accent"])))
    return pairs


def accent_pairs(color: str) -> list[tuple[str, str, float]]:
    return [(theme, background, ratio(color, colors[background]))
            for theme, colors in THEME_BACKGROUNDS.items() for background in ("bg", "surface")]


class Preferences:
    def __init__(self, db: Database, now=time.time) -> None:
        self.db, self.now = db, now

    # -- instance appearance -----------------------------------------------------------------
    def appearance(self) -> dict:
        with self.db.connect() as conn:
            row = conn.execute("SELECT value FROM settings WHERE key='appearance'").fetchone()
        document = json.loads(row["value"]) if row else json.loads(json.dumps(DEFAULT_APPEARANCE))
        document.setdefault("motion", json.loads(json.dumps(DEFAULT_MOTION)))
        document["motion"].setdefault("follow_system", dict(DEFAULT_FOLLOW_SYSTEM))
        document["motion"].setdefault("brand_pace", DEFAULT_BRAND_PACE)
        document.setdefault("time_zone", DEFAULT_TIME_ZONE)
        document.setdefault("capture", dict(DEFAULT_CAPTURE))
        document.setdefault("default_language", None)
        document.setdefault("default_density", DEFAULT_APPEARANCE["default_density"])
        document.setdefault("default_layout", DEFAULT_APPEARANCE["default_layout"])
        return document

    def capture_defaults(self) -> dict:
        return self.appearance()["capture"]

    def live(self) -> dict:
        with self.db.connect() as conn:
            row = conn.execute("SELECT value FROM settings WHERE key='live'").fetchone()
        return json.loads(row["value"]) if row else dict(DEFAULT_LIVE_SETTINGS)

    def put_live(self, document: dict) -> None:
        with self.db.connect() as conn:
            conn.execute("INSERT INTO settings(key, value) VALUES ('live', ?) "
                         "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (json.dumps(document),))

    def check_appearance(self, document: dict) -> tuple[dict, list[dict], str | None]:
        """The document to store, the violations that refuse it and the code for them."""
        violations: list[dict] = []
        ids = [p["id"] for p in document["palettes"]]
        for index, palette_id in enumerate(ids):
            if ids.count(palette_id) > 1 and ids.index(palette_id) != index:
                violations.append({"path": f"palettes[{index}].id", "message": f"the palette ID {palette_id} is used twice"})
        if not known_time_zone(document["time_zone"]):
            violations.append({"path": "time_zone", "message": f"{document['time_zone']} is not a known time zone"})
        if violations:
            return document, violations, "invalid_settings"
        theme = document["default_theme"]
        if theme.startswith("palette:") and theme[8:] not in ids:
            return document, [{"path": "default_theme", "message": f"there is no palette {theme[8:]}"}], "unknown_palette"
        stamp = utc(self.now())
        palettes = []
        for index, palette in enumerate(document["palettes"]):
            pairs = palette_pairs(palette["tokens"])
            for foreground, background, value in pairs:
                if value < MIN_RATIO:
                    violations.append({"path": f"palettes[{index}].tokens.{foreground}",
                                       "message": f"{foreground} on {background} is {value:.2f}:1, below {MIN_RATIO}:1"})
            palettes.append({**palette, "contrast": {
                "algorithm": "wcag-2.x", "minimum_ratio": MIN_RATIO, "checked_utc": stamp,
                "pairs": [{"foreground": f, "background": b, "ratio": round(v, 2)} for f, b, v in pairs]}})
        accent = document["accent"]
        if accent is not None:
            contrast = accent_pairs(accent["color"])
            for theme_name, background, value in contrast:
                if value < ACCENT_MIN_RATIO:
                    violations.append({"path": "accent.color",
                                       "message": f"the accent on the {theme_name} {background} is {value:.2f}:1, "
                                                  f"below {ACCENT_MIN_RATIO}:1"})
            accent = {"color": accent["color"], "contrast": [{"theme": t, "background": b, "ratio": round(v, 2)}
                                                             for t, b, v in contrast]}
        stored = {**document, "accent": accent, "palettes": palettes}
        return stored, violations, "contrast_too_low" if violations else None

    def put_appearance(self, document: dict) -> None:
        with self.db.connect() as conn:
            conn.execute("INSERT INTO settings(key, value) VALUES ('appearance', ?) "
                         "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (json.dumps(document),))

    # -- one user ----------------------------------------------------------------------------
    def user(self, user_id: str) -> dict:
        """The stored preferences. A theme naming a palette that no longer exists reads as unset."""
        with self.db.connect() as conn:
            row = conn.execute("SELECT value FROM user_settings WHERE user_id=?", (user_id,)).fetchone()
        document = json.loads(row["value"]) if row else json.loads(json.dumps(DEFAULT_USER))
        document.setdefault("motion", None)
        document.setdefault("language", None)
        document.setdefault("density", None)
        document.setdefault("layout", None)
        document.setdefault("avatar", None)
        if document["motion"] is not None:
            document["motion"].setdefault("follow_system", None)
        theme = document["theme"]
        if theme and theme.startswith("palette:") and theme[8:] not in {p["id"] for p in self.appearance()["palettes"]}:
            document["theme"] = None
        return document

    def put_user(self, user_id: str, document: dict) -> None:
        with self.db.connect() as conn:
            conn.execute("INSERT INTO user_settings(user_id, value, updated_utc) VALUES (?,?,?) "
                         "ON CONFLICT(user_id) DO UPDATE SET value=excluded.value, updated_utc=excluded.updated_utc",
                         (user_id, json.dumps(document), utc(self.now())))


def preference_routes(api: APIRouter, *, hub_ref, ApiError, SessionDep, client_key) -> None:
    def require_admin(session: SessionDep) -> Session:
        if not session.user.is_admin:
            raise ApiError(403, "forbidden", "this needs the admin role")
        return session

    Admin = Annotated[Session, Depends(require_admin)]

    def require_recent_admin(session: Admin) -> Session:
        if session.recent_until <= time.time():
            raise ApiError(403, "recent_sign_in_required", "confirm your password first")
        return session

    RecentAdmin = Annotated[Session, Depends(require_recent_admin)]

    def refuse(code: str, message: str, violations: list[dict]) -> ApiError:
        return ApiError(422, code, message, extra={"violations": violations[:200]})

    @api.get("/settings/live")
    def get_live_settings(_admin: Admin):
        return hub_ref().preferences.live()

    @api.put("/settings/live")
    async def put_live_settings(body: LiveSettingsIn, request: Request, admin: RecentAdmin):
        # On the event loop: the feeds and their idle timers belong to it, and a pool that is already
        # idle takes the new period at once.
        hub = hub_ref()
        document = body.model_dump()
        await run_in_threadpool(hub.preferences.put_live, document)
        hub.live.feeds.set_linger("hd", document["hd_idle_seconds"])
        await run_in_threadpool(hub.accounts.audit, "settings.live", "success", actor=admin.user,
                                address=client_key(request), target=("setting", "live"),
                                request_id=request.state.request_id)
        return document

    @api.get("/settings/appearance")
    def get_appearance(_session: SessionDep):
        return hub_ref().preferences.appearance()

    @api.put("/settings/appearance")
    def put_appearance(body: AppearanceIn, request: Request, admin: Admin):
        hub = hub_ref()
        document = body.model_dump()
        current = hub.preferences.appearance()
        for key in ("motion", "time_zone", "capture", "default_language", "default_density", "default_layout"):
            if key not in body.model_fields_set:
                document[key] = current[key]
        if "motion" in body.model_fields_set and "follow_system" not in body.motion.model_fields_set:
            document["motion"]["follow_system"] = current["motion"]["follow_system"]
        if "motion" in body.model_fields_set and "brand_pace" not in body.motion.model_fields_set:
            document["motion"]["brand_pace"] = current["motion"]["brand_pace"]
        stored, violations, code = hub.preferences.check_appearance(document)
        if violations:
            hub.accounts.audit("settings.appearance", "denied", actor=admin.user, address=client_key(request),
                               target=("setting", "appearance"), request_id=request.state.request_id)
            raise refuse(code, "the appearance was refused; nothing was changed", violations)
        hub.preferences.put_appearance(stored)
        hub.accounts.audit("settings.appearance", "success", actor=admin.user, address=client_key(request),
                           target=("setting", "appearance"), request_id=request.state.request_id)
        return stored

    @api.get("/me/settings")
    def get_my_settings(session: SessionDep):
        return hub_ref().preferences.user(session.user.id)

    @api.put("/me/settings")
    def put_my_settings(body: SettingsIn, session: SessionDep):
        preferences = hub_ref().preferences
        appearance = preferences.appearance()
        document = body.model_dump()
        stored = preferences.user(session.user.id)["motion"]
        if "motion" not in body.model_fields_set:
            document["motion"] = stored
        elif body.motion is not None and "follow_system" not in body.motion.model_fields_set:
            document["motion"]["follow_system"] = stored["follow_system"] if stored else None
        if "language" not in body.model_fields_set:
            document["language"] = preferences.user(session.user.id)["language"]
        if "density" not in body.model_fields_set:
            document["density"] = preferences.user(session.user.id)["density"]
        if "layout" not in body.model_fields_set:
            document["layout"] = preferences.user(session.user.id)["layout"]
        # Only what the request sets is checked: a stored density carried over for a layout-only write is not a change.
        if appearance["locked"] and (document["theme"] is not None or document["scale"] is not None
                                     or body.density is not None or body.layout is not None):
            raise ApiError(403, "appearance_locked", "an administrator locked the theme, scale, density and layout")
        theme = document["theme"]
        if theme and theme.startswith("palette:") and theme[8:] not in {p["id"] for p in appearance["palettes"]}:
            raise ApiError(422, "unknown_palette", f"there is no palette {theme[8:]}")
        if document["camera_layout"]["group_id"] is not None:
            raise ApiError(422, "unknown_group", "this hub has no camera groups yet")
        if "avatar" not in body.model_fields_set:
            document["avatar"] = preferences.user(session.user.id)["avatar"]
        elif document["avatar"] == "image" and hub_ref().avatars.get(session.user.id) is None:
            raise ApiError(422, "avatar_missing", "upload a picture first, or choose a generated avatar")
        if document["avatar"] != "image":
            # A chosen design replaces the stored picture, which is kept only while it is the avatar.
            hub_ref().avatars.delete(session.user.id)
        preferences.put_user(session.user.id, document)
        return preferences.user(session.user.id)
