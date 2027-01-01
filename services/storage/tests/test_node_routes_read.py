"""Health, cameras, coverage and changes routes, and the state database behind changes."""

from __future__ import annotations

import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from harness.node import NodeFixture, sidecar  # noqa: E402
from picket_storage import node_routes  # noqa: E402
from picket_storage.ids import uuid7  # noqa: E402
from picket_storage.state import CursorExpired, StateDb  # noqa: E402

D = "2026-11-13T"


def at(minute: int, second: int = 0, hour: int = 12) -> str:
    return f"{D}{hour:02d}:{minute:02d}:{second:02d}.000Z"


class Fixture(unittest.TestCase):
    def setUp(self) -> None:
        self.node = NodeFixture(self)
        self.index = self.node.service.index

    def add(self, start: str, end: str, **kwargs) -> str:
        item = sidecar("cam01", uuid7(), start, end, **kwargs)
        self.index.add_sidecar(item)
        return item["segment_id"]


class Health(Fixture):
    def test_health_matches_the_schema_and_uses_the_service_status(self) -> None:
        self.add(at(0), at(5))
        status, _r, body = self.node.call("GET", "/v1/health", "hub")
        self.assertEqual(status, 200)
        self.assertEqual(set(body), {"role", "instance_id", "version", "ready", "recorders", "reserve", "open_alerts"})
        self.assertEqual(body["role"], "storage")
        self.assertEqual(body["instance_id"], self.node.config.instance_id)
        self.assertTrue(body["ready"])
        # no recorder thread runs in this fixture, so the state says so
        self.assertEqual(body["recorders"], [{"camera_id": "cam01", "state": "stopped", "last_segment_utc": at(5)}])
        self.assertEqual(body["reserve"]["reserve_bytes"], 0)
        self.assertGreater(body["reserve"]["free_bytes"], 0)
        self.assertEqual(body["open_alerts"], 0)

    def test_health_reports_open_alerts_and_a_running_recorder(self) -> None:
        service = self.node.service
        service.recorders["cam01"] = object()
        self.assertEqual(self.node.call("GET", "/v1/health", "vision")[2]["recorders"][0]["state"], "recording")
        service.alert_state.data["open"]["recorder-stopped:cam01"] = {"since": at(0)}
        body = self.node.call("GET", "/v1/health", "vision")[2]
        self.assertEqual(body["recorders"][0]["state"], "unreachable")
        self.assertEqual(body["open_alerts"], 1)

    def test_health_is_not_ready_while_the_service_stops(self) -> None:
        self.node.service.stop.set()
        self.assertFalse(self.node.call("GET", "/v1/health", "hub")[2]["ready"])


class Cameras(Fixture):
    def test_cameras_list_names_and_never_addresses_or_credentials(self) -> None:
        status, response, body = self.node.call("GET", "/v1/cameras", "hub")
        self.assertEqual(status, 200)
        self.assertEqual(body, {"cameras": [{"id": "cam01", "name": "Front door", "profile": "sub", "vendor": "acme",
                                             "ptz_profile": "standard",
                                             "managed": False, "credential_set": False,
                                             "capabilities": {"ptz": False, "zoom": False, "presets": False}}]})
        raw = str(body)
        for secret in ("192.0.2.21", "onvif", "camera-cam01"):
            self.assertNotIn(secret, raw)


class Coverage(Fixture):
    def query(self, start=at(0), end=at(59), camera="cam01", client="hub", extra=""):
        return self.node.call("GET", f"/v1/coverage?camera={camera}&from={start}&to={end}{extra}", client)

    def test_recorded_gap_uncertain_and_fallback_intervals(self) -> None:
        first = self.add(at(0), at(5))
        second = self.add(at(5), at(10))
        third = self.add(at(20), at(25))
        fallback = self.add(at(25), at(30), origin="fallback", node="vision-01")
        damaged = self.add(at(30), at(35))
        with self.index.lock, self.index.db:
            self.index.db.execute("UPDATE segments SET integrity='corrupt' WHERE segment_id=?", (damaged,))
        status, _r, body = self.query()
        self.assertEqual(status, 200)
        self.assertEqual(body["camera_id"], "cam01")
        self.assertIsNone(body["next_cursor"])
        self.assertEqual(body["intervals"], [
            {"start_utc": at(0), "end_utc": at(10), "state": "recorded", "media_ids": [first, second],
             "segments": [{"media_id": first, "start_utc": at(0), "duration_ms": 1000, "audio_complete": False},
                          {"media_id": second, "start_utc": at(5), "duration_ms": 1000, "audio_complete": False}]},
            {"start_utc": at(10), "end_utc": at(20), "state": "gap"},
            {"start_utc": at(20), "end_utc": at(25), "state": "recorded", "media_ids": [third],
             "segments": [{"media_id": third, "start_utc": at(20), "duration_ms": 1000, "audio_complete": False}]},
            {"start_utc": at(25), "end_utc": at(30), "state": "recorded", "media_ids": [fallback],
             "segments": [{"media_id": fallback, "start_utc": at(25), "duration_ms": 1000, "audio_complete": False}],
             "origin": "fallback", "source_node_id": "vision-01"},
            {"start_utc": at(30), "end_utc": at(35), "state": "uncertain", "media_ids": [damaged]},
        ])

    def test_primary_coverage_hides_full_fallback_overlap_and_clips_partial_overlap(self) -> None:
        primary_full = self.add(at(0), at(10))
        fallback_full = self.add(at(2), at(8), origin="fallback", node="vision-01")
        primary_partial = self.add(at(20), at(25))
        fallback_partial = self.add(at(23), at(30), origin="fallback", node="vision-01")
        fallback_gap = self.add(at(40), at(45), origin="fallback", node="vision-01")

        rows = self.index.segments_of("cam01")
        self.assertNotIn(fallback_full, [row[0] for row in rows])
        self.assertEqual([(row[0], row[2], row[3]) for row in rows if row[0] == fallback_partial],
                         [(fallback_partial, at(25), at(30))])
        self.assertIn(fallback_gap, [row[0] for row in rows])

        body = self.query(start=at(0), end=at(50))[2]
        recorded = [item for item in body["intervals"] if item["state"] == "recorded"]
        self.assertEqual([(item["start_utc"], item["end_utc"]) for item in recorded],
                         [(at(0), at(10)), (at(20), at(25)), (at(25), at(30)), (at(40), at(45))])
        self.assertEqual(recorded[0]["media_ids"], [primary_full])
        self.assertEqual(recorded[1]["media_ids"], [primary_partial])
        self.assertEqual(recorded[2]["media_ids"], [fallback_partial])
        self.assertEqual(recorded[2]["origin"], "fallback")

    def add_timed(self, start: str, end: str, duration_ms: int) -> str:
        """A segment whose indexed length is not its wall-clock span (the node's own probe says how long it is)."""
        item = sidecar("cam01", uuid7(), start, end)
        item["duration_ms"] = duration_ms
        self.index.add_sidecar(item)
        return item["segment_id"]

    def test_neighbours_outside_the_window_stay_out_of_the_answer(self) -> None:
        before = self.add_timed(at(55, hour=11), at(0), 300_000)
        first = self.add_timed(at(0), at(5), 300_000)
        second = self.add_timed(at(5), at(10), 300_000)
        after = self.add_timed(at(10), at(15), 300_000)
        body = self.query(start=at(2), end=at(8))[2]
        self.assertEqual(body["intervals"], [{
            "start_utc": at(2), "end_utc": at(8), "state": "recorded", "media_ids": [first, second],
            "segments": [{"media_id": first, "start_utc": at(0), "duration_ms": 300_000, "audio_complete": False},
                         {"media_id": second, "start_utc": at(5), "duration_ms": 300_000, "audio_complete": False}]}])
        self.assertNotIn(before, str(body))
        self.assertNotIn(after, str(body))

    def test_a_window_between_neighbours_lists_no_recorded_interval(self) -> None:
        self.add_timed(at(55, hour=11), at(0), 300_000)
        self.add_timed(at(10), at(15), 300_000)
        body = self.query(start=at(2), end=at(8))[2]
        self.assertEqual(body["intervals"], [{"start_utc": at(2), "end_utc": at(8), "state": "gap"}])

    def test_a_window_inside_a_hole_shorter_than_the_tolerance_lists_no_recorded_interval(self) -> None:
        # The neighbours touch within the 2 s tolerance, so the hole is not a gap, but no media lies in the window:
        # the run that joins them must not be listed as recorded.
        self.add_timed(f"{D}12:00:00.000Z", f"{D}12:00:10.000Z", 10_000)
        self.add_timed(f"{D}12:00:11.000Z", f"{D}12:00:20.000Z", 9_000)
        body = self.query(start=f"{D}12:00:10.200Z", end=f"{D}12:00:10.800Z")[2]
        self.assertEqual(body["intervals"], [])

    def test_a_short_last_segment_keeps_its_own_start_and_length(self) -> None:
        self.add_timed(at(0), at(5), 300_000)
        second = self.add_timed(at(5), at(10), 300_000)
        last = self.add_timed(at(10), at(10, 1), 1_000)
        body = self.query(start=at(9, 30), end=at(10, 30))[2]
        self.assertEqual(body["intervals"], [{
            "start_utc": at(9, 30), "end_utc": at(10, 1), "state": "recorded", "media_ids": [second, last],
            "segments": [{"media_id": second, "start_utc": at(5), "duration_ms": 300_000, "audio_complete": False},
                         {"media_id": last, "start_utc": at(10), "duration_ms": 1_000, "audio_complete": False}]}])

    def test_the_window_clips_intervals_and_a_gap_across_its_edge_is_reported(self) -> None:
        self.add(at(0), at(5))
        self.add(at(20), at(25))
        body = self.query(start=at(2), end=at(22))[2]
        self.assertEqual([(i["start_utc"], i["end_utc"], i["state"]) for i in body["intervals"]], [
            (at(2), at(5), "recorded"), (at(5), at(20), "gap"), (at(20), at(22), "recorded")])
        body = self.query(start=at(7), end=at(12))[2]
        self.assertEqual([(i["start_utc"], i["end_utc"], i["state"]) for i in body["intervals"]],
                         [(at(7), at(12), "gap")])

    def test_pages_of_500_continue_by_cursor_without_gaps_or_repeats(self) -> None:
        base = datetime(2026, 11, 13, 0, 0, tzinfo=timezone.utc)
        for number in range(600):   # a minute of footage, then a minute of silence: 1199 items
            start = base + timedelta(minutes=2 * number)
            self.index.add_sidecar(sidecar("cam01", uuid7(), start.strftime("%Y-%m-%dT%H:%M:%S.000Z"),
                                           (start + timedelta(minutes=1)).strftime("%Y-%m-%dT%H:%M:%S.000Z")))
        start, end = "2026-11-13T00:00:00.000Z", "2026-11-14T00:00:00.000Z"
        seen, cursor, pages = [], None, 0
        while True:
            extra = f"&cursor={cursor}" if cursor else ""
            status, _r, body = self.query(start, end, extra=extra)
            self.assertEqual(status, 200)
            self.assertLessEqual(len(body["intervals"]), 500)
            seen += body["intervals"]
            pages += 1
            cursor = body["next_cursor"]
            if cursor is None:
                break
        self.assertEqual(pages, 3)
        self.assertEqual(len(seen), 1199)
        self.assertEqual(seen, sorted(seen, key=lambda i: (i["start_utc"], i["end_utc"])))
        self.assertEqual(len({i["start_utc"] for i in seen}), 1199)

    def test_an_expired_cursor_is_gone_and_a_foreign_one_is_refused(self) -> None:
        for number in range(300):
            start = datetime(2026, 11, 13, 0, 0, tzinfo=timezone.utc) + timedelta(minutes=2 * number)
            self.index.add_sidecar(sidecar("cam01", uuid7(), start.strftime("%Y-%m-%dT%H:%M:%S.000Z"),
                                           (start + timedelta(minutes=1)).strftime("%Y-%m-%dT%H:%M:%S.000Z")))
        start, end = "2026-11-13T00:00:00.000Z", "2026-11-14T00:00:00.000Z"
        cursor = self.query(start, end)[2]["next_cursor"]
        self.assertIsNotNone(cursor)
        status, _r, body = self.query(start, end, extra=f"&cursor={cursor}x")
        self.assertEqual((status, body["code"]), (400, "invalid_cursor"))
        status, _r, body = self.query(start, "2026-11-13T12:00:00.000Z", extra=f"&cursor={cursor}")
        self.assertEqual((status, body["code"]), (400, "invalid_cursor"))
        original = node_routes.COVERAGE_CURSOR_TTL_SECONDS
        self.addCleanup(setattr, node_routes, "COVERAGE_CURSOR_TTL_SECONDS", original)
        node_routes.COVERAGE_CURSOR_TTL_SECONDS = -1
        status, _r, body = self.query(start, end, extra=f"&cursor={cursor}")
        self.assertEqual((status, body["code"]), (410, "cursor_expired"))

    def test_bad_queries_have_distinct_errors(self) -> None:
        cases = [
            ({"camera": "nope"}, 404, "not_found"),
            ({"camera": "Bad_Id"}, 400, "invalid_identifier"),
            ({"start": "2026-11-13T12:00:00+01:00"}, 400, "invalid_timestamp"),
            ({"start": at(30), "end": at(10)}, 400, "invalid_window"),
            ({"start": "2026-10-01T00:00:00Z", "end": "2026-11-13T00:00:00Z"}, 400, "window_too_large"),
        ]
        for arguments, status, code in cases:
            with self.subTest(code=code):
                got, _r, body = self.query(**arguments)
                self.assertEqual((got, body["code"]), (status, code))
        self.assertEqual(self.node.call("GET", "/v1/coverage?from=2026-11-13T00:00:00Z", "hub")[2]["code"],
                         "missing_parameter")

    def test_an_overlong_cursor_is_refused_before_it_is_decoded(self) -> None:
        def never(*_args):
            raise AssertionError("decoded an overlong cursor")

        real = node_routes._decode_cursor
        node_routes._decode_cursor = never
        self.addCleanup(setattr, node_routes, "_decode_cursor", real)
        status, _r, body = self.query(extra="&cursor=" + "A" * 600)
        self.assertEqual((status, body["code"]), (400, "invalid_cursor"))

    def test_a_31_day_window_is_the_largest_allowed(self) -> None:
        self.assertEqual(self.query("2026-10-01T00:00:00Z", "2026-11-01T00:00:00Z")[0], 200)

    def test_only_the_hub_may_read_coverage(self) -> None:
        self.assertEqual(self.query(client="vision")[0], 401)


class Changes(Fixture):
    def test_changes_page_by_cursor_and_include_deletions(self) -> None:
        ids = [self.add(at(m), at(m + 1)) for m in range(0, 10, 2)]
        status, _r, first = self.node.call("GET", "/v1/changes?limit=2", "hub")
        self.assertEqual(status, 200)
        self.assertEqual([c["media_id"] for c in first["changes"]], ids[:2])
        self.assertEqual(first["changes"][0]["action"], "published")
        self.assertEqual(first["changes"][0]["kind"], "continuous")
        self.assertEqual(first["changes"][0]["camera_id"], "cam01")
        self.assertEqual(first["next_cursor"], first["changes"][-1]["cursor"])
        rest = self.node.call("GET", f"/v1/changes?cursor={first['next_cursor']}&limit=500", "hub")[2]
        self.assertEqual([c["media_id"] for c in rest["changes"]], ids[2:])
        self.index.forget(ids[0])
        later = self.node.call("GET", f"/v1/changes?cursor={rest['next_cursor']}", "hub")[2]
        self.assertEqual([(c["action"], c["media_id"]) for c in later["changes"]], [("deleted", ids[0])])
        again = self.node.call("GET", f"/v1/changes?cursor={later['next_cursor']}", "hub")[2]
        self.assertEqual(again["changes"], [])
        self.assertEqual(again["next_cursor"], later["next_cursor"])

    def test_an_empty_journal_hands_out_a_cursor_that_later_changes_follow(self) -> None:
        body = self.node.call("GET", "/v1/changes", "hub")[2]
        self.assertEqual(body["changes"], [])
        segment = self.add(at(0), at(5))
        later = self.node.call("GET", f"/v1/changes?cursor={body['next_cursor']}", "hub")[2]
        self.assertEqual([c["media_id"] for c in later["changes"]], [segment])

    def test_a_clip_is_reported_under_its_clip_id(self) -> None:
        clip_id = "11111111-2222-4333-8444-555555555555"
        item = sidecar("cam01", uuid7(), at(0), at(1), kind="clip")
        item["relative_path"] = f"clips/cam01/2026/11/13/{clip_id}.mp4"
        self.index.add_sidecar(item)
        change = self.node.call("GET", "/v1/changes", "hub")[2]["changes"][0]
        self.assertEqual((change["kind"], change["media_id"]), ("clip", clip_id))

    def test_a_cursor_from_another_journal_or_pruned_history_is_gone(self) -> None:
        self.add(at(0), at(5))
        epoch, _, number = self.node.state.cursor_for(1).partition("-")
        status, _r, body = self.node.call("GET", "/v1/changes?cursor=deadbeef-1", "hub")
        self.assertEqual((status, body["code"]), (410, "cursor_expired"))
        self.assertEqual(self.node.call("GET", "/v1/changes?cursor=garbage", "hub")[2]["code"], "invalid_cursor")
        self.assertEqual(self.node.call("GET", f"/v1/changes?cursor={epoch}-99", "hub")[0], 410)
        self.assertEqual(self.node.call("GET", "/v1/changes?limit=0", "hub")[2]["code"], "invalid_limit")
        self.assertEqual(self.node.call("GET", "/v1/changes", "vision")[0], 401)


class JournalState(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "state.sqlite3"

    def test_reconcile_adds_what_the_index_gained_or_lost_while_the_node_was_down(self) -> None:
        state = StateDb(self.path)
        self.addCleanup(state.close)
        self.assertEqual(state.reconcile([("a", "cam01", "continuous"), ("b", "cam01", "continuous")]), 2)
        self.assertEqual(state.reconcile([("b", "cam01", "continuous"), ("c", "cam01", "clip")]), 2)
        changes, _cursor = state.changes_after(None, 100)
        self.assertEqual([(c["action"], c["media_id"]) for c in changes],
                         [("published", "a"), ("published", "b"), ("published", "c"), ("deleted", "a")])
        self.assertEqual(state.reconcile([("b", "cam01", "continuous"), ("c", "cam01", "clip")]), 0)

    def test_old_receipts_are_pruned_and_a_running_upload_keeps_its_row(self) -> None:
        state = StateDb(self.path)
        self.addCleanup(state.close)
        for media_id in ("old-done", "old-busy", "recent"):
            self.assertEqual(state.begin(media_id=media_id, kind="clip", camera_id="cam01", sha256="a" * 64,
                                         byte_length=1, relative_path="clips/x", source_node="vision-01").outcome, "new")
        state.complete("old-done", {"ok": True})
        state.complete("recent", {"ok": True})
        later = datetime.now(timezone.utc) + timedelta(days=31)
        with state.lock, state.db:
            state.db.execute("UPDATE receipts SET created_utc=? WHERE media_id='recent'",
                             ("2999-01-01T00:00:00.000Z",))
        self.assertEqual(state.prune_receipts(later), 1, "old-busy is still in flight")
        self.assertIsNone(state.get("old-done"))
        self.assertIsNotNone(state.get("old-busy"))
        self.assertIsNotNone(state.get("recent"))

    def test_the_journal_and_its_cursor_survive_a_restart(self) -> None:
        state = StateDb(self.path)
        state.record("published", "a", "cam01", "continuous")
        _changes, cursor = state.changes_after(None, 100)
        state.close()
        reopened = StateDb(self.path)
        self.addCleanup(reopened.close)
        reopened.record("published", "b", "cam01", "continuous")
        changes, _next = reopened.changes_after(cursor, 100)
        self.assertEqual([c["media_id"] for c in changes], ["b"])

    def test_pruned_history_expires_old_cursors_only(self) -> None:
        state = StateDb(self.path, journal_limit=3)
        self.addCleanup(state.close)
        state.record("published", "a", "cam01", "continuous")
        _c, early = state.changes_after(None, 100)
        for name in "bcdef":
            state.record("published", name, "cam01", "continuous")
        with self.assertRaises(CursorExpired):
            state.changes_after(early, 100)
        recent = state.cursor_for(state.head() - 1)
        changes, _next = state.changes_after(recent, 100)
        self.assertEqual([c["media_id"] for c in changes], ["f"])


if __name__ == "__main__":
    unittest.main()
