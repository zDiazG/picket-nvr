"""Instance appearance and per-user preferences over real HTTP and SQLite."""

import json
import sqlite3
from contextlib import closing

import pytest
from fastapi.testclient import TestClient

from tests.conftest import ORIGIN, PASSWORD, Browser, make_config, running
from picket_hub import preferences
from picket_hub.live_feed import Feed

API = "/api/v1"

GRAPHITE = {"bg": "#0d1117", "surface": "#161b22", "raised": "#21262d", "border": "#30363d", "text": "#e6edf3",
            "muted": "#9198a1", "accent": "#d29922", "accent_text": "#0d1117", "danger": "#f85149", "ok": "#3fb950"}


ACCENT = "#9a7620"   # 3.96:1 or better on every built-in page and card color


def appearance(**change) -> dict:
    return {"default_theme": "graphite", "default_scale": 100, "accent": None, "locked": False, "palettes": [],
            **change}


def palette(palette_id="harbour", **tokens) -> dict:
    return {"id": palette_id, "name": "Harbour", "base": "graphite", "tokens": {**GRAPHITE, **tokens}}


@pytest.fixture
def admin(tmp_path, pki):
    config = make_config(tmp_path, pki)
    with running(config) as (app, browser):
        assert browser.setup(config).status_code == 201
        browser.app, browser.config = app, config
        yield browser


@pytest.fixture
def viewer(admin):
    created = admin.post(f"{API}/users", json={"user_name": "viewer1", "email": "v@example.org", "roles": ["viewer"],
                                               "initial_password": "initial password 1"})
    assert created.status_code == 201, created.text
    other = Browser(TestClient(admin.app, base_url=ORIGIN))
    first = other.sign_in("viewer1", "initial password 1")
    other.client.put(f"{API}/me/password", headers={"Origin": ORIGIN, "X-CSRF-Token": first.json()["csrf_token"]},
                     json={"current_password": "initial password 1", "new_password": PASSWORD})
    assert other.sign_in("viewer1", PASSWORD).status_code == 200
    return other


def put(browser, document):
    return browser.request("PUT", f"{API}/settings/appearance", json=document)


def put_me(browser, **change):
    body = {"theme": None, "scale": None, "camera_layout": {"group_id": None, "columns": None}, **change}
    return browser.request("PUT", f"{API}/me/settings", json=body)


def test_contrast_matches_known_wcag_values():
    assert round(preferences.ratio("#000000", "#ffffff"), 2) == 21.0
    assert round(preferences.ratio("#767676", "#ffffff"), 2) == 4.54      # the usual AA grey on white
    assert round(preferences.ratio("#777777", "#ffffff"), 2) == 4.48
    assert preferences.ratio("#d29922", "#0d1117") == preferences.ratio("#0d1117", "#d29922")


def test_live_settings_are_admin_only_recently_confirmed_and_apply_hd_linger(admin, viewer):
    hub = admin.app.state.hub
    assert admin.get(f"{API}/settings/live").json() == {"hd_idle_seconds": 10800}
    assert viewer.get(f"{API}/settings/live").status_code == 403

    with hub.db.connect() as db:
        db.execute("UPDATE sessions SET recent_until=0")
    denied = admin.request("PUT", f"{API}/settings/live", json={"hd_idle_seconds": 3600})
    assert denied.status_code == 403 and denied.json()["code"] == "recent_sign_in_required"

    assert admin.sign_in("owner", PASSWORD).status_code == 200
    response = admin.request("PUT", f"{API}/settings/live", json={"hd_idle_seconds": 3600})
    assert response.status_code == 200 and response.json() == {"hd_idle_seconds": 3600}
    assert hub.live.feeds.linger_by_profile["hd"] == 3600

    invalid = admin.request("PUT", f"{API}/settings/live", json={"hd_idle_seconds": 299})
    assert invalid.status_code == 400
    assert admin.get(f"{API}/settings/live").json() == {"hd_idle_seconds": 3600}


def test_a_saved_hd_idle_period_applies_to_a_pool_that_is_already_idle(admin):
    feeds = admin.app.state.hub.live.feeds
    feed = Feed("cam01", "hd")
    feeds.feeds[("cam01", "hd")] = feed
    assert admin.sign_in("owner", PASSWORD).status_code == 200

    assert admin.request("PUT", f"{API}/settings/live", json={"hd_idle_seconds": 600}).status_code == 200
    timer = feed.reaper
    assert feed.idle_since and timer is not None and not timer.done()

    assert admin.request("PUT", f"{API}/settings/live", json={"hd_idle_seconds": 0}).status_code == 200
    assert admin.get(f"{API}/settings/live").json() == {"hd_idle_seconds": 0}
    assert timer.cancelled() and feeds.feeds[("cam01", "hd")] is feed


def test_the_built_in_themes_pass_their_own_rule():
    from_adr = {"graphite": GRAPHITE,
                "amoled": {"bg": "#000000", "surface": "#0b0d10", "raised": "#15181d", "text": "#e2e6ea",
                           "muted": "#8b929a", "accent": "#d29922", "accent_text": "#000000", "danger": "#f85149",
                           "ok": "#3fb950"},
                "light": {"bg": "#ffffff", "surface": "#f6f8fa", "raised": "#eaeef2", "text": "#1f2328",
                          "muted": "#59636e", "accent": "#855800", "accent_text": "#ffffff", "danger": "#cf222e",
                          "ok": "#116329"}}
    for name, tokens in from_adr.items():
        assert all(r >= 4.5 for _, _, r in preferences.palette_pairs(tokens)), name
    # no accent reaches 4.5:1 on every built-in background; amber is fine on dark and the light theme has its own
    assert all(r >= 4.5 for _, _, r in preferences.accent_pairs("#d29922")[:4])
    best = max(min(r for _, _, r in preferences.accent_pairs(f"#{v:02x}{v:02x}{v:02x}")) for v in range(256))
    assert best < 4.5   # why the hub asks 3:1 of an accent


def test_the_default_appearance_is_graphite_unlocked_without_palettes(admin, viewer):
    expected = {"default_theme": "graphite", "default_scale": 100, "accent": None, "locked": False, "palettes": [],
                "motion": preferences.DEFAULT_MOTION, "time_zone": "UTC",
                "capture": {"default_part_seconds": 900, "default_duration_seconds": 1800}, "default_language": None,
                "default_density": "comfortable", "default_layout": "classic"}
    assert admin.get(f"{API}/settings/appearance").json() == expected
    assert viewer.get(f"{API}/settings/appearance").json() == expected          # any signed-in user reads it
    assert Browser(TestClient(admin.app, base_url=ORIGIN)).get(f"{API}/settings/appearance").status_code == 401


def test_an_admin_stores_an_appearance_with_its_contrast_report(admin):
    document = appearance(default_theme="palette:harbour", default_scale=110, accent={"color": ACCENT},
                          locked=True, palettes=[palette()])
    response = put(admin, document)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["default_scale"] == 110 and body["locked"] is True and body["default_theme"] == "palette:harbour"
    assert body["accent"]["color"] == ACCENT
    assert [(c["theme"], c["background"]) for c in body["accent"]["contrast"]] == [
        (t, b) for t in ("graphite", "amoled", "light") for b in ("bg", "surface")]
    assert all(c["ratio"] >= 3.0 for c in body["accent"]["contrast"])
    (stored,) = body["palettes"]
    report = stored["contrast"]
    assert report["algorithm"] == "wcag-2.x" and report["minimum_ratio"] == 4.5 and report["checked_utc"].endswith("Z")
    assert len(report["pairs"]) == 16 and all(p["ratio"] >= 4.5 for p in report["pairs"])
    assert {"foreground": "text", "background": "bg", "ratio": 16.02} in report["pairs"]
    assert admin.get(f"{API}/settings/appearance").json() == body
    entry = admin.get(f"{API}/audit?action=settings.appearance").json()["entries"][0]
    assert entry["outcome"] == "success" and entry["target"] == {"type": "setting", "id": "appearance"}


def test_a_failing_pair_refuses_the_whole_request_with_one_violation_per_pair(admin):
    before = admin.get(f"{API}/settings/appearance").json()
    bad = palette(text="#2a3038", muted="#303842")      # dark text on a dark page
    response = put(admin, appearance(default_scale=120, palettes=[palette("good"), bad]))
    assert response.status_code == 422
    body = response.json()
    assert body["code"] == "contrast_too_low" and body["request_id"]
    assert set(body) == {"code", "message", "request_id", "violations"}
    paths = [v["path"] for v in body["violations"]]
    assert paths.count("palettes[1].tokens.text") == 3 and paths.count("palettes[1].tokens.muted") == 3
    assert not any(p.startswith("palettes[0]") for p in paths)
    assert all("below 4.5:1" in v["message"] for v in body["violations"])
    assert admin.get(f"{API}/settings/appearance").json() == before            # nothing changed
    denied = admin.get(f"{API}/audit?action=settings.appearance").json()["entries"][0]
    assert denied["outcome"] == "denied"


def test_the_label_on_the_accent_is_checked(admin):
    response = put(admin, appearance(palettes=[palette(accent_text="#e0b040")]))
    assert response.status_code == 422
    assert [v["path"] for v in response.json()["violations"]] == ["palettes[0].tokens.accent_text"]


def test_an_accent_must_read_on_all_three_built_in_themes(admin):
    # the dark-theme amber is 2.5:1 on the light page, a pale yellow is 1.1:1 there
    response = put(admin, appearance(accent={"color": "#ffee99"}))
    assert response.status_code == 422 and response.json()["code"] == "contrast_too_low"
    assert [v["path"] for v in response.json()["violations"]] == ["accent.color"] * 2   # light: bg and surface
    assert put(admin, appearance(accent={"color": "#d29922"})).status_code == 422
    assert put(admin, appearance(accent={"color": ACCENT})).status_code == 200


def test_a_default_theme_must_name_an_existing_palette(admin):
    response = put(admin, appearance(default_theme="palette:missing"))
    assert response.status_code == 422 and response.json()["code"] == "unknown_palette"
    assert put(admin, appearance(default_theme="palette:harbour", palettes=[palette()])).status_code == 200


def test_duplicate_palette_ids_are_refused(admin):
    response = put(admin, appearance(palettes=[palette(), palette()]))
    assert response.status_code == 422 and response.json()["code"] == "invalid_settings"
    assert response.json()["violations"][0]["path"] == "palettes[1].id"


@pytest.mark.parametrize("change", [
    {"default_scale": 84}, {"default_scale": 131}, {"default_scale": 102}, {"default_theme": "neon"},
    {"accent": {"color": "#D29922"}}, {"locked": "yes"}, {"palettes": [palette()] * 9}, {"surprise": 1},
    {"palettes": [{**palette(), "base": "neon"}]}, {"palettes": [palette("Bad Id")]},
    {"palettes": [palette(bg="red")]}, {"palettes": [{**palette(), "name": ""}]},
])
def test_malformed_appearance_is_a_400(admin, change):
    response = put(admin, {**appearance(), **change})
    assert response.status_code == 400 and response.json()["code"] == "invalid_request", change


def test_only_an_admin_writes_the_appearance(admin, viewer):
    response = put(viewer, appearance(default_scale=90))
    assert response.status_code == 403 and response.json()["code"] == "forbidden"
    assert admin.get(f"{API}/settings/appearance").json()["default_scale"] == 100
    no_csrf = admin.request("PUT", f"{API}/settings/appearance", csrf=False, json=appearance())
    assert no_csrf.status_code == 403 and no_csrf.json()["code"] == "csrf_failed"


def test_user_settings_start_empty_and_persist_per_user(admin, viewer):
    empty = {"theme": None, "scale": None, "camera_layout": {"group_id": None, "columns": None}, "motion": None,
             "language": None, "density": None, "layout": None, "avatar": None}
    assert admin.get(f"{API}/me/settings").json() == empty
    chosen = {"theme": "amoled", "scale": 115, "camera_layout": {"group_id": None, "columns": 4}, "motion": None,
              "language": None, "density": None, "layout": None, "avatar": None}
    assert put_me(admin, theme="amoled", scale=115, camera_layout=chosen["camera_layout"]).json() == chosen
    assert admin.get(f"{API}/me/settings").json() == chosen
    assert viewer.get(f"{API}/me/settings").json() == empty                      # another user is untouched
    assert put_me(viewer, scale=90).status_code == 200
    assert viewer.get(f"{API}/me/settings").json()["scale"] == 90 and admin.get(f"{API}/me/settings").json()["scale"] == 115


def test_user_settings_survive_a_new_sign_in_and_a_restart(tmp_path, pki):
    config = make_config(tmp_path, pki)
    with running(config) as (_app, browser):
        assert browser.setup(config).status_code == 201
        assert put_me(browser, theme="light", scale=120).status_code == 200
    with running(config) as (_app, browser):
        assert browser.sign_in("owner").status_code == 200
        assert browser.get(f"{API}/me/settings").json()["theme"] == "light"
        assert browser.get(f"{API}/me/settings").json()["scale"] == 120


@pytest.mark.parametrize("change", [
    {"theme": "neon"}, {"scale": 80}, {"scale": 133}, {"camera_layout": {"group_id": None, "columns": 0}},
    {"camera_layout": {"group_id": None, "columns": 13}}, {"camera_layout": {"group_id": None}},
    {"camera_layout": {"group_id": "Bad Id", "columns": 2}}, {"surprise": 1},
])
def test_malformed_user_settings_are_a_400(admin, change):
    assert put_me(admin, **change).status_code == 400, change


def test_user_settings_need_a_known_palette_and_a_group_that_exists(admin):
    response = put_me(admin, theme="palette:missing")
    assert response.status_code == 422 and response.json()["code"] == "unknown_palette"
    assert put(admin, appearance(palettes=[palette()])).status_code == 200
    assert put_me(admin, theme="palette:harbour").status_code == 200
    group = put_me(admin, camera_layout={"group_id": "front", "columns": 2})
    assert group.status_code == 422 and group.json()["code"] == "unknown_group"


def test_a_locked_instance_refuses_a_theme_or_scale_but_not_the_layout(admin, viewer):
    assert put_me(viewer, theme="light", scale=95).status_code == 200
    assert put(admin, appearance(locked=True)).status_code == 200
    for change in ({"theme": "amoled"}, {"scale": 100}):
        refused = put_me(viewer, **change)
        assert refused.status_code == 403 and refused.json()["code"] == "appearance_locked", change
    ok = put_me(viewer, camera_layout={"group_id": None, "columns": 3})        # no theme or scale set
    assert ok.status_code == 200 and ok.json()["theme"] is None and ok.json()["scale"] is None
    assert viewer.get(f"{API}/me/settings").json()["camera_layout"]["columns"] == 3


def test_a_removed_palette_reads_as_an_unset_theme(admin):
    assert put(admin, appearance(palettes=[palette()])).status_code == 200
    assert put_me(admin, theme="palette:harbour").status_code == 200
    assert put(admin, appearance()).status_code == 200
    assert admin.get(f"{API}/me/settings").json()["theme"] is None


def test_deleting_a_user_deletes_their_settings(admin, viewer):
    assert put_me(viewer, scale=90).status_code == 200
    user = next(u for u in admin.get(f"{API}/users").json()["users"] if u["user_name"] == "viewer1")
    assert admin.delete(f"{API}/users/{user['id']}").status_code == 204
    with closing(sqlite3.connect(admin.config.data_dir / "hub.sqlite3")) as raw:
        assert raw.execute("SELECT COUNT(*) FROM user_settings").fetchone()[0] == 0


def test_the_stored_document_is_json_the_hub_wrote(admin):
    assert put(admin, appearance(palettes=[palette()])).status_code == 200
    with closing(sqlite3.connect(admin.config.data_dir / "hub.sqlite3")) as raw:
        value = raw.execute("SELECT value FROM settings WHERE key='appearance'").fetchone()[0]
    assert json.loads(value)["palettes"][0]["id"] == "harbour"


# -- animation switches ----------------------------------------------------------------------
def motion(**change) -> dict:
    return {"enabled": True, "categories": {"brand": True, "recording": True, "interface": True},
            "brand": {"glance": True, "blink": True, "pupil": True}, "users_may_change": True,
            "follow_system": {"brand": False, "recording": False, "interface": False}, "brand_pace": "normal", **change}


def without(document: dict, key: str) -> dict:
    return {k: v for k, v in document.items() if k != key}


def override(enabled=None, categories=None, brand=None, follow_system=None) -> dict:
    return {"enabled": enabled,
            "categories": {"brand": None, "recording": None, "interface": None, **(categories or {})},
            "brand": {"glance": None, "blink": None, "pupil": None, **(brand or {})},
            "follow_system": follow_system}


def test_a_document_stored_without_motion_reads_as_every_switch_on(admin):
    old = {"default_theme": "light", "default_scale": 100, "accent": None, "locked": False, "palettes": []}
    user_id = admin.get(f"{API}/me").json()["id"]
    with closing(sqlite3.connect(admin.config.data_dir / "hub.sqlite3")) as raw, raw:
        raw.execute("INSERT INTO settings(key, value) VALUES ('appearance', ?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (json.dumps(old),))
        raw.execute("INSERT INTO user_settings(user_id, value, updated_utc) VALUES (?,?,?)",
                    (user_id, json.dumps({"theme": None, "scale": 95,
                                          "camera_layout": {"group_id": None, "columns": None}}),
                     "2026-11-24T00:00:00Z"))
    body = admin.get(f"{API}/settings/appearance").json()
    assert body["default_theme"] == "light" and body["motion"] == motion()
    assert body["time_zone"] == "UTC" and body["capture"] == preferences.DEFAULT_CAPTURE
    mine = admin.get(f"{API}/me/settings").json()
    assert mine["scale"] == 95 and mine["motion"] is None


def test_an_admin_stores_the_motion_switches_and_an_omitted_motion_keeps_them(admin, viewer):
    chosen = motion(enabled=True, categories={"brand": False, "recording": True, "interface": False},
                    brand={"glance": True, "blink": False, "pupil": True}, users_may_change=False)
    response = put(admin, appearance(motion=chosen))
    assert response.status_code == 200, response.text
    assert response.json()["motion"] == chosen
    assert viewer.get(f"{API}/settings/appearance").json()["motion"] == chosen
    kept = put(admin, appearance(default_scale=110))                            # no motion in the body
    assert kept.status_code == 200 and kept.json()["motion"] == chosen
    with closing(sqlite3.connect(admin.config.data_dir / "hub.sqlite3")) as raw:
        value = json.loads(raw.execute("SELECT value FROM settings WHERE key='appearance'").fetchone()[0])
    assert value["motion"] == chosen


@pytest.mark.parametrize("bad", [
    None, "off", motion(enabled="yes"), motion(enabled=1), motion(users_may_change=None),
    motion(surprise=True), motion(categories={"brand": True, "recording": True}),
    motion(categories={"brand": True, "recording": True, "interface": True, "timeline": True}),
    motion(brand={"glance": True, "blink": True, "pupil": "no"}),
    motion(brand={"glance": True, "blink": True, "pupil": True, "wink": True}),
    motion(follow_system=None), motion(follow_system={"brand": True, "recording": False}),
    motion(follow_system={"brand": True, "recording": False, "interface": "yes"}),
])
def test_malformed_motion_switches_are_a_400(admin, bad):
    response = put(admin, appearance(motion=bad))
    assert response.status_code == 400 and response.json()["code"] == "invalid_request", bad
    assert admin.get(f"{API}/settings/appearance").json()["motion"] == motion()


def test_a_user_stores_motion_overrides_as_given(admin, viewer):
    assert put(admin, appearance(motion=motion(users_may_change=False))).status_code == 200
    mine = override(enabled=None, categories={"brand": False}, brand={"pupil": True})
    response = put_me(viewer, motion=mine)
    assert response.status_code == 200, response.text                         # stored even when users may not change
    assert response.json()["motion"] == mine
    assert viewer.get(f"{API}/me/settings").json()["motion"] == mine
    assert admin.get(f"{API}/me/settings").json()["motion"] is None             # another user is untouched
    kept = put_me(viewer, scale=90)                                             # no motion in the body
    assert kept.status_code == 200 and kept.json()["motion"] == mine
    cleared = put_me(viewer, motion=None)
    assert cleared.status_code == 200 and cleared.json()["motion"] is None


@pytest.mark.parametrize("bad", [
    "off", {"enabled": None}, override(enabled="no"), {**override(), "users_may_change": True},
    override(categories={"timeline": None}), override(brand={"wink": False}), override(brand={"blink": 0}),
    override(follow_system="yes"), override(follow_system=1),
])
def test_malformed_motion_overrides_are_a_400(admin, bad):
    response = put_me(admin, motion=bad)
    assert response.status_code == 400 and response.json()["code"] == "invalid_request", bad


@pytest.mark.parametrize("pace", ["calm", "normal", "lively"])
def test_an_admin_stores_each_brand_pace(admin, viewer, pace):
    response = put(admin, appearance(motion=motion(brand_pace=pace)))
    assert response.status_code == 200, response.text
    assert response.json()["motion"]["brand_pace"] == pace
    assert viewer.get(f"{API}/settings/appearance").json()["motion"]["brand_pace"] == pace


def test_brand_pace_is_normal_until_an_admin_sets_it(admin):
    assert admin.get(f"{API}/settings/appearance").json()["motion"]["brand_pace"] == "normal"


def test_a_write_without_brand_pace_keeps_the_stored_one(admin):
    assert put(admin, appearance(motion=motion(brand_pace="lively"))).status_code == 200
    response = put(admin, appearance(motion=without(motion(), "brand_pace")))
    assert response.status_code == 200, response.text
    assert response.json()["motion"]["brand_pace"] == "lively"
    kept = put(admin, appearance(default_scale=110))                            # no motion in the body
    assert kept.status_code == 200 and kept.json()["motion"]["brand_pace"] == "lively"
    with closing(sqlite3.connect(admin.config.data_dir / "hub.sqlite3")) as raw:
        value = json.loads(raw.execute("SELECT value FROM settings WHERE key='appearance'").fetchone()[0])
    assert value["motion"]["brand_pace"] == "lively"


def test_a_document_stored_without_brand_pace_reads_as_normal(admin):
    old = appearance(motion=without(motion(brand_pace="calm"), "brand_pace"))
    with closing(sqlite3.connect(admin.config.data_dir / "hub.sqlite3")) as raw, raw:
        raw.execute("INSERT INTO settings(key, value) VALUES ('appearance', ?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (json.dumps(old),))
    body = admin.get(f"{API}/settings/appearance").json()
    assert body["motion"]["brand_pace"] == "normal"
    assert body["motion"] == motion()


@pytest.mark.parametrize("bad", ["instant", "Lively", "", 1, None])
def test_an_unknown_brand_pace_is_refused_and_nothing_changes(admin, bad):
    assert put(admin, appearance(motion=motion(brand_pace="calm"))).status_code == 200
    response = put(admin, appearance(motion=motion(brand_pace=bad)))
    assert response.status_code == 400 and response.json()["code"] == "invalid_request", bad
    assert admin.get(f"{API}/settings/appearance").json()["motion"]["brand_pace"] == "calm"


# -- instance time zone and capture defaults -------------------------------------------------
def test_an_admin_stores_the_time_zone_and_capture_defaults_and_an_omitted_value_keeps_them(admin, viewer):
    capture = {"default_part_seconds": 600, "default_duration_seconds": 3600}
    response = put(admin, appearance(time_zone="America/Sao_Paulo", capture=capture))
    assert response.status_code == 200, response.text
    assert response.json()["time_zone"] == "America/Sao_Paulo" and response.json()["capture"] == capture
    seen = viewer.get(f"{API}/settings/appearance").json()                    # every signed-in user reads them
    assert seen["time_zone"] == "America/Sao_Paulo" and seen["capture"] == capture
    kept = put(admin, appearance(default_scale=110))                            # neither in the body
    assert kept.status_code == 200 and kept.json()["time_zone"] == "America/Sao_Paulo"
    assert kept.json()["capture"] == capture
    with closing(sqlite3.connect(admin.config.data_dir / "hub.sqlite3")) as raw:
        value = json.loads(raw.execute("SELECT value FROM settings WHERE key='appearance'").fetchone()[0])
    assert value["time_zone"] == "America/Sao_Paulo" and value["capture"] == capture


@pytest.mark.parametrize("zone", ["Mars/Olympus_Mons", "America/Nowhere", "Utc/Not"])
def test_a_time_zone_the_database_does_not_know_is_a_422_and_nothing_changes(admin, zone):
    response = put(admin, appearance(time_zone=zone))
    assert response.status_code == 422
    body = response.json()
    assert body["code"] == "invalid_settings" and body["violations"][0]["path"] == "time_zone"
    assert admin.get(f"{API}/settings/appearance").json()["time_zone"] == "UTC"


@pytest.mark.parametrize("zone", [None, "", "../etc/passwd", "/usr/share/zoneinfo/UTC", "Europe/Paris ", 3, "a" * 65])
def test_a_time_zone_that_is_not_a_zone_name_is_a_400(admin, zone):
    response = put(admin, appearance(time_zone=zone))
    assert response.status_code == 400 and response.json()["code"] == "invalid_request", zone
    assert admin.get(f"{API}/settings/appearance").json()["time_zone"] == "UTC"


@pytest.mark.parametrize("capture", [
    {"default_part_seconds": 299, "default_duration_seconds": 1800},
    {"default_part_seconds": 3601, "default_duration_seconds": 1800},
    {"default_part_seconds": 900, "default_duration_seconds": 4},
    {"default_part_seconds": 900, "default_duration_seconds": 28801},
    {"default_part_seconds": "900", "default_duration_seconds": 1800},
    {"default_part_seconds": 900},
    {"default_part_seconds": 900, "default_duration_seconds": 1800, "default_profile": "main"},
    None,
])
def test_capture_defaults_out_of_range_or_malformed_are_a_400(admin, capture):
    response = put(admin, appearance(capture=capture))
    assert response.status_code == 400 and response.json()["code"] == "invalid_request", capture
    assert admin.get(f"{API}/settings/appearance").json()["capture"] == preferences.DEFAULT_CAPTURE


def test_the_capture_bounds_themselves_are_accepted(admin):
    for capture in ({"default_part_seconds": 300, "default_duration_seconds": 5},
                    {"default_part_seconds": 3600, "default_duration_seconds": 28800}):
        response = put(admin, appearance(capture=capture))
        assert response.status_code == 200 and response.json()["capture"] == capture


def test_a_viewer_may_not_change_the_time_zone_or_capture_defaults(admin, viewer):
    response = put(viewer, appearance(time_zone="Europe/Berlin",
                                      capture={"default_part_seconds": 600, "default_duration_seconds": 60}))
    assert response.status_code == 403 and response.json()["code"] == "forbidden"
    body = admin.get(f"{API}/settings/appearance").json()
    assert body["time_zone"] == "UTC" and body["capture"] == preferences.DEFAULT_CAPTURE


def test_motion_stored_without_follow_system_reads_as_not_following(admin):
    stored = {k: v for k, v in motion().items() if k != "follow_system"}
    old = {"default_theme": "graphite", "default_scale": 100, "accent": None, "locked": False,
           "palettes": [], "motion": stored}
    user_id = admin.get(f"{API}/me").json()["id"]
    mine = {k: v for k, v in override(categories={"brand": False}).items() if k != "follow_system"}
    with closing(sqlite3.connect(admin.config.data_dir / "hub.sqlite3")) as raw, raw:
        raw.execute("INSERT INTO settings(key, value) VALUES ('appearance', ?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (json.dumps(old),))
        raw.execute("INSERT INTO user_settings(user_id, value, updated_utc) VALUES (?,?,?)",
                    (user_id, json.dumps({"theme": None, "scale": None,
                                          "camera_layout": {"group_id": None, "columns": None}, "motion": mine}),
                     "2026-12-02T00:00:00Z"))
    assert admin.get(f"{API}/settings/appearance").json()["motion"] == motion()
    assert admin.get(f"{API}/me/settings").json()["motion"] == override(categories={"brand": False})


def test_a_motion_write_without_follow_system_keeps_the_stored_one(admin, viewer):
    following = motion(follow_system={"brand": True, "recording": False, "interface": True})
    assert put(admin, appearance(motion=following)).status_code == 200
    older_client = {k: v for k, v in motion(enabled=False).items() if k != "follow_system"}
    response = put(admin, appearance(motion=older_client))
    assert response.status_code == 200, response.text
    assert response.json()["motion"] == {**following, "enabled": False}

    assert put_me(viewer, motion=override(follow_system=True)).status_code == 200
    older_override = {k: v for k, v in override(enabled=False).items() if k != "follow_system"}
    response = put_me(viewer, motion=older_override)
    assert response.status_code == 200, response.text
    assert response.json()["motion"] == override(enabled=False, follow_system=True)
    cleared = put_me(viewer, motion=override(follow_system=None))
    assert cleared.json()["motion"]["follow_system"] is None


def stored_document(browser, key: str, sql: str, *args):
    """Read the raw JSON the hub wrote for a stored row; `sql` selects the value column."""
    with closing(sqlite3.connect(browser.config.data_dir / "hub.sqlite3")) as raw:
        return json.loads(raw.execute(sql, args).fetchone()[0])


def test_language_starts_unset_for_the_instance_and_for_each_user(admin, viewer):
    assert admin.get(f"{API}/settings/appearance").json()["default_language"] is None
    assert admin.get(f"{API}/me/settings").json()["language"] is None
    assert viewer.get(f"{API}/me/settings").json()["language"] is None


def test_documents_stored_before_language_read_as_unset(admin):
    assert put(admin, appearance(default_language="pt-BR")).status_code == 200
    assert put_me(admin, language="pt-BR").status_code == 200
    with closing(sqlite3.connect(admin.config.data_dir / "hub.sqlite3")) as raw:
        appearance_doc = json.loads(raw.execute("SELECT value FROM settings WHERE key='appearance'").fetchone()[0])
        user_doc = json.loads(raw.execute("SELECT value FROM user_settings").fetchone()[0])
        del appearance_doc["default_language"], user_doc["language"]
        raw.execute("UPDATE settings SET value=? WHERE key='appearance'", (json.dumps(appearance_doc),))
        raw.execute("UPDATE user_settings SET value=?", (json.dumps(user_doc),))
        raw.commit()
    assert admin.get(f"{API}/settings/appearance").json()["default_language"] is None
    assert admin.get(f"{API}/me/settings").json()["language"] is None


def test_an_admin_stores_the_instance_language_and_an_omitted_value_keeps_it(admin, viewer):
    response = put(admin, appearance(default_language="pt-BR"))
    assert response.status_code == 200 and response.json()["default_language"] == "pt-BR"
    assert viewer.get(f"{API}/settings/appearance").json()["default_language"] == "pt-BR"
    kept = put(admin, appearance(default_scale=110))                               # language not in the body
    assert kept.status_code == 200 and kept.json()["default_language"] == "pt-BR"
    assert stored_document(admin, "appearance", "SELECT value FROM settings WHERE key='appearance'")["default_language"] == "pt-BR"
    cleared = put(admin, appearance(default_language=None))
    assert cleared.status_code == 200 and cleared.json()["default_language"] is None


def test_a_user_stores_a_language_and_an_omitted_language_keeps_it(admin, viewer):
    response = put_me(admin, language="pt-BR")
    assert response.status_code == 200 and response.json()["language"] == "pt-BR"
    assert admin.get(f"{API}/me/settings").json()["language"] == "pt-BR"
    assert viewer.get(f"{API}/me/settings").json()["language"] is None           # another user is untouched
    assert put_me(admin, scale=95).status_code == 200                            # language not in the body
    assert admin.get(f"{API}/me/settings").json()["language"] == "pt-BR"
    assert put_me(admin, language=None).json()["language"] is None              # null follows the instance


def test_a_user_language_does_not_change_the_instance_language(admin, viewer):
    assert put(admin, appearance(default_language="en")).status_code == 200
    assert put_me(viewer, language="pt-BR").status_code == 200
    assert admin.get(f"{API}/settings/appearance").json()["default_language"] == "en"


@pytest.mark.parametrize("language", ["fr", "pt", "pt-br", "en-US", "", 1, True])
def test_a_language_outside_the_list_is_a_400_and_nothing_changes(admin, language):
    response = put_me(admin, language=language)
    assert response.status_code == 400 and response.json()["code"] == "invalid_request", language
    assert admin.get(f"{API}/me/settings").json()["language"] is None
    instance = put(admin, appearance(default_language=language))
    assert instance.status_code == 400 and instance.json()["code"] == "invalid_request", language
    assert admin.get(f"{API}/settings/appearance").json()["default_language"] is None


def test_the_instance_density_starts_comfortable_and_an_omitted_value_keeps_it(admin, viewer):
    assert admin.get(f"{API}/settings/appearance").json()["default_density"] == "comfortable"
    assert viewer.get(f"{API}/settings/appearance").json()["default_density"] == "comfortable"
    assert put(admin, appearance(default_density="compact")).json()["default_density"] == "compact"
    assert put(admin, appearance(default_scale=110)).json()["default_density"] == "compact"   # not in the body
    assert stored_document(admin, "appearance", "SELECT value FROM settings WHERE key='appearance'")["default_density"] == "compact"
    assert put(admin, appearance(default_density="comfortable")).json()["default_density"] == "comfortable"


def test_a_user_density_is_null_until_chosen_and_an_omitted_density_keeps_it(admin, viewer):
    assert admin.get(f"{API}/me/settings").json()["density"] is None
    assert put_me(admin, density="compact").json()["density"] == "compact"
    assert put_me(admin, scale=95).json()["density"] == "compact"                 # density not in the body
    assert viewer.get(f"{API}/me/settings").json()["density"] is None             # another user is untouched
    assert put_me(admin, density=None).json()["density"] is None                  # null follows the instance


@pytest.mark.parametrize("density", ["cozy", "Compact", "", 1, True])
def test_a_density_outside_the_list_is_a_400_and_nothing_changes(admin, density):
    response = put_me(admin, density=density)
    assert response.status_code == 400 and response.json()["code"] == "invalid_request", density
    assert admin.get(f"{API}/me/settings").json()["density"] is None
    instance = put(admin, appearance(default_density=density))
    assert instance.status_code == 400 and instance.json()["code"] == "invalid_request", density
    assert admin.get(f"{API}/settings/appearance").json()["default_density"] == "comfortable"


def test_a_locked_instance_refuses_a_user_density_and_keeps_the_stored_one(admin, viewer):
    assert put_me(viewer, density="compact").status_code == 200
    assert put(admin, appearance(locked=True, default_density="compact")).status_code == 200
    refused = put_me(viewer, density="comfortable")
    assert refused.status_code == 403 and refused.json()["code"] == "appearance_locked"
    assert put_me(viewer, camera_layout={"group_id": None, "columns": 2}).status_code == 200  # layout still works
    assert viewer.get(f"{API}/me/settings").json()["density"] == "compact"        # stored value kept, not applied
    assert viewer.get(f"{API}/settings/appearance").json()["default_density"] == "compact"


def test_documents_stored_before_density_read_as_comfortable_and_null(admin, viewer):
    assert put(admin, appearance(default_density="compact")).status_code == 200
    assert put_me(viewer, density="compact").status_code == 200
    with closing(sqlite3.connect(admin.config.data_dir / "hub.sqlite3")) as raw:
        appearance_doc = json.loads(raw.execute("SELECT value FROM settings WHERE key='appearance'").fetchone()[0])
        user_doc = json.loads(raw.execute("SELECT value FROM user_settings").fetchone()[0])
        del appearance_doc["default_density"], user_doc["density"]
        raw.execute("UPDATE settings SET value=? WHERE key='appearance'", (json.dumps(appearance_doc),))
        raw.execute("UPDATE user_settings SET value=?", (json.dumps(user_doc),))
        raw.commit()
    assert admin.get(f"{API}/settings/appearance").json()["default_density"] == "comfortable"
    assert viewer.get(f"{API}/me/settings").json()["density"] is None
    assert put_me(viewer, scale=100).status_code == 200                           # an old row still saves


def test_the_instance_layout_starts_classic_and_an_omitted_value_keeps_it(admin, viewer):
    assert admin.get(f"{API}/settings/appearance").json()["default_layout"] == "classic"
    assert viewer.get(f"{API}/settings/appearance").json()["default_layout"] == "classic"
    assert put(admin, appearance(default_layout="wall")).json()["default_layout"] == "wall"
    assert put(admin, appearance(default_scale=110)).json()["default_layout"] == "wall"   # not in the body
    assert stored_document(admin, "appearance", "SELECT value FROM settings WHERE key='appearance'")["default_layout"] == "wall"
    assert put(admin, appearance(default_layout="workspace")).json()["default_layout"] == "workspace"


def test_a_user_layout_is_null_until_chosen_and_an_omitted_layout_keeps_it(admin, viewer):
    assert admin.get(f"{API}/me/settings").json()["layout"] is None
    assert put_me(admin, layout="workspace").json()["layout"] == "workspace"
    assert put_me(admin, scale=95).json()["layout"] == "workspace"                  # layout not in the body
    assert viewer.get(f"{API}/me/settings").json()["layout"] is None                # another user is untouched
    assert put_me(admin, layout=None).json()["layout"] is None                      # null follows the instance


@pytest.mark.parametrize("layout", ["Wall", "grid", "", 1, True])
def test_a_layout_outside_the_list_is_a_400_and_nothing_changes(admin, layout):
    response = put_me(admin, layout=layout)
    assert response.status_code == 400 and response.json()["code"] == "invalid_request", layout
    assert admin.get(f"{API}/me/settings").json()["layout"] is None
    instance = put(admin, appearance(default_layout=layout))
    assert instance.status_code == 400 and instance.json()["code"] == "invalid_request", layout
    assert admin.get(f"{API}/settings/appearance").json()["default_layout"] == "classic"


def test_a_locked_instance_refuses_a_user_layout_and_keeps_the_stored_one(admin, viewer):
    assert put_me(viewer, layout="wall").status_code == 200
    assert put(admin, appearance(locked=True, default_layout="workspace")).status_code == 200
    refused = put_me(viewer, layout="classic")
    assert refused.status_code == 403 and refused.json()["code"] == "appearance_locked"
    assert put_me(viewer, camera_layout={"group_id": None, "columns": 2}).status_code == 200  # camera grid is never locked
    assert viewer.get(f"{API}/me/settings").json()["layout"] == "wall"             # stored value kept, not applied
    assert viewer.get(f"{API}/settings/appearance").json()["default_layout"] == "workspace"
    assert put_me(viewer, layout=None).status_code == 200                           # null follows the instance, so it is not refused
    assert viewer.get(f"{API}/me/settings").json()["layout"] is None


def test_documents_stored_before_layout_read_as_classic_and_null(admin, viewer):
    assert put(admin, appearance(default_layout="wall")).status_code == 200
    assert put_me(viewer, layout="wall").status_code == 200
    with closing(sqlite3.connect(admin.config.data_dir / "hub.sqlite3")) as raw:
        appearance_doc = json.loads(raw.execute("SELECT value FROM settings WHERE key='appearance'").fetchone()[0])
        user_doc = json.loads(raw.execute("SELECT value FROM user_settings").fetchone()[0])
        del appearance_doc["default_layout"], user_doc["layout"]
        raw.execute("UPDATE settings SET value=? WHERE key='appearance'", (json.dumps(appearance_doc),))
        raw.execute("UPDATE user_settings SET value=?", (json.dumps(user_doc),))
        raw.commit()
    assert admin.get(f"{API}/settings/appearance").json()["default_layout"] == "classic"
    assert viewer.get(f"{API}/me/settings").json()["layout"] is None
    assert put_me(viewer, scale=100).status_code == 200                             # an old row still saves

