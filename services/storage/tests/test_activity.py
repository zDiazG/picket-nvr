"""``POST /v1/activity`` over real TLS, with the bodies the vision node's outbox sends."""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from harness.node import NodeFixture  # noqa: E402
from watchpost_storage import activity  # noqa: E402
from watchpost_storage.ids import uuid7  # noqa: E402
from watchpost_storage.state import StateDb  # noqa: E402

T0 = "2026-11-13T12:00:00.000Z"
T1 = "2026-11-13T12:00:20.000Z"
T2 = "2026-11-13T12:01:00.000Z"


def window(window_id: str, revision: int = 1, kind: str = "motion", start: str = T0, end: str | None = T1, **extra):
    return {"window_id": window_id, "revision": revision, "kind": kind, "start_utc": start, "end_utc": end, **extra}


def report(windows: list[dict], camera: str = "cam01", report_id: str | None = None) -> bytes:
    return json.dumps({"report_id": report_id or uuid7(), "camera_id": camera, "windows": windows}).encode()


class Fixture(unittest.TestCase):
    def setUp(self) -> None:
        self.node = NodeFixture(self, extra_routes=activity.register_activity_routes)

    def post(self, body: bytes, client: str = "vision"):
        return self.node.call("POST", "/v1/activity", client, body=body,
                              headers={"Content-Type": "application/json", "Content-Length": str(len(body))})

    def stored(self) -> dict[str, tuple]:
        with self.node.state.lock:
            return {row[0]: row[1:] for row in self.node.state.db.execute(
                "SELECT window_id, revision, kind, start_utc, end_utc, label, event_id FROM activity")}


class Reports(Fixture):
    def test_a_new_report_is_applied_and_stored_in_the_state_database(self) -> None:
        a, b = uuid7(), uuid7()
        event = uuid7()
        body = report([window(a), window(b, kind="object", label="person", event_id=event, end=None)])
        status, _r, receipt = self.post(body)
        self.assertEqual(status, 200)
        self.assertEqual(receipt, {"report_id": json.loads(body)["report_id"], "applied": 2, "ignored": 0})
        self.assertEqual(self.stored(), {a: (1, "motion", T0, T1, None, None),
                                         b: (1, "object", T0, None, "person", event)})

    def test_a_higher_revision_replaces_and_an_equal_or_lower_one_is_ignored(self) -> None:
        a = uuid7()
        self.post(report([window(a, 1, end=None)]))
        status, _r, receipt = self.post(report([window(a, 2, end=T1)]))
        self.assertEqual((status, receipt["applied"], receipt["ignored"]), (200, 1, 0))
        for revision in (2, 1):
            receipt = self.post(report([window(a, revision, end=T2)]))[2]
            self.assertEqual((receipt["applied"], receipt["ignored"]), (0, 1))
        self.assertEqual(self.stored()[a][:4], (2, "motion", T0, T1))

    def test_windows_arrive_in_any_order_and_the_highest_revision_wins(self) -> None:
        a = uuid7()
        self.post(report([window(a, 3, end=T2), window(a, 1, end=None), window(a, 2, end=T1)]))
        self.assertEqual(self.stored()[a][0], 3)

    def test_a_repeated_report_id_returns_the_prior_outcome_and_changes_nothing(self) -> None:
        a = uuid7()
        first = report([window(a)], report_id=uuid7())
        again = json.loads(first)
        self.post(first)
        again["windows"] = [window(a, 9, end=T2)]
        status, _r, receipt = self.post(json.dumps(again).encode())
        self.assertEqual((status, receipt["applied"], receipt["ignored"]), (200, 1, 0))
        self.assertEqual(self.stored()[a][0], 1)

    def test_the_state_survives_a_restart(self) -> None:
        a = uuid7()
        self.post(report([window(a)]))
        path = self.node.state.path
        reopened = StateDb(path)
        self.addCleanup(reopened.close)
        self.assertEqual([w["window_id"] for w in reopened.activity("cam01", T0, T2)], [a])

    def test_an_unknown_camera_is_404_unknown_camera_and_stores_nothing(self) -> None:
        status, _r, body = self.post(report([window(uuid7())], camera="cam99"))
        self.assertEqual((status, body["code"]), (404, "unknown_camera"))
        self.assertEqual(self.stored(), {})

    def test_only_the_vision_role_may_call(self) -> None:
        for client in ("hub",):
            status, _r, body = self.post(report([window(uuid7())]), client=client)
            self.assertEqual((status, body["code"]), (403, "forbidden"))
        self.assertEqual(self.node.call("POST", "/v1/activity", None, body=b"{}")[0], 401)
        self.assertEqual(self.stored(), {})

    def test_a_window_id_of_another_camera_is_refused_whole(self) -> None:
        a, b = uuid7(), uuid7()
        with self.node.state.lock, self.node.state.db:
            self.node.state.db.execute(
                "INSERT INTO activity (window_id, camera_id, kind, revision, start_utc, end_utc, updated_utc) "
                "VALUES (?, 'cam02', 'motion', 1, ?, ?, ?)", (a, T0, T1, T1))
        status, _r, body = self.post(report([window(b), window(a, 5)]))
        self.assertEqual((status, body["code"]), (400, "window_conflict"))
        self.assertNotIn(b, self.stored())

    def test_invalid_reports_are_400_and_write_nothing(self) -> None:
        good = window(uuid7())
        cases = {
            "not json": b"{",
            "no windows": report([]),
            "too many": report([window(uuid7()) for _ in range(501)]),
            "extra key": json.dumps({"report_id": uuid7(), "camera_id": "cam01", "windows": [good], "x": 1}).encode(),
            "bad report id": json.dumps({"report_id": "x", "camera_id": "cam01", "windows": [good]}).encode(),
            "bad camera": report([good], camera="../cam"),
            "end before start": report([window(uuid7(), start=T1, end=T0)]),
            "bad kind": report([window(uuid7(), kind="sound")]),
            "revision zero": report([window(uuid7(), 0)]),
            "revision bool": report([window(uuid7(), True)]),
            "bad time": report([window(uuid7(), start="2026-11-13 12:00:00")]),
            "bad label": report([window(uuid7(), label="Person")]),
            "bad event": report([window(uuid7(), event_id="x")]),
            "unknown window key": report([dict(good, extra=1)]),
            "missing end": report([{k: v for k, v in good.items() if k != "end_utc"}]),
            "second bad": report([good, window(uuid7(), kind="x")]),
        }
        for name, body in cases.items():
            with self.subTest(name):
                status, _r, answer = self.post(body)
                self.assertEqual(status, 400, answer)
        self.assertEqual(self.stored(), {})

    def test_five_hundred_windows_fit_in_one_report(self) -> None:
        ids = [uuid7() for _ in range(500)]
        status, _r, receipt = self.post(report([window(i) for i in ids]))
        self.assertEqual((status, receipt["applied"]), (200, 500))
        self.assertEqual(len(self.stored()), 500)


class Queries(Fixture):
    def test_activity_lists_overlapping_windows_and_prune_forgets_old_closed_ones(self) -> None:
        old, open_window, recent = uuid7(), uuid7(), uuid7()
        self.post(report([window(old, start="2026-11-01T00:00:00.000Z", end="2026-11-01T00:00:30.000Z"),
                          window(open_window, start="2026-11-01T01:00:00.000Z", end=None),
                          window(recent)]))
        state = self.node.state
        # oldest start first; the open window started on 1 November and still runs
        self.assertEqual([w["window_id"] for w in state.activity("cam01", T0, T2)], [open_window, recent])
        self.assertEqual(state.prune_activity("2026-11-10T00:00:00.000Z"), 1)
        self.assertEqual(set(self.stored()), {open_window, recent})


if __name__ == "__main__":
    unittest.main()
