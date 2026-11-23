"""The emergency page: routes, session checks and the handlers behind them.

Interface for the HTTPS listener (it does not import this module's internals, only calls it):

    app = EmergencyApp(accounts, index, media_root, cameras={"cam01": "Front door"},
                       ptz=PtzController(...) or None, restream=RestreamerProxy(...) or None,
                       allowed_origins=["https://<storage-device>.<tailnet>.ts.net:8443"])
    register_browser_routes(app.dispatch, prefix=app.prefix)    # "/emergency"

* `app.dispatch(request) -> Response` takes a `http.Request` and returns a `http.Response`
  for any path under `app.prefix`. It never raises: an internal error becomes a 500 page.
  The listener calls `response.close()` after writing (see `http.py`).
* `app.routes()` lists `Route(method, pattern, name)` for documentation and for a listener
  that prefers its own table; `dispatch` is the single entry point either way.
* Browser routes need no client certificate and use the account sessions of
  `accounts.AccountStore`. Node routes (`/v1/...`) are not handled here.
* Call `app.close()` at shutdown: it stops any camera that is still moving.

Routes (all under the prefix): `GET /` cameras, `GET|POST /signin`, `POST /signout`,
`GET /archive/<camera>?day=&hour=`, `GET /media/<segment id>` (Range), `GET /live/<camera>`,
`GET /live/<camera>/stream.mp4` (only with a restreamer proxy), `GET /api/live/<camera>/latest`,
`GET /api/ptz/<camera>`, `POST /api/ptz/<camera>/move|stop|preset`, `GET /static/<file>`.

Every response passes through `http.finalize`, which adds the CSP and the other headers.
State-changing requests need a session, a matching `Origin` and the session's CSRF token
(header `X-CSRF-Token`, or the `csrf` form field for the sign-out form).
"""

from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Iterable, Mapping

from ..accounts import AccountStore, Session
from ..ids import valid_camera_id
from ..index import Index
from ..timeutil import parse_utc
from . import live as live_module
from . import pages
from .http import Request, Response, finalize, json_response, redirect
from .live import RestreamerProxy
from .ptz import PtzController, PtzError
from .segments import SegmentStore

LOG = logging.getLogger(__name__)
COOKIE = "__Host-picket-emergency"
STATIC_DIR = Path(__file__).resolve().parent / "static"
STATIC_TYPES = {"emergency.css": "text/css; charset=utf-8", "emergency.js": "text/javascript; charset=utf-8"}
MAX_DAYS = 62
MAX_SEGMENTS = 400
DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")


@dataclass(frozen=True)
class Route:
    method: str
    pattern: str      # regular expression over the path below the prefix
    name: str
    auth: bool = True
    unsafe: bool = False   # changes state: Origin and CSRF checks apply


class EmergencyApp:
    def __init__(self, accounts: AccountStore, index: Index, media_root: Path, cameras: Mapping[str, str], *,
                 ptz: PtzController | None = None, restream: RestreamerProxy | None = None,
                 allowed_origins: Iterable[str] = (), prefix: str = "/emergency",
                 clock: Callable[[], float] = time.time) -> None:
        self.accounts = accounts
        self.index = index
        self.segments = SegmentStore(index, media_root)
        self.cameras = dict(cameras)
        self.ptz = ptz
        self.restream = restream
        self.allowed_origins = frozenset(allowed_origins)
        self.prefix = prefix.rstrip("/")
        self.clock = clock
        self._routes = [
            Route("GET", r"/", "home"),
            Route("GET", r"/signin", "signin_form", auth=False),
            Route("POST", r"/signin", "signin", auth=False, unsafe=True),
            Route("POST", r"/signout", "signout", unsafe=True),
            Route("GET", r"/archive/(?P<camera>[^/]+)", "archive"),
            Route("GET", r"/media/(?P<segment>[^/]+)", "media"),
            Route("GET", r"/live/(?P<camera>[^/]+)", "live_page"),
            Route("GET", r"/live/(?P<camera>[^/]+)/stream\.mp4", "live_stream"),
            Route("GET", r"/api/live/(?P<camera>[^/]+)/latest", "live_latest"),
            Route("GET", r"/api/ptz/(?P<camera>[^/]+)", "ptz_info"),
            Route("POST", r"/api/ptz/(?P<camera>[^/]+)/move", "ptz_move", unsafe=True),
            Route("POST", r"/api/ptz/(?P<camera>[^/]+)/stop", "ptz_stop", unsafe=True),
            Route("POST", r"/api/ptz/(?P<camera>[^/]+)/preset", "ptz_preset", unsafe=True),
            Route("GET", r"/static/(?P<name>[^/]+)", "static", auth=False),
        ]
        self._compiled = [(r, re.compile(r.pattern + r"$")) for r in self._routes]

    def routes(self) -> list[Route]:
        return list(self._routes)

    def close(self) -> None:
        if self.ptz:
            self.ptz.close()

    # -- dispatch -------------------------------------------------------------------------

    def dispatch(self, request: Request) -> Response:
        try:
            return finalize(self._dispatch(request))
        except Exception:  # noqa: BLE001 - the listener must always get an answer
            LOG.exception("emergency handler failed")
            return finalize(pages.message(self.prefix, 500, "Something went wrong",
                                          "The request failed. Try again, and check the node log."))

    def _dispatch(self, request: Request) -> Response:
        path = request.path
        if path == self.prefix:
            return redirect(self.prefix + "/")
        if not path.startswith(self.prefix + "/"):
            return self._error(request, 404, "not-found", "Not found")
        rest = path[len(self.prefix):]
        method = "GET" if request.method == "HEAD" else request.method
        allowed_methods = set()
        for route, pattern in self._compiled:
            match = pattern.match(rest)
            if not match:
                continue
            allowed_methods.add(route.method)
            if route.method != method:
                continue
            session = None
            if route.auth:
                session = self.accounts.lookup_session(request.cookie(COOKIE), request.client_ip)
                if session is None:
                    return self._unauthenticated(request)
            if route.unsafe:
                refusal = self._check_unsafe(request, session)
                if refusal:
                    return refusal
            response = getattr(self, "h_" + route.name)(request, session, **match.groupdict())
            if request.method == "HEAD" and route.name != "media":
                response.close()
                response.body = b""
            return response
        if allowed_methods:
            return self._error(request, 405, "method-not-allowed", "Method not allowed")
        return self._error(request, 404, "not-found", "Not found")

    def _error(self, request: Request, status: int, code: str, text: str) -> Response:
        if request.path.startswith(self.prefix + "/api/"):
            return json_response({"code": code, "message": text}, status)
        return pages.message(self.prefix, status, text, "")

    def _unauthenticated(self, request: Request) -> Response:
        if request.path.startswith(self.prefix + "/api/") or request.path.startswith(self.prefix + "/media/"):
            return json_response({"code": "unauthenticated", "message": "Sign in first"}, 401)
        return redirect(self.prefix + "/signin")

    def _origin_ok(self, request: Request) -> bool:
        origin = request.header("origin")
        if not origin:
            return False
        if self.allowed_origins:
            return origin in self.allowed_origins
        host = request.header("host")
        return bool(host) and origin == f"https://{host}"

    def _check_unsafe(self, request: Request, session: Session | None) -> Response | None:
        if not self._origin_ok(request):
            return self._error(request, 403, "bad-origin", "The request did not come from this page")
        if session is not None:
            supplied = request.header("x-csrf-token") or request.form().get("csrf")
            if not self.accounts.csrf_ok(session, supplied):
                return self._error(request, 403, "bad-csrf", "The request token is missing or wrong")
        return None

    def _camera(self, session: Session, camera: str, action: str = "view_live") -> str | None:
        """The camera ID if it exists and the account may use it. Absent and forbidden look alike."""
        if valid_camera_id(camera) and camera in self.cameras and session.may_view(camera, action):
            return camera
        return None

    # -- sign-in --------------------------------------------------------------------------

    def h_signin_form(self, request: Request, session: None) -> Response:
        return pages.sign_in(self.prefix)

    def h_signin(self, request: Request, session: None) -> Response:
        form = request.form()
        result = self.accounts.authenticate(form.get("username"), form.get("password"), request.client_ip)
        if result.reason == "locked":
            response = pages.sign_in(self.prefix, f"Too many attempts. Wait {result.retry_after} seconds, then try again.")
            response.status = 429
            return response.set("Retry-After", str(result.retry_after))
        if not result.ok:
            response = pages.sign_in(self.prefix, "Sign-in failed. Check your user name and password, then try again.")
            response.status = 401
            return response
        # A new token every time: the cookie the browser sent is ended, never adopted.
        issued = self.accounts.create_session(result.account.username, request.client_ip, request.cookie(COOKIE))
        response = redirect(self.prefix + "/")
        return response.set("Set-Cookie", self._cookie(issued.token, issued.max_age))

    def h_signout(self, request: Request, session: Session) -> Response:
        self.accounts.end_session(request.cookie(COOKIE), request.client_ip)
        return redirect(self.prefix + "/signin").set("Set-Cookie", self._cookie("", 0))

    @staticmethod
    def _cookie(value: str, max_age: int) -> str:
        return f"{COOKIE}={value}; Path=/; Secure; HttpOnly; SameSite=Strict; Max-Age={max_age}"

    # -- pages ----------------------------------------------------------------------------

    def h_home(self, request: Request, session: Session) -> Response:
        cameras = [(cid, name, session.may_view(cid, "view_live"), session.may_view(cid, "view_archive"))
                   for cid, name in sorted(self.cameras.items())
                   if session.may_view(cid, "view_live") or session.may_view(cid, "view_archive")]
        return pages.home(self.prefix, session.username, session.csrf, cameras)

    def h_archive(self, request: Request, session: Session, camera: str) -> Response:
        if self._camera(session, camera, "view_archive") is None:
            return self._error(request, 404, "not-found", "Not found")
        with self.index.lock:
            playable, _gaps = self.index.coverage(camera)
            rows = self.index.segments_of(camera)
        days: list[str] = []
        seen = set()
        for interval in playable:
            moment = interval.start.replace(hour=0, minute=0, second=0, microsecond=0)
            while moment < interval.end:
                if moment.date() not in seen:
                    seen.add(moment.date())
                    days.append(moment.strftime("%Y-%m-%d"))
                moment += timedelta(days=1)
        days = sorted(days, reverse=True)[:MAX_DAYS]
        day = request.query.get("day", "")
        day = day if DAY.match(day) and day in days else (days[0] if days else None)
        hours: dict[int, bool] = {}
        hour: int | None = None
        segments: list[tuple[str, str, str]] = []
        if day:
            start = datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=timezone.utc)
            for h in range(24):
                a, b = start + timedelta(hours=h), start + timedelta(hours=h + 1)
                hours[h] = any(i.start < b and i.end > a for i in playable)
            raw = request.query.get("hour", "")
            if raw.isdigit() and 0 <= int(raw) < 24 and hours.get(int(raw)):
                hour = int(raw)
                a, b = start + timedelta(hours=hour), start + timedelta(hours=hour + 1)
                for sid, _path, s_text, e_text, integrity in rows:
                    s_time, e_time = parse_utc(s_text), parse_utc(e_text)
                    if integrity == "verified" and s_time < b and e_time > a:
                        segments.append((sid, s_time.strftime("%H:%M:%S"), e_time.strftime("%H:%M:%S")))
                        if len(segments) >= MAX_SEGMENTS:
                            break
        return pages.archive(self.prefix, session.username, session.csrf, camera, self.cameras[camera],
                             days, day, hours, hour, segments)

    def h_media(self, request: Request, session: Session, segment: str) -> Response:
        ref = self.segments.lookup(segment)
        if ref is None or not session.may_view(ref.camera_id, "view_archive"):
            return Response(404, [("Content-Type", "text/plain; charset=utf-8")], b"Not found")
        return self.segments.serve(ref, request.header("range"), head=request.method == "HEAD")

    def h_live_page(self, request: Request, session: Session, camera: str) -> Response:
        if self._camera(session, camera) is None:
            return self._error(request, 404, "not-found", "Not found")
        mode = "stream" if self.restream and camera in self.restream.streams else "segments"
        ptz = bool(self.ptz and session.may_ptz(camera) and self.ptz.capabilities(camera)["ptz"])
        presets: list[dict] = []
        if ptz:
            try:
                presets = self.ptz.presets(camera)
            except PtzError:
                presets = []
        return pages.live(self.prefix, session.username, session.csrf, camera, self.cameras[camera], mode, ptz, presets)

    def h_live_stream(self, request: Request, session: Session, camera: str) -> Response:
        if self._camera(session, camera) is None or self.restream is None:
            return self._error(request, 404, "not-found", "Not found")
        return self.restream.serve(camera)

    def h_live_latest(self, request: Request, session: Session, camera: str) -> Response:
        if self._camera(session, camera) is None:
            return self._error(request, 404, "not-found", "Not found")
        found = live_module.latest_segment(self.index, camera, request.query.get("after") or None)
        if found:
            found["age_seconds"] = max(0.0, self.clock() - parse_utc(found["end_utc"]).timestamp())
        return json_response({"segment": found})

    def h_static(self, request: Request, session: None, name: str) -> Response:
        kind = STATIC_TYPES.get(name)
        if kind is None:
            return self._error(request, 404, "not-found", "Not found")
        return Response(200, [("Content-Type", kind), ("Cache-Control", "no-cache")], (STATIC_DIR / name).read_bytes())

    # -- PTZ ------------------------------------------------------------------------------

    def _ptz_guard(self, request: Request, session: Session, camera: str) -> Response | None:
        if self._camera(session, camera) is None:
            return self._error(request, 404, "not-found", "Not found")
        if not session.may_ptz(camera):
            self.accounts.record("ptz", session.username, request.client_ip, f"camera={camera} denied role")
            return json_response({"code": "forbidden", "message": "This account cannot control the camera"}, 403)
        if self.ptz is None or not self.ptz.capabilities(camera)["ptz"]:
            return json_response({"code": "ptz-unavailable", "message": "This camera has no PTZ"}, 409)
        return None

    @staticmethod
    def _ptz_error(exc: PtzError) -> Response:
        return json_response({"code": exc.code, "message": exc.code.replace("-", " ")}, exc.status)

    def h_ptz_info(self, request: Request, session: Session, camera: str) -> Response:
        if self._camera(session, camera) is None:
            return self._error(request, 404, "not-found", "Not found")
        available = bool(self.ptz and session.may_ptz(camera) and self.ptz.capabilities(camera)["ptz"])
        presets: list[dict] = []
        if available:
            try:
                presets = self.ptz.presets(camera)
            except PtzError:
                presets = []
        return json_response({"ptz": available, "presets": presets})

    def h_ptz_move(self, request: Request, session: Session, camera: str) -> Response:
        refusal = self._ptz_guard(request, session, camera)
        if refusal:
            return refusal
        body = request.json()
        if body is None:
            return json_response({"code": "bad-request", "message": "JSON body expected"}, 400)
        try:
            seconds = self.ptz.move(camera, session.username, request.client_ip, body.get("pan", 0),
                                    body.get("tilt", 0), body.get("zoom", 0), body.get("seconds", 1.0))
        except PtzError as exc:
            return self._ptz_error(exc)
        return json_response({"ok": True, "seconds": seconds})

    def h_ptz_stop(self, request: Request, session: Session, camera: str) -> Response:
        refusal = self._ptz_guard(request, session, camera)
        if refusal:
            return refusal
        try:
            self.ptz.stop(camera, session.username, request.client_ip)
        except PtzError as exc:
            return self._ptz_error(exc)
        return json_response({"ok": True})

    def h_ptz_preset(self, request: Request, session: Session, camera: str) -> Response:
        refusal = self._ptz_guard(request, session, camera)
        if refusal:
            return refusal
        body = request.json() or {}
        try:
            self.ptz.goto_preset(camera, session.username, request.client_ip, body.get("preset"))
        except PtzError as exc:
            return self._ptz_error(exc)
        return json_response({"ok": True})
