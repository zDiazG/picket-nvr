"""The hub ASGI application: `/api/v1` JSON API and the web build."""

import asyncio
import contextlib
import hmac
import ipaddress
import logging
import mimetypes
import os
import re
import secrets
import time
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import VERSION
from .archive import (Archive, Layout, MAX_PLAYLIST_SPAN, MediaFormatError, format_utc, hls_playlist, json_playlist,
                      parse_utc, video_fragments, video_init)
from .accounts_api import account_routes
from .access_journal import JournalError
from .auth import Accounts, Session, Throttle, utc
from .config import CameraConfig, Config
from .camera_admin import camera_routes
from .contract_routes import in_contract
from .node_errors import failure_parts
from .db import Database
from .live import STREAM_NAME, CodecUnsupported, LiveManager, LiveUnavailable, TooManySessions
from .nodes import NodeMonitor, camera_state, node_routes
from .identity_sync import configured as identity_sync_configured, run as run_identity_sync
from .avatars import Avatars, avatar_routes
from .notify_prefs import NotifyPreferences, notify_routes
from .preferences import Preferences, preference_routes
from .capture import capture_routes
from .events import Events, event_routes
from .exports import Exports, export_routes
from .ptz import PtzRouter, ptz_routes
from .storage_client import StorageClient, StorageStatus, StorageUnavailable

log = logging.getLogger("picket_hub")

SOURCE_URL = "https://github.com/zDiazG/picket-nvr"
API = "/api/v1"
TIMESTAMP = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,6})?Z$")
RANGE = re.compile(r"^bytes=[0-9]+-[0-9]*$")
UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
MAX_COVERAGE_SPAN = timedelta(days=31)
HEALTH_TTL = 5.0
MAX_BODY_BYTES = 256 * 1024   # every request body is small JSON; media only flows out

CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; style-src-attr 'unsafe-inline'; "
       "img-src 'self' data: blob:; media-src 'self' blob:; font-src 'self'; connect-src 'self'; "
       "worker-src 'self' blob:; manifest-src 'self'; base-uri 'none'; form-action 'self'; "
       "frame-ancestors 'none'; object-src 'none'")


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str, headers: dict | None = None,
                 extra: dict | None = None) -> None:
        super().__init__(code)
        self.status, self.code, self.message, self.headers = status, code, message, headers or {}
        self.extra = extra or {}   # more body fields, such as `violations` of a settings refusal


def error_response(request: Request, status: int, code: str, message: str, headers: dict | None = None,
                   extra: dict | None = None) -> JSONResponse:
    body = {"code": code, "message": message[:500], "request_id": getattr(request.state, "request_id", "-"),
            **(extra or {})}
    return JSONResponse(body, status_code=status, headers=headers)


class SignIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    user_name: Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9._-]{0,63}$")]
    password: Annotated[str, Field(min_length=1, max_length=256)]


class LiveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    session_id: Annotated[str, StringConstraints(pattern=UUID.pattern)]
    accept_video_codecs: Annotated[list[Annotated[str, StringConstraints(pattern=r"^[a-z0-9]{2,16}$")]],
                                   Field(min_length=1, max_length=8)]
    profile_preference: Literal["auto", "sd", "hd"] = "auto"


def timestamp(text: str | None, name: str) -> datetime:
    if text is None:
        raise ApiError(400, "missing_parameter", f"{name} is required")
    if not TIMESTAMP.match(text):
        raise ApiError(400, "invalid_timestamp", f"{name} must be a UTC time ending in Z")
    try:
        return parse_utc(text)
    except ValueError as exc:
        raise ApiError(400, "invalid_timestamp", f"{name} is not a valid time") from exc


def window(start_text: str | None, end_text: str | None, longest: timedelta) -> tuple[datetime, datetime]:
    start, end = timestamp(start_text, "from"), timestamp(end_text, "to")
    if end <= start:
        raise ApiError(400, "invalid_window", "to must be after from")
    if end - start > longest:
        raise ApiError(400, "window_too_large", f"the range is at most {int(longest.total_seconds() // 3600)} hours")
    return start, end


class Hub:
    """Everything the handlers share. Built once per application."""

    def __init__(self, config: Config) -> None:
        self.config = config
        # Password hashes, session state and live video live here: nothing for other local users.
        config.data_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        with contextlib.suppress(OSError):
            config.data_dir.chmod(0o700)
        self.db = Database(config.data_dir / "hub.sqlite3")
        self.accounts = Accounts(self.db, config.session)
        self.throttle = Throttle()   # per (user name, address), per address, and the signed-in password checks
        # Per user name from anywhere, against distributed guessing; applied only to addresses that
        # failed for that name (see sign_in).
        self.user_throttle = Throttle(limit=50, window=900)
        self.setup_throttle = Throttle(limit=5, window=900)
        self.signup_throttle = Throttle(limit=5, window=3600)
        self.setup_token_path = config.data_dir / "setup-token"
        self.storage = StorageClient(config.storage)
        self.vision = StorageClient(config.vision) if config.vision is not None else None
        self.archive = Archive(self.storage, config.archive.segment_seconds)
        self.preferences = Preferences(self.db)
        self.live = LiveManager(config.data_dir / "live", self.camera, self.storage, config.live)
        self.live.feeds.set_linger("hd", self.preferences.live()["hd_idle_seconds"])
        self.nodes = NodeMonitor(self.db, config, self.storage, self.vision)
        self.notify = NotifyPreferences(self.db)
        self.avatars = Avatars(self.db)
        self.ptz = PtzRouter(self.storage)
        self.exports = Exports(self.db, self.archive, self.storage, config.exports,
                               config.exports.directory or config.data_dir / "exports",
                               ffmpeg=config.live.ffmpeg, ffprobe=config.live.ffprobe)
        self.events = Events(self.db)
        self._health: tuple[float, dict | None] = (0.0, None)
        self._health_lock = asyncio.Lock()

    # -- cameras: the configuration plus those added through the API (camera_admin.py) ----------
    def _camera_rows(self) -> dict[str, dict]:
        with self.db.connect() as db:
            return {row["id"]: dict(row) for row in db.execute("SELECT * FROM cameras ORDER BY created_utc, id")}

    def cameras(self) -> list[CameraConfig]:
        """Configured cameras first, then API-added ones. A stored name overrides the configured one."""
        rows = self._camera_rows()
        out = [CameraConfig(c.id, rows[c.id]["name"], c.restream_url) if c.id in rows else c
               for c in self.config.cameras]
        known = {c.id for c in out}
        out += [CameraConfig(cid, row["name"], "") for cid, row in rows.items() if cid not in known]
        return out

    def camera(self, camera_id: str) -> CameraConfig | None:
        return next((c for c in self.cameras() if c.id == camera_id), None)

    def camera_row(self, camera_id: str) -> dict | None:
        return self._camera_rows().get(camera_id)

    def camera_group(self, camera_id: str) -> str | None:
        row = self.camera_row(camera_id)
        return row["group_id"] if row else None

    async def close(self) -> None:
        await self.exports.close()
        await self.nodes.close()
        await self.live.close()
        await self.storage.aclose()
        if self.vision is not None:
            await self.vision.aclose()

    async def storage_health(self) -> dict | None:
        """Storage /v1/health, cached briefly. None when the node cannot be reached."""
        async with self._health_lock:
            at, data = self._health
            if time.monotonic() - at < HEALTH_TTL:
                return data
            try:
                data = await self.storage.health()
            except (StorageUnavailable, StorageStatus):
                data = None
            self._health = (time.monotonic(), data)
            return data


def is_loopback(host: str) -> bool:
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def storage_error(exc: Exception) -> ApiError:
    if isinstance(exc, StorageStatus):
        if exc.status == 404:
            return ApiError(404, "not_found", "not found")
        if exc.status == 410:
            return ApiError(410, "gone", "the footage or cursor is no longer available")
        if exc.status == 416:
            return ApiError(416, "range_not_satisfiable", "the requested range lies outside the file")
        if exc.status in (400, 409) and exc.code:
            return ApiError(400 if exc.status == 400 else 409, exc.code if re.fullmatch(r"[a-z][a-z0-9_]*", exc.code)
                            else "bad_request", exc.message or "the storage node refused the request")
    return ApiError(*failure_parts(exc))


def prepare_setup_token(hub: "Hub") -> None:
    """While no user exists, keep a one-time setup token in a 0600 file and log its path, never its value."""
    path = hub.setup_token_path
    if hub.accounts.user_count() > 0:
        path.unlink(missing_ok=True)
        return
    if not path.is_file() or not path.read_text(encoding="utf-8").strip():
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(secrets.token_urlsafe(32) + "\n")
    path.chmod(0o600)
    log.warning("no user exists yet; the setup token for the first admin is in %s", path)


def create_app(config: Config) -> FastAPI:
    hub: Hub

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        nonlocal hub
        hub = Hub(config)
        _app.state.hub = hub
        prepare_setup_token(hub)
        await hub.live.start()
        for camera in hub.cameras():
            hub.live.feeds.keep(camera.id, "sd")   # the first viewer after a restart does not wait for a cold start
        hub.nodes.start()
        await hub.exports.start()
        identity_task = None
        if identity_sync_configured():
            identity_task = asyncio.create_task(run_identity_sync(hub), name="emergency-identity-sync")
        else:
            log.warning("emergency identity sync is disabled: systemd credential is not configured")
        try:
            yield
        finally:
            if identity_task is not None:
                identity_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await identity_task
            await hub.close()

    app = FastAPI(title="Picket hub", version=VERSION, docs_url=None, redoc_url=None, openapi_url=None,
                  lifespan=lifespan)

    # -- cross-cutting -----------------------------------------------------------------------
    def secure(request: Request, response):
        """The headers every response carries. Called from the middleware and from the handler of
        unhandled errors, which Starlette runs outside the middleware."""
        response.headers["X-Request-Id"] = getattr(request.state, "request_id", "-")
        response.headers.setdefault("Content-Security-Policy", CSP)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Cross-Origin-Opener-Policy"] = "same-origin"
        response.headers["Cross-Origin-Resource-Policy"] = "same-origin"
        response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
        if config.session.secure_cookie:
            response.headers["Strict-Transport-Security"] = "max-age=31536000"
        if request.url.path.startswith(API + "/"):
            response.headers.setdefault("Cache-Control", "no-store")
        return response

    @app.middleware("http")
    async def common(request: Request, call_next):
        request.state.request_id = uuid.uuid4().hex[:16]
        started = time.monotonic()
        length = request.headers.get("content-length")
        if length is not None and (not length.isdigit() or int(length) > MAX_BODY_BYTES):
            response = error_response(request, 413, "payload_too_large", "the request body is too large")
        elif length is None and "transfer-encoding" in request.headers:
            response = error_response(request, 411, "length_required", "send a Content-Length")
        else:
            response = await call_next(request)
        if response.status_code >= 500:
            # Unhandled exceptions are logged with a traceback by the handler above. This line covers
            # the 5xx answers returned on purpose (for example 503 when the journal cannot be written).
            # The path is shown escaped and cut short; the query string and bodies are never logged.
            log.warning("request answered status=%d method=%s path=%s duration_ms=%d request=%s",
                        response.status_code, request.method, repr(request.url.path[:200]),
                        round((time.monotonic() - started) * 1000),
                        getattr(request.state, "request_id", "-"))
        return secure(request, response)

    @app.exception_handler(ApiError)
    async def api_error(request: Request, exc: ApiError):
        return error_response(request, exc.status, exc.code, exc.message, exc.headers, exc.extra)

    @app.exception_handler(JournalError)
    async def journal_unavailable(request: Request, exc: JournalError):
        # Raised before the database change it describes is committed, so nothing was changed.
        return error_response(request, 503, "journal_unavailable",
                              "the access journal cannot be written; nothing was changed")

    @app.exception_handler(RequestValidationError)
    async def invalid(request: Request, exc: RequestValidationError):
        fields = sorted({".".join(str(p) for p in e["loc"][1:]) or str(e["loc"][0]) for e in exc.errors()})
        return error_response(request, 400, "invalid_request", "invalid request: " + ", ".join(fields)[:300])

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException):
        codes = {404: "not_found", 405: "method_not_allowed", 401: "unauthorized", 403: "forbidden"}
        return error_response(request, exc.status_code, codes.get(exc.status_code, "error"),
                              {404: "not found", 405: "method not allowed"}.get(exc.status_code, "request refused"),
                              dict(exc.headers or {}))

    @app.exception_handler(Exception)
    async def crashed(request: Request, exc: Exception):
        log.exception("unhandled error request=%s", getattr(request.state, "request_id", "-"))
        return secure(request, error_response(request, 500, "internal_error", "the hub failed to handle the request"))

    # -- auth helpers ------------------------------------------------------------------------
    def check_origin(request: Request) -> None:
        if request.headers.get("origin") not in config.allowed_origins:
            raise ApiError(403, "csrf_failed", "the Origin header is missing or not allowed")

    def client_key(request: Request) -> str:
        """The client address for throttles and the audit log. X-Forwarded-For counts when the
        configuration trusts it, or when the peer is loopback: only a proxy on this host connects
        from there, and without the header every client behind it would share one throttle."""
        peer = request.client.host if request.client else "unknown"
        if config.trust_forwarded_for or is_loopback(peer):
            forwarded = request.headers.get("x-forwarded-for", "").split(",")[-1].strip()
            if forwarded:
                return forwarded
        return peer

    def read_session(request: Request) -> Session | None:
        token = request.cookies.get(config.session.cookie_name)
        return hub.accounts.load_session(token) if token else None

    def require_any_session(request: Request) -> Session:
        """A session in any state, with the CSRF and Origin checks on writes."""
        session = read_session(request)
        if session is None:
            raise ApiError(401, "unauthorized", "sign in first")
        if request.method not in ("GET", "HEAD", "OPTIONS"):
            check_origin(request)
            sent = request.headers.get("x-csrf-token", "")
            if not hmac.compare_digest(sent.encode(), session.csrf_token.encode()):
                raise ApiError(403, "csrf_failed", "the X-CSRF-Token header is missing or wrong")
        return session

    def require_session(request: Request) -> Session:
        session = require_any_session(request)
        if session.user.must_change_password:
            raise ApiError(401, "password_change_required", "change the password first")
        return session

    SessionDep = Annotated[Session, Depends(require_session)]
    AnySessionDep = Annotated[Session, Depends(require_any_session)]

    def set_cookie(response: Response, token: str) -> None:
        response.set_cookie(config.session.cookie_name, token, max_age=config.session.absolute_seconds, path="/",
                            secure=config.session.secure_cookie, httponly=True, samesite="strict")

    def me_body(session: Session) -> dict:
        user = session.user
        return {"id": user.id, "user_name": user.user_name, "display_name": user.display_name,
                "roles": [user.role], "totp_enabled": False, "must_change_password": user.must_change_password,
                "session": hub.accounts.session_info(session)}

    def camera_access(action: str):
        """Dependency: the camera exists and the caller holds `action` on it, else 404."""
        def check(camera_id: str, session: SessionDep) -> Session:
            if hub.camera(camera_id) is None or action not in hub.accounts.actions_for(session.user, camera_id):
                raise ApiError(404, "not_found", "no such camera")
            return session
        return check

    api = APIRouter(prefix=API)

    # -- service -----------------------------------------------------------------------------
    @api.get("/health")
    def health():
        return {"ready": hub.db.ready()}

    @api.get("/about")
    def about():
        return {"name": "Picket", "version": VERSION, "license": "AGPL-3.0-or-later", "source_url": SOURCE_URL}

    # -- setup and session -------------------------------------------------------------------
    @api.post("/session")
    def sign_in(body: SignIn, request: Request, response: Response):
        check_origin(request)
        address = client_key(request)
        pair_key, address_key = f"pair:{body.user_name}|{address}", f"ip:{address}"
        user_key = f"user:{body.user_name}"
        wait = hub.throttle.retry_after(pair_key, address_key)
        # The per-name cap stops guessing spread over many addresses. It refuses only addresses
        # that already failed for this name, so it cannot lock the owner out from a clean address.
        if hub.throttle.has_failures(pair_key):
            wait = max(wait, hub.user_throttle.retry_after(user_key))
        if wait:
            raise ApiError(429, "too_many_requests", "too many failed sign-ins; try again later",
                           {"Retry-After": str(wait)})
        user = hub.accounts.authenticate(body.user_name, body.password)
        if user is None:
            hub.throttle.failure(pair_key, address_key)
            hub.user_throttle.failure(user_key)
            hub.accounts.audit("session.sign_in", "failure", actor_name=body.user_name, address=client_key(request),
                               request_id=request.state.request_id)
            raise ApiError(401, "invalid_credentials", "the user name or password is not correct")
        hub.throttle.success(pair_key)
        hub.accounts.audit("session.sign_in", "success", actor=user, address=client_key(request),
                           request_id=request.state.request_id)
        token, session = hub.accounts.open_session(user)
        set_cookie(response, token)
        return hub.accounts.session_info(session)

    @api.delete("/session", status_code=204)
    def sign_out(request: Request):
        session = read_session(request)
        response = Response(status_code=204)
        if session is not None:
            require_any_session(request)   # CSRF and Origin
            hub.accounts.close_session(request.cookies[config.session.cookie_name])
            hub.accounts.audit("session.sign_out", "success", actor=session.user, address=client_key(request),
                               request_id=request.state.request_id)
        response.delete_cookie(config.session.cookie_name, path="/", secure=config.session.secure_cookie,
                               httponly=True, samesite="strict")
        return response

    @api.get("/me")
    def me(session: AnySessionDep):
        return me_body(session)

    account_routes(api, hub_ref=lambda: hub, config=config, ApiError=ApiError, check_origin=check_origin,
                   client_key=client_key, set_cookie=set_cookie, SessionDep=SessionDep, AnySessionDep=AnySessionDep)

    node_routes(api, hub_ref=lambda: hub, ApiError=ApiError, SessionDep=SessionDep)
    preference_routes(api, hub_ref=lambda: hub, ApiError=ApiError, SessionDep=SessionDep, client_key=client_key)
    notify_routes(api, hub_ref=lambda: hub, ApiError=ApiError, SessionDep=SessionDep)
    avatar_routes(api, hub_ref=lambda: hub, ApiError=ApiError, SessionDep=SessionDep, Session=Session, client_key=client_key)
    ptz_routes(api, hub_ref=lambda: hub, ApiError=ApiError, SessionDep=SessionDep, client_key=client_key)
    capture_routes(api, hub_ref=lambda: hub, ApiError=ApiError, SessionDep=SessionDep, client_key=client_key)

    export_routes(api, hub_ref=lambda: hub, ApiError=ApiError, SessionDep=SessionDep, client_key=client_key,
                  timestamp=timestamp, storage_error=storage_error)
    event_routes(api, hub_ref=lambda: hub, ApiError=ApiError, SessionDep=SessionDep, client_key=client_key,
                 timestamp=timestamp)

    # -- cameras -----------------------------------------------------------------------------
    async def camera_body(session: Session, camera_id: str, health: dict | None) -> dict:
        camera = await run_in_threadpool(hub.camera, camera_id)
        row = await run_in_threadpool(hub.camera_row, camera_id)
        actions = await run_in_threadpool(hub.accounts.actions_for, session.user, camera_id)
        recorder = next((r for r in (health or {}).get("recorders", []) if r.get("camera_id") == camera_id), None)
        reachable = health is not None
        state = camera_state(recorder, reachable=reachable, as_of=utc(time.time()) if reachable else None,
                             stale=not reachable)
        body = {"id": camera.id, "name": camera.name, "group_id": row["group_id"] if row else None,
                "capabilities": await hub.ptz.capabilities(camera_id), "state": state, "actions": actions}
        if session.user.is_admin and row and row["storage_profile"]:
            body["storage_profile"] = row["storage_profile"]
        profile = hub.ptz.profile_of(camera_id)   # read after capabilities() refreshed the node's list
        if session.user.is_admin and profile:
            body["ptz_profile"] = profile
        return body

    @api.get("/cameras")
    async def list_cameras(session: SessionDep):
        visible = [c.id for c in await run_in_threadpool(hub.cameras)
                   if await run_in_threadpool(hub.accounts.actions_for, session.user, c.id)]
        health = await hub.storage_health() if visible else None
        return {"cameras": [await camera_body(session, cid, health) for cid in visible], "next_cursor": None}

    camera_routes(api, hub_ref=lambda: hub, config=config, ApiError=ApiError, client_key=client_key,
                  SessionDep=SessionDep, camera_body=camera_body)

    @api.get("/cameras/{camera_id}")
    async def get_camera(camera_id: str, session: SessionDep):
        if await run_in_threadpool(hub.camera, camera_id) is None \
                or not await run_in_threadpool(hub.accounts.actions_for, session.user, camera_id):
            raise ApiError(404, "not_found", "no such camera")
        return await camera_body(session, camera_id, await hub.storage_health())

    @api.get("/cameras/{camera_id}/still")
    async def still(camera_id: str, session: Annotated[Session, Depends(camera_access("view_live"))],
                    max_width: int = 640):
        if not 64 <= max_width <= 3840:
            raise ApiError(400, "invalid_request", "max_width must be 64 to 3840")
        camera = await run_in_threadpool(hub.camera, camera_id)
        if camera is None:
            raise ApiError(404, "not_found", "no such camera")
        try:
            data = await hub.live.still(camera, max_width)
        except LiveUnavailable:
            raise ApiError(503, "camera_offline", "no recent frame from the camera") from None
        return Response(data, media_type="image/jpeg",
                        headers={"Captured-At": utc(time.time()), "Cache-Control": "no-store"})

    # -- live --------------------------------------------------------------------------------
    def live_body(live_session) -> dict:
        expires = datetime.now(timezone.utc) + timedelta(seconds=hub.live.expires_in(live_session))
        state = hub.live.feeds.state(live_session.camera_id, "hd")
        sd_feed = hub.live.feeds.feeds.get((live_session.camera_id, "sd"))
        hd_feed = hub.live.feeds.feeds.get((live_session.camera_id, "hd"))
        source_feed = sd_feed or hd_feed
        source = source_feed.source if source_feed else "storage"
        degraded_reason = source_feed.degraded_reason if source_feed else None
        hd_reason = hd_feed.failure_reason if hd_feed is not None else None
        if hd_reason and hd_reason != "storage_down_budget_exhausted":
            hd_reason = "camera_hd_down"
        return {"session_id": live_session.id, "camera_id": live_session.camera_id, "container": "fmp4",
                "video_codec": live_session.codec, "expires_utc": format_utc(expires),
                "connect_path": f"{API}/live-sessions/{live_session.id}", "recheck_seconds": 30,
                "playlist_path": f"{API}/live-sessions/{live_session.id}/index.m3u8",
                "profile_preference": live_session.profile_preference,
                "sd_video_codec": live_session.codec, "hd_video_codec": None,
                "sd_path": f"{API}/live-sessions/{live_session.id}/sd",
                "hd_path": f"{API}/live-sessions/{live_session.id}/hd",
                "sd_playlist_path": f"{API}/live-sessions/{live_session.id}/sd/index.m3u8",
                "hd_playlist_path": None,
                "hd_state": state, "hd_reason": hd_reason if state == "unavailable" else None,
                "audio_codec": "aac", "audio_sample_rate_hz": 48000, "audio_channels": 1,
                "source": source, "degraded_reason": degraded_reason}

    @api.post("/cameras/{camera_id}/live")
    async def create_live(camera_id: str, body: LiveRequest, response: Response,
                          session: Annotated[Session, Depends(camera_access("view_live"))]):
        try:
            live_session, created = await hub.live.create_session(camera_id, session.user.id, body.session_id,
                                                                  body.accept_video_codecs, body.profile_preference)
        except PermissionError:
            raise ApiError(409, "session_exists", "that session ID is in use") from None
        except LookupError:
            raise ApiError(404, "not_found", "no such camera") from None
        except TooManySessions:
            raise ApiError(429, "too_many_live_sessions", "close a live view before opening another",
                           {"Retry-After": "30"}) from None
        except CodecUnsupported as exc:
            raise ApiError(409, "codec_unsupported", f"the stream uses {exc.codec}, which the browser did not accept") from None
        except LiveUnavailable as exc:
            log.warning("live unavailable camera=%s: %s", camera_id, exc)
            raise ApiError(503, "camera_offline", "the camera stream is not available") from None
        response.status_code = 201 if created else 200
        return live_body(live_session)

    async def owned_live_session(session_id: str, session: Session):
        """The live session, touched, for its owner or an admin who still holds the grant."""
        # Ownership is decided before the session is touched: a stranger's request must not extend it.
        known = hub.live.sessions.get(session_id) if UUID.match(session_id) else None
        if known is None or (known.user_id != session.user.id and not session.user.is_admin):
            raise ApiError(404, "not_found", "no such live session")
        found = hub.live.touch(session_id)
        if found is None:
            raise ApiError(404, "not_found", "no such live session")
        if "view_live" not in await run_in_threadpool(hub.accounts.actions_for, session.user, found.camera_id):
            hub.live.end(session_id)
            raise ApiError(403, "forbidden", "the camera grant was revoked")
        return found

    async def live_media(found, profile: str, request: Request):
        token = request.cookies.get(config.session.cookie_name, "")

        async def still_allowed() -> bool:
            """Recheck the browser session and live grant while the stream stays open."""
            def check() -> bool:
                current = hub.accounts.load_session(token, renew=False) if token else None
                return (current is not None and not current.user.must_change_password
                        and "view_live" in hub.accounts.actions_for(current.user, found.camera_id))
            return await run_in_threadpool(check)

        fragments = hub.live.fragments(found, still_allowed, profile=profile)
        try:
            first = await fragments.__anext__()
        except (LiveUnavailable, StopAsyncIteration):
            raise ApiError(503, "camera_offline", "the camera stream is not available") from None

        async def body():
            try:
                yield first
                async for fragment in fragments:
                    yield fragment
            finally:
                await fragments.aclose()

        return StreamingResponse(body(), media_type="video/mp4",
                                 headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    async def hls_file(found, name: str):
        if not hub.live.valid_file_name(name):
            raise ApiError(404, "not_found", "no such file")
        try:
            await hub.live.ensure_hls(found.camera_id)
        except LookupError:
            raise ApiError(404, "not_found", "no such live session") from None
        except LiveUnavailable:
            raise ApiError(503, "camera_offline", "the camera stream is not available") from None
        path = hub.live.file(found, name)
        if path is None:
            raise ApiError(404, "not_found", "no such file")
        kind = "application/vnd.apple.mpegurl" if name.endswith(".m3u8") else "video/mp4"
        cache = "no-store" if name.endswith(".m3u8") else "private, max-age=60"
        return FileResponse(path, media_type=kind, headers={"Cache-Control": cache})

    @api.get("/live-sessions/{session_id}")
    async def get_live(session_id: str, session: SessionDep):
        return live_body(await owned_live_session(session_id, session))

    @api.post("/live-sessions/{session_id}/upgrade")
    async def upgrade_live(session_id: str, session: SessionDep):
        found = await owned_live_session(session_id, session)
        if found.profile_preference == "sd":
            raise ApiError(409, "profile_pinned", "this live session is pinned to SD")
        state = hub.live.feeds.state(found.camera_id, "hd")
        retry_after_ms = hub.live.feeds.retry_after_ms(found.camera_id, "hd")
        if state == "idle" or (state == "unavailable" and retry_after_ms == 0):
            hub.live.feeds.schedule_warm(found.camera_id, "hd")
            state = "starting"
            retry_after_ms = 250
        elif state == "starting":
            retry_after_ms = 250
        feed = hub.live.feeds.feeds.get((found.camera_id, "hd"))
        source = feed.source if feed is not None else "storage"
        degraded_reason = feed.degraded_reason if feed is not None else None
        hd_reason = feed.failure_reason if feed is not None else None
        if hd_reason and hd_reason != "storage_down_budget_exhausted":
            hd_reason = "camera_hd_down"
        return {"hd_state": state, "retry_after_ms": retry_after_ms,
                "hd_path": f"{API}/live-sessions/{found.id}/hd",
                "hd_playlist_path": None,
                "hd_reason": hd_reason if state == "unavailable" else None,
                "source": source, "degraded_reason": degraded_reason}

    @api.get("/live-pools")
    async def get_live_pools(session: SessionDep):
        if not session.user.is_admin:
            raise ApiError(403, "forbidden", "this needs the admin role")
        pools = []
        for camera in hub.cameras():
            hd = hub.live.feeds.feeds.get((camera.id, "hd"))
            sd = hub.live.feeds.feeds.get((camera.id, "sd"))
            legacy = hub.live.streams.get(camera.id)
            sd_sessions = sum(1 for live_session in hub.live.sessions.values()
                              if live_session.camera_id == camera.id)
            hd_idle_seconds = hub.preferences.live()["hd_idle_seconds"]
            hd_viewers = len(hd.subscribers) if hd else 0
            hd_last_viewer = hd.idle_since if hd is not None and not hd_viewers and hd.idle_since else 0
            hd_deadline = (hd_last_viewer + hd_idle_seconds - asyncio.get_running_loop().time()
                           if hd_last_viewer and hd_idle_seconds else None)
            now = datetime.now(timezone.utc)
            pools.append({"camera_id": camera.id,
                          "sd_state": "ready" if legacy is not None and legacy.running
                          else hub.live.feeds.state(camera.id, "sd"),
                          "sd_viewers": (len(sd.subscribers) if sd else 0) + sd_sessions,
                          "hd_state": hub.live.feeds.state(camera.id, "hd"),
                          "hd_viewers": hd_viewers,
                          "hd_idle_seconds": hd_idle_seconds,
                          "hd_last_viewer_utc": format_utc(now - timedelta(seconds=max(0, asyncio.get_running_loop().time() - hd_last_viewer)))
                          if hd_last_viewer else None,
                          "hd_idle_deadline_utc": format_utc(now + timedelta(seconds=max(0, hd_deadline)))
                          if hd_deadline is not None else None})
        return {"pools": pools}

    @api.get("/live-sessions/{session_id}/{name}")
    async def live_file(session_id: str, name: str, request: Request, session: SessionDep):
        found = await owned_live_session(session_id, session)
        if name == STREAM_NAME:
            return await live_media(found, "sd", request)
        return await hls_file(found, name)

    @api.get("/live-sessions/{session_id}/{profile}/{name}")
    async def live_profile_file(session_id: str, profile: str, name: str, request: Request,
                                session: SessionDep):
        if profile not in ("sd", "hd"):
            raise ApiError(404, "not_found", "no such file")
        found = await owned_live_session(session_id, session)
        if name == STREAM_NAME:
            return await live_media(found, profile, request)
        if profile == "sd":
            return await hls_file(found, name)
        raise ApiError(404, "not_found", "no such file")

    @api.delete("/live-sessions/{session_id}", status_code=204)
    def end_live(session_id: str, session: SessionDep):
        found = hub.live.sessions.get(session_id) if UUID.match(session_id) else None
        if found is not None:
            if found.user_id != session.user.id and not session.user.is_admin:
                raise ApiError(403, "forbidden", "only the owner or an administrator can end a live session")
            hub.live.end(session_id)
        return Response(status_code=204)

    # -- archive -----------------------------------------------------------------------------
    @api.get("/cameras/{camera_id}/coverage")
    async def coverage(camera_id: str, request: Request,
                       session: Annotated[Session, Depends(camera_access("view_archive"))]):
        query = request.query_params
        start, end = window(query.get("from"), query.get("to"), MAX_COVERAGE_SPAN)
        cursor = query.get("cursor")
        if cursor is not None and (not cursor or len(cursor) > 512):
            raise ApiError(400, "invalid_cursor", "the cursor is not valid")
        try:
            page = await hub.storage.coverage(camera_id, format_utc(start), format_utc(end), cursor)
        except (StorageUnavailable, StorageStatus) as exc:
            raise storage_error(exc) from None
        ids = [m for interval in page.get("intervals", []) for m in interval.get("media_ids", [])]
        await run_in_threadpool(hub.accounts.remember_media, camera_id, ids)
        return {"camera_id": camera_id, "intervals": page.get("intervals", []), "next_cursor": page.get("next_cursor")}

    def wants_json(accept: str | None) -> bool | None:
        """True for JSON, False for HLS, None when neither is acceptable. HLS is the default;
        JSON only when the caller names it before any playlist type (hls.js lists HLS first)."""
        if not accept:
            return False
        kinds = [part.split(";")[0].strip().lower() for part in accept.split(",") if part.strip()]
        for kind in kinds:
            if kind in ("application/vnd.apple.mpegurl", "application/x-mpegurl", "audio/mpegurl"):
                return False
            if kind == "application/json":
                return True
            if kind in ("*/*", "application/*"):
                return False
        return None

    @api.get("/cameras/{camera_id}/playlist")
    async def playlist(camera_id: str, request: Request,
                       session: Annotated[Session, Depends(camera_access("view_archive"))]):
        """An HLS VOD playlist; the contract's Playlist object when Accept names application/json."""
        query = request.query_params
        start, end = window(query.get("from"), query.get("to"), MAX_PLAYLIST_SPAN)
        as_json = wants_json(request.headers.get("accept"))
        if as_json is None:
            raise ApiError(406, "not_acceptable", "the playlist is application/vnd.apple.mpegurl or application/json")
        try:
            entries = await hub.archive.entries(camera_id, start, end)
        except (StorageUnavailable, StorageStatus) as exc:
            raise storage_error(exc) from None
        await run_in_threadpool(hub.accounts.remember_media, camera_id, [e.media_id for e in entries])
        if as_json:
            return JSONResponse(json_playlist(camera_id, start, end, entries),
                                headers={"Cache-Control": "private, no-store"})
        if not entries:
            raise ApiError(404, "no_footage", "there is no recording in that range")
        return Response(hls_playlist(entries, f"{API}/media"), media_type="application/vnd.apple.mpegurl",
                        headers={"Cache-Control": "private, no-store"})

    async def may_play(media_id: str, session: Session) -> None:
        if not UUID.match(media_id):
            raise ApiError(404, "not_found", "no such media")
        found = await run_in_threadpool(hub.accounts.media_access, media_id)
        if found is None or not await run_in_threadpool(hub.accounts.may_play_media, session.user, *found):
            raise ApiError(404, "not_found", "no such media")

    async def stored_layout(media_id: str) -> Layout:
        try:
            return await hub.archive.layout(media_id)
        except (StorageUnavailable, StorageStatus) as exc:
            raise storage_error(exc) from None
        except MediaFormatError:
            raise ApiError(404, "not_found", "no such media") from None

    @api.get("/media/{media_id}/video/init")
    async def media_video_init(media_id: str, session: SessionDep):
        """The initialization part of a segment played video only (see archive.is_video_only)."""
        await may_play(media_id, session)
        layout = await stored_layout(media_id)
        return Response(video_init(layout), media_type="video/mp4",
                        headers={"Cache-Control": "private, max-age=300"})

    @api.get("/media/{media_id}/video")
    async def media_video(media_id: str, session: SessionDep):
        """The fragments of a segment played video only: the audio fragments are removed from each moof
        and the rest streams as stored. The body is sent whole; Range is not offered on this route."""
        await may_play(media_id, session)
        layout = await stored_layout(media_id)
        if layout.size <= layout.init:
            return Response(b"", media_type="video/mp4", headers={"Cache-Control": "private, max-age=300"})
        try:
            upstream = await hub.storage.open_media(media_id, f"bytes={layout.init}-{layout.size - 1}")
        except (StorageUnavailable, StorageStatus) as exc:
            raise storage_error(exc) from None
        if upstream.status_code != 206:
            await upstream.aclose()
            raise ApiError(502, "node_error", "the storage node did not answer with the requested range")

        async def relay():
            try:
                async for chunk in video_fragments(upstream.aiter_raw(), set(layout.audio_tracks)):
                    yield chunk
            except MediaFormatError:
                log.warning("video-only rewrite of %s stopped", media_id)
                raise
            finally:
                await upstream.aclose()

        return StreamingResponse(relay(), media_type="video/mp4",
                                 headers={"Cache-Control": "private, max-age=300"})

    @api.get("/media/{media_id}")
    async def media(media_id: str, request: Request, session: SessionDep):
        await may_play(media_id, session)
        wanted = request.headers.get("range")
        if wanted is not None and not RANGE.match(wanted):
            raise ApiError(400, "invalid_range", "only a single bytes=start-end range is supported")
        try:
            upstream = await hub.storage.open_media(media_id, wanted)
        except (StorageUnavailable, StorageStatus) as exc:
            raise storage_error(exc) from None
        headers = {"Accept-Ranges": "bytes", "Cache-Control": "private, max-age=300"}
        for name in ("content-length", "content-range", "etag"):
            if name in upstream.headers:
                headers[name.title()] = upstream.headers[name]

        async def relay():
            try:
                async for chunk in upstream.aiter_raw():
                    yield chunk
            finally:
                await upstream.aclose()

        return StreamingResponse(relay(), status_code=upstream.status_code, media_type="video/mp4", headers=headers)

    # -- the rest of the contract ------------------------------------------------------------
    @api.api_route("/{rest:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
    def not_implemented(rest: str, request: Request):
        if in_contract(request.method, "/" + rest):
            raise ApiError(501, "not_implemented", "this operation is not part of the first release")
        raise ApiError(404, "not_found", "not found")

    app.include_router(api)

    # -- web build ---------------------------------------------------------------------------
    @app.get("/{path:path}", include_in_schema=False)
    def web(path: str):
        root = config.web_dist
        index = root / "index.html" if root else None
        if root is None or index is None or not index.is_file():
            raise ApiError(404, "web_not_built", "the web build is not installed")
        target = (root / path).resolve() if path else index
        base = root.resolve()
        if path and base in target.parents and target.is_file():
            kind = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
            if target.suffix in (".js", ".mjs"):
                kind = "text/javascript"
            cache = "public, max-age=31536000, immutable" if path.startswith("assets/") else "no-cache"
            return FileResponse(target, media_type=kind, headers={"Cache-Control": cache})
        if path.startswith("assets/") or "." in Path(path).name:
            raise ApiError(404, "not_found", "not found")   # a missing file is not a page route
        return FileResponse(index, media_type="text/html", headers={"Cache-Control": "no-cache"})

    return app
