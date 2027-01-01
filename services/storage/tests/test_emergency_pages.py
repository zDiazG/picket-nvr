import http.server
import json
import sys
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from harness.emergency_env import EmergencyCase, IP, PASSWORD, cookie_of, make_request  # noqa: E402
from picket_storage.emergency import CSP, RestreamerProxy, SECURITY_HEADERS  # noqa: E402
from picket_storage.emergency.segments import parse_range  # noqa: E402

DAY1 = "2026-11-12"
DAY2 = "2026-11-13"


def stamp(day: str, hhmmss: str) -> str:
    return f"{day}T{hhmmss}.000Z"


class Headers(EmergencyCase):
    def test_csp_is_defined_once_and_has_no_inline_allowance(self) -> None:
        for forbidden in ("unsafe-inline", "unsafe-eval", "*", "http:"):
            self.assertNotIn(forbidden, CSP)
        for needed in ("default-src 'none'", "script-src 'self'", "style-src 'self'", "frame-ancestors 'none'",
                       "base-uri 'none'", "form-action 'self'"):
            self.assertIn(needed, CSP)

    def test_every_kind_of_response_carries_the_security_headers(self) -> None:
        token, csrf = self.sign_in()
        sid = self.add_segment("cam01", stamp(DAY1, "10:00:00"), stamp(DAY1, "10:01:00"))
        responses = [
            self.get("/emergency/signin", None),                       # page
            self.get("/emergency/", None),                             # redirect
            self.get("/emergency/nothing", None),                      # 404
            self.get("/emergency/static/emergency.css", None),         # static
            self.get("/emergency/api/ptz/cam01", None),                # 401 JSON
            self.get("/emergency/", token),
            self.get(f"/emergency/media/{sid}", token),                # media
            self.get("/emergency/media/not-an-id", token),             # 404 text
            self.app.dispatch(make_request("POST", "/emergency/signout", origin=None, cookie=token)),  # 403
        ]
        for response in responses:
            for name, value in SECURITY_HEADERS:
                self.assertEqual(response.header(name), value, (response.status, name))
            self.assertIsNotNone(response.header("Cache-Control"))
            response.close()

    def test_pages_have_no_inline_script_style_or_handlers(self) -> None:
        token, _ = self.sign_in()
        self.add_segment("cam01", stamp(DAY1, "10:00:00"), stamp(DAY1, "10:01:00"))
        pages = [self.get("/emergency/signin", None), self.get("/emergency/", token),
                 self.get("/emergency/archive/cam01", token, {"day": DAY1, "hour": "10"}),
                 self.get("/emergency/live/cam01", token)]
        for response in pages:
            text = response.read_all().decode()
            self.assertEqual(response.status, 200)
            self.assertNotRegex(text, r"<script(?![^>]*\bsrc=)")
            self.assertNotRegex(text, r"<script[^>]*>[^<]")
            self.assertNotRegex(text, r"\sstyle\s*=")
            self.assertNotRegex(text, r"<style")
            self.assertNotRegex(text, r"\son[a-z]+\s*=")
            self.assertNotRegex(text, r"(?:src|href)=[\"']?https?://")

    def test_static_files_are_a_fixed_allow_list(self) -> None:
        css = self.get("/emergency/static/emergency.css", None)
        self.assertEqual(css.status, 200)
        text = css.read_all().decode()
        self.assertIn("--bg: #0d1117", text)
        self.assertNotRegex(text, r"@import|url\(")
        self.assertEqual(self.get("/emergency/static/emergency.js", None).status, 200)
        for name in ("..%2Femergency.css", "app.py", "__init__.py", "emergency.css/../app.py"):
            self.assertEqual(self.get(f"/emergency/static/{name}", None).status, 404)

    def test_the_page_needs_no_hub(self) -> None:
        # The app is built from local state only: accounts, index and media root.
        token, _ = self.sign_in()
        self.assertEqual(self.get("/emergency/", token).status, 200)


class SignIn(EmergencyCase):
    def test_success_sets_a_locked_down_cookie(self) -> None:
        response = self.app.dispatch(make_request("POST", "/emergency/signin",
                                                  form={"username": "ana", "password": PASSWORD}))
        self.assertEqual((response.status, response.header("Location")), (303, "/emergency/"))
        cookie = response.header("Set-Cookie")
        for part in ("__Host-picket-emergency=", "Secure", "HttpOnly", "SameSite=Strict", "Path=/"):
            self.assertIn(part, cookie)
        self.assertNotIn("Domain", cookie)

    def test_failure_does_not_say_which_field_was_wrong(self) -> None:
        wrong = self.app.dispatch(make_request("POST", "/emergency/signin", form={"username": "ana", "password": "x" * 14}))
        ghost = self.app.dispatch(make_request("POST", "/emergency/signin", form={"username": "ghost", "password": "x" * 14}))
        self.assertEqual((wrong.status, ghost.status), (401, 401))
        self.assertEqual(wrong.read_all(), ghost.read_all())
        self.assertIsNone(wrong.header("Set-Cookie"))

    def test_lockout_answers_429_with_retry_after_and_audits(self) -> None:
        for _ in range(5):
            self.app.dispatch(make_request("POST", "/emergency/signin", form={"username": "ana", "password": "x" * 14}))
        locked = self.app.dispatch(make_request("POST", "/emergency/signin",
                                                form={"username": "ana", "password": PASSWORD}))
        self.assertEqual(locked.status, 429)
        self.assertGreater(int(locked.header("Retry-After")), 0)
        events = [r["event"] for r in self.store.audit_rows()]
        self.assertIn("lockout", events)
        self.assertIn("signin_fail", events)

    def test_session_fixation_a_planted_cookie_is_replaced(self) -> None:
        planted = self.store.create_session("ana", IP).token
        response = self.app.dispatch(make_request("POST", "/emergency/signin", cookie=planted,
                                                  form={"username": "ana", "password": PASSWORD}))
        fresh = cookie_of(response)
        self.assertNotEqual(fresh, planted)
        self.assertEqual(self.get("/emergency/", planted).status, 303)   # ended
        self.assertEqual(self.get("/emergency/", fresh).status, 200)

    def test_sign_in_needs_the_right_origin(self) -> None:
        for origin in (None, "https://evil.example.test"):
            response = self.app.dispatch(make_request("POST", "/emergency/signin", origin=origin,
                                                      form={"username": "ana", "password": PASSWORD}))
            self.assertEqual(response.status, 403)

    def test_the_referrer_policy_lets_a_browser_name_the_origin(self) -> None:
        # With "no-referrer" a browser posts the sign-in form with "Origin: null", which gets 403.
        page = self.app.dispatch(make_request("GET", "/emergency/signin"))
        self.assertEqual(page.header("Referrer-Policy"), "same-origin")
        self.assertIn('<meta name="referrer" content="same-origin">', page.read_all().decode())
        opaque = self.app.dispatch(make_request("POST", "/emergency/signin", origin="null",
                                                form={"username": "ana", "password": PASSWORD}))
        self.assertEqual(opaque.status, 403)

    def test_origin_falls_back_to_the_host_header(self) -> None:
        app = self.make_app()
        app.allowed_origins = frozenset()
        ok = app.dispatch(make_request("POST", "/emergency/signin", form={"username": "ana", "password": PASSWORD}))
        self.assertEqual(ok.status, 303)

    def test_signout_needs_csrf_and_ends_the_session(self) -> None:
        token, csrf = self.sign_in()
        no_csrf = self.app.dispatch(make_request("POST", "/emergency/signout", cookie=token))
        wrong = self.app.dispatch(make_request("POST", "/emergency/signout", cookie=token, csrf="nope"))
        self.assertEqual((no_csrf.status, wrong.status), (403, 403))
        self.assertEqual(self.get("/emergency/", token).status, 200)
        out = self.app.dispatch(make_request("POST", "/emergency/signout", cookie=token, form={"csrf": csrf}))
        self.assertEqual(out.status, 303)
        self.assertIn("Max-Age=0", out.header("Set-Cookie"))
        self.assertEqual(self.get("/emergency/", token).status, 303)
        self.assertIn("signout", [r["event"] for r in self.store.audit_rows()])

    def test_unauthenticated_requests_are_redirected_or_refused(self) -> None:
        self.assertEqual(self.get("/emergency/", None).header("Location"), "/emergency/signin")
        self.assertEqual(self.get("/emergency/archive/cam01", None).status, 303)
        self.assertEqual(self.get("/emergency/api/live/cam01/latest", None).status, 401)

    def test_idle_session_expires(self) -> None:
        token, _ = self.sign_in()
        self.store.clock = lambda: __import__("time").time() + 31 * 60
        self.assertEqual(self.get("/emergency/", token).status, 303)

    def test_unsupported_method_is_405(self) -> None:
        self.assertEqual(self.app.dispatch(make_request("DELETE", "/emergency/signin")).status, 405)


class Archive(EmergencyCase):
    def test_pickers_come_from_the_coverage(self) -> None:
        self.add_segment("cam01", stamp(DAY1, "09:59:30"), stamp(DAY1, "10:00:30"))
        self.add_segment("cam01", stamp(DAY1, "10:00:30"), stamp(DAY1, "10:01:30"))
        self.add_segment("cam01", stamp(DAY2, "23:30:00"), stamp(DAY2, "23:31:00"))
        token, _ = self.sign_in()
        page = self.get("/emergency/archive/cam01", token).read_all().decode()
        self.assertIn(f"?day={DAY1}", page)
        self.assertIn(f"?day={DAY2}", page)
        self.assertLess(page.index(DAY2), page.index(DAY1))     # newest first; DAY2 is selected by default
        page = self.get("/emergency/archive/cam01", token, {"day": DAY1}).read_all().decode()
        self.assertIn(f"day={DAY1}&amp;hour=9", page)
        self.assertIn(f"day={DAY1}&amp;hour=10", page)
        self.assertNotIn("hour=11", page)
        self.assertIn('aria-label="no recording at hour 11"', page)

    def test_hour_lists_one_player_per_verified_segment(self) -> None:
        first = self.add_segment("cam01", stamp(DAY1, "10:00:00"), stamp(DAY1, "10:01:00"))
        second = self.add_segment("cam01", stamp(DAY1, "10:01:00"), stamp(DAY1, "10:02:00"))
        broken = self.add_segment("cam01", stamp(DAY1, "10:02:00"), stamp(DAY1, "10:03:00"), integrity="corrupt")
        token, _ = self.sign_in()
        page = self.get("/emergency/archive/cam01", token, {"day": DAY1, "hour": "10"}).read_all().decode()
        self.assertEqual(page.count("<video"), 2)
        self.assertIn(f'src="/emergency/media/{first}"', page)
        self.assertIn(f'src="/emergency/media/{second}"', page)
        self.assertNotIn(broken, page)
        self.assertIn('preload="none"', page)

    def test_bad_query_values_fall_back_safely(self) -> None:
        self.add_segment("cam01", stamp(DAY1, "10:00:00"), stamp(DAY1, "10:01:00"))
        token, _ = self.sign_in()
        for query in ({"day": "2026-13-45"}, {"day": "<script>"}, {"day": DAY1, "hour": "99"},
                      {"day": DAY1, "hour": "3"}, {"day": DAY1, "hour": "-1"}, {"day": DAY1, "hour": "x"}):
            response = self.get("/emergency/archive/cam01", token, query)
            self.assertEqual(response.status, 200)
            self.assertNotIn("<script>", response.read_all().decode())

    def test_cameras_outside_the_account_or_unknown_do_not_exist(self) -> None:
        token, _ = self.sign_in("vic")
        self.assertEqual(self.get("/emergency/archive/cam01", token).status, 404)
        self.assertEqual(self.get("/emergency/archive/cam99", token).status, 404)
        self.assertEqual(self.get("/emergency/archive/..%2f", token).status, 404)
        self.assertEqual(self.get("/emergency/archive/cam02", token).status, 200)
        home = self.get("/emergency/", token).read_all().decode()
        self.assertIn("Garage", home)
        self.assertNotIn("Front door", home)

    def test_empty_camera_says_so(self) -> None:
        token, _ = self.sign_in()
        self.assertIn("Nothing is recorded", self.get("/emergency/archive/cam02", token).read_all().decode())


class Media(EmergencyCase):
    DATA = bytes(range(256)) * 8     # 2048 bytes

    def setUp(self) -> None:
        super().setUp()
        self.sid = self.add_segment("cam01", stamp(DAY1, "10:00:00"), stamp(DAY1, "10:01:00"), self.DATA)
        self.token, _ = self.sign_in()

    def fetch(self, sid=None, rng=None, method="GET", token="default"):
        headers = {"Range": rng} if rng else None
        return self.get(f"/emergency/media/{sid or self.sid}", self.token if token == "default" else token,
                        headers=headers, method=method)

    def test_whole_file(self) -> None:
        response = self.fetch()
        self.assertEqual((response.status, response.header("Content-Type")), (200, "video/mp4"))
        self.assertEqual(response.header("Accept-Ranges"), "bytes")
        self.assertEqual(response.header("Content-Length"), str(len(self.DATA)))
        self.assertEqual(response.read_all(), self.DATA)

    def test_ranges(self) -> None:
        cases = {"bytes=0-99": (0, 99), "bytes=100-": (100, 2047), "bytes=-10": (2038, 2047),
                 "bytes=2040-9999": (2040, 2047), "bytes=5-5": (5, 5), "bytes=-99999": (0, 2047)}
        for header, (first, last) in cases.items():
            response = self.fetch(rng=header)
            self.assertEqual(response.status, 206, header)
            self.assertEqual(response.header("Content-Range"), f"bytes {first}-{last}/2048")
            self.assertEqual(response.header("Content-Length"), str(last - first + 1))
            self.assertEqual(response.read_all(), self.DATA[first:last + 1], header)

    def test_unsatisfiable_ranges_answer_416(self) -> None:
        for header in ("bytes=2048-", "bytes=5000-6000", "bytes=-0", "bytes=9-3"):
            response = self.fetch(rng=header)
            self.assertEqual(response.status, 416, header)
            self.assertEqual(response.header("Content-Range"), "bytes */2048")
            response.close()

    def test_ignored_ranges_serve_the_whole_file(self) -> None:
        for header in ("bytes=0-1,5-6", "items=0-5", "bytes=abc", "bytes=", "bytes=-", "garbage"):
            response = self.fetch(rng=header)
            self.assertEqual(response.status, 200, header)
            self.assertEqual(len(response.read_all()), len(self.DATA))

    def test_parse_range_unit(self) -> None:
        self.assertEqual(parse_range("bytes=0-0", 1), (0, 0))
        self.assertEqual(parse_range("bytes=0-", 0), "unsatisfiable")
        self.assertIsNone(parse_range(None, 10))

    def test_head_has_headers_and_no_body(self) -> None:
        response = self.fetch(method="HEAD", rng="bytes=0-9")
        self.assertEqual((response.status, response.header("Content-Length")), (206, "10"))
        self.assertEqual(response.read_all(), b"")

    def test_a_partial_read_releases_the_file(self) -> None:
        response = self.fetch(rng="bytes=0-9")
        next(iter(response.body))
        response.close()           # the client went away; no ResourceWarning under -W error

    def test_authentication_and_account_camera_list_apply(self) -> None:
        self.assertEqual(self.fetch(token=None).status, 401)
        other, _ = self.sign_in("vic")
        self.assertEqual(self.fetch(token=other).status, 404)

    def test_ids_that_are_not_indexed_segments_are_refused(self) -> None:
        for sid in ("../../etc/passwd", "..%2f..%2fetc%2fpasswd", "0" * 36, "x", "a" * 500,
                    self.sid + "/../" + self.sid, self.sid.upper(), "continuous/cam01/x.mp4"):
            self.assertEqual(self.fetch(sid=sid).status, 404, sid)

    def test_unverified_segments_are_not_served(self) -> None:
        for state in ("missing", "corrupt"):
            sid = self.add_segment("cam01", stamp(DAY1, "11:00:00"), stamp(DAY1, "11:01:00"), integrity=state)
            self.assertEqual(self.fetch(sid=sid).status, 404, state)

    def test_an_index_path_that_leaves_the_root_is_refused(self) -> None:
        for relative in ("../outside.mp4", "continuous/../../outside.mp4", str(self.outside)):
            sid = self.add_segment("cam01", stamp(DAY1, "12:00:00"), stamp(DAY1, "12:01:00"), relative=relative,
                                   size=self.outside.stat().st_size, write=False)
            self.assertEqual(self.fetch(sid=sid).status, 404, relative)

    def test_a_symlink_out_of_the_root_is_refused(self) -> None:
        link_dir = self.root / "continuous" / "cam01" / "link"
        link_dir.mkdir(parents=True)
        (link_dir / "file.mp4").symlink_to(self.outside)               # final component
        (self.root / "continuous" / "cam01" / "dir").symlink_to(self.dir)  # directory component
        size = self.outside.stat().st_size
        for relative in ("continuous/cam01/link/file.mp4", "continuous/cam01/dir/outside.mp4"):
            sid = self.add_segment("cam01", stamp(DAY1, "13:00:00"), stamp(DAY1, "13:01:00"), relative=relative, size=size, write=False)
            self.assertEqual(self.fetch(sid=sid).status, 404, relative)

    def test_size_mismatch_and_missing_file_are_refused(self) -> None:
        wrong = self.add_segment("cam01", stamp(DAY1, "14:00:00"), stamp(DAY1, "14:01:00"), size=1)
        self.assertEqual(self.fetch(sid=wrong).status, 404)
        gone = self.add_segment("cam01", stamp(DAY1, "15:00:00"), stamp(DAY1, "15:01:00"))
        with self.index.lock:
            relative = self.index.db.execute("SELECT relative_path FROM segments WHERE segment_id=?", (gone,)).fetchone()[0]
        (self.root / relative).unlink()
        self.assertEqual(self.fetch(sid=gone).status, 404)

    def test_a_directory_is_not_a_segment(self) -> None:
        (self.root / "continuous" / "cam01" / "isdir").mkdir()
        sid = self.add_segment("cam01", stamp(DAY1, "16:00:00"), stamp(DAY1, "16:01:00"),
                               relative="continuous/cam01/isdir", size=4096, write=False)
        self.assertEqual(self.fetch(sid=sid).status, 404)


class Live(EmergencyCase):
    def test_latest_returns_the_newest_and_the_one_after(self) -> None:
        a = self.add_segment("cam01", stamp(DAY1, "10:00:00"), stamp(DAY1, "10:01:00"))
        b = self.add_segment("cam01", stamp(DAY1, "10:01:00"), stamp(DAY1, "10:02:00"))
        self.add_segment("cam01", stamp(DAY1, "10:02:00"), stamp(DAY1, "10:03:00"), integrity="missing")
        token, _ = self.sign_in()
        newest = json.loads(self.get("/emergency/api/live/cam01/latest", token).read_all())
        self.assertEqual(newest["segment"]["segment_id"], b)
        self.assertGreaterEqual(newest["segment"]["age_seconds"], 0)
        after = json.loads(self.get("/emergency/api/live/cam01/latest", token, {"after": a}).read_all())
        self.assertEqual(after["segment"]["segment_id"], b)
        nothing = json.loads(self.get("/emergency/api/live/cam01/latest", token, {"after": b}).read_all())
        self.assertIsNone(nothing["segment"])
        empty = json.loads(self.get("/emergency/api/live/cam02/latest", token).read_all())
        self.assertIsNone(empty["segment"])

    def test_page_uses_segments_without_a_restreamer(self) -> None:
        token, _ = self.sign_in()
        page = self.get("/emergency/live/cam01", token).read_all().decode()
        self.assertIn('data-mode="segments"', page)
        self.assertNotIn("stream.mp4", page)
        self.assertEqual(self.get("/emergency/live/cam01/stream.mp4", token).status, 404)
        self.assertEqual(self.get("/emergency/live/cam09", token).status, 404)


class FakeRestreamer(http.server.ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self) -> None:
        self.paths: list[str] = []
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                outer.paths.append(self.path)
                if not self.path.startswith("/api/stream.mp4?src="):
                    self.send_error(404)
                    return
                self.send_response(200)
                self.send_header("Content-Type", "video/mp4")
                self.end_headers()
                self.wfile.write(b"fragmented-bytes" * 4)

        super().__init__(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()


class Proxy(EmergencyCase):
    def setUp(self) -> None:
        super().setUp()
        self.upstream = FakeRestreamer()
        self.addCleanup(self.upstream.server_close)
        self.addCleanup(self.upstream.shutdown)
        self.proxy = RestreamerProxy(f"127.0.0.1:{self.upstream.server_address[1]}", {"cam01": "cam01_sub"})
        self.app = self.make_app(restream=self.proxy)

    def test_stream_is_proxied_from_a_fixed_path_with_a_server_chosen_name(self) -> None:
        token, _ = self.sign_in(app=self.app)
        page = self.get("/emergency/live/cam01", token, app=self.app).read_all().decode()
        self.assertIn('data-mode="stream"', page)
        response = self.get("/emergency/live/cam01/stream.mp4", token, query={"src": "../../secret", "path": "/api/config"},
                            app=self.app)
        self.assertEqual((response.status, response.header("Content-Type")), (200, "video/mp4"))
        self.assertEqual(response.read_all(), b"fragmented-bytes" * 4)
        self.assertEqual(self.upstream.paths, ["/api/stream.mp4?src=cam01_sub"])

    def test_cameras_without_a_stream_fall_back_to_segments(self) -> None:
        token, _ = self.sign_in(app=self.app)
        self.assertIn('data-mode="segments"', self.get("/emergency/live/cam02", token, app=self.app).read_all().decode())
        self.assertEqual(self.get("/emergency/live/cam02/stream.mp4", token, app=self.app).status, 404)

    def test_non_loopback_upstream_is_refused(self) -> None:
        for address in ("192.0.2.1:1984", "example.test:1984", "127.0.0.1:x"):
            with self.assertRaises(ValueError):
                RestreamerProxy(address, {})

    def test_unreachable_upstream_is_a_502_and_frees_the_slot(self) -> None:
        dead = RestreamerProxy("127.0.0.1:9", {"cam01": "cam01_sub"})
        for _ in range(10):
            self.assertEqual(dead.serve("cam01").status, 502)

    def test_stream_count_is_bounded(self) -> None:
        held = [self.proxy._slots.acquire() for _ in range(4)]
        self.assertTrue(all(held))
        self.assertEqual(self.proxy.serve("cam01").status, 503)


class Errors(EmergencyCase):
    def test_a_handler_failure_is_a_500_page_without_details(self) -> None:
        token, _ = self.sign_in()
        self.app.h_home = lambda *a, **k: 1 / 0
        with self.assertLogs("picket_storage.emergency.app", "ERROR"):
            response = self.get("/emergency/", token)
        self.assertEqual(response.status, 500)
        self.assertNotIn("ZeroDivision", response.read_all().decode())
        self.assertIsNotNone(response.header("Content-Security-Policy"))


if __name__ == "__main__":
    unittest.main()
