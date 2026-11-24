"""Alert conditions: open once, repeat late, recover once, and survive a failing channel."""

from __future__ import annotations

import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from picket_vision import alerts  # noqa: E402

NOW = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)


class Recorder:
    name = "memory"

    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []

    def send(self, title: str, message: str) -> None:
        self.sent.append((title, message))


class Broken:
    name = "broken"

    def send(self, title: str, message: str) -> None:
        raise RuntimeError("down")


class Lifecycle(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = alerts.AlertState(Path(self.tmp.name) / "alerts.json")
        self.condition = alerts.Condition("storage-unreachable", "Storage is unreachable.")

    def kinds(self, conditions, minutes: float = 0) -> list[str]:
        return [e.kind for e in alerts.evaluate(self.state, conditions, NOW + timedelta(minutes=minutes))]

    def test_open_once_repeat_after_the_interval_and_recover_once(self) -> None:
        self.assertEqual(self.kinds([self.condition]), ["open"])
        self.assertEqual(self.kinds([self.condition], 10), [])
        self.assertEqual(self.kinds([self.condition], 6 * 60 + 1), ["repeat"])
        self.assertEqual(self.kinds([], 6 * 60 + 5), ["recovered"])
        self.assertEqual(self.kinds([], 6 * 60 + 6), [])

    def test_open_conditions_survive_a_restart(self) -> None:
        self.kinds([self.condition])
        self.state.save()
        again = alerts.AlertState(self.state.path)
        self.assertEqual([e.kind for e in alerts.evaluate(again, [self.condition], NOW + timedelta(minutes=1))], [])

    def test_a_failing_channel_is_recorded_and_the_others_still_send(self) -> None:
        events = alerts.evaluate(self.state, [self.condition], NOW)
        good = Recorder()
        alerts.dispatch(events, [Broken(), good], self.state)
        self.assertEqual(len(good.sent), 1)
        self.assertFalse(self.state.data["channels"]["broken"]["ok"])
        self.assertTrue(self.state.data["channels"]["memory"]["ok"])

    def test_ntfy_refuses_a_plain_http_server(self) -> None:
        with self.assertRaises(ValueError):
            alerts.NtfyChannel("http://ntfy.example.org", "topic")


if __name__ == "__main__":
    unittest.main()
