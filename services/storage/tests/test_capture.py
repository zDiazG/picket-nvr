"""Manual capture sessions (ADR-0033): start, idempotency, parts, stop, restart, failure and the
clip listing. The recording command reads a synthetic source, so no camera or restream is needed."""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from picket_storage import capture, config as config_module, index as index_module  # noqa: E402
from picket_storage.recorder import SEGMENT_MOVFLAGS  # noqa: E402
from picket_storage.server import Router  # noqa: E402
from picket_storage.timeutil import format_utc  # noqa: E402

FFMPEG = shutil.which("ffmpeg") or "ffmpeg"
INSTANCE = "3f6c0e0a-7c1e-4a55-9a43-1c2c9d8a5b10"
REQUEST = "9e8d7c6b-5a4f-4e3d-8c2b-1a0f9e8d7c6b"


def synthetic_command(source: str, staged: Path, seconds: float) -> list[str]:
    """A real short fragmented MP4 of the requested length, standing in for the restream."""
    # -re paces the synthetic source at real time, as a camera restream would be.
    return [FFMPEG, "-nostdin", "-v", "error", "-re", "-f", "lavfi", "-i", "testsrc=size=160x120:rate=10",
            "-t", f"{seconds:.3f}", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-movflags", SEGMENT_MOVFLAGS,
            "-f", "mp4", str(staged)]


def failing_command(source: str, staged: Path, seconds: float) -> list[str]:
    return [sys.executable, "-c", "import sys; sys.exit(3)"]


class Clock:
    """The real clock. Sessions run in real time, so their deadlines are real seconds away."""

    @property
    def now(self) -> datetime:
        return datetime.now(timezone.utc).replace(microsecond=0)

    def __call__(self) -> datetime:
        return datetime.now(timezone.utc)


def wait_for(predicate, timeout: float = 90.0) -> None:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return
        time.sleep(0.2)
    raise AssertionError("timed out waiting for the capture to reach its state")


class CaptureTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="capture-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = self.tmp / "media"
        self.root.mkdir()
        self.state = self.tmp / "state" / "capture" / "sessions.json"
        self.published: list[dict] = []
        self.managers: list[capture.CaptureManager] = []
        self.addCleanup(self.close_all)

    def close_all(self) -> None:
        for manager in self.managers:
            manager.close()

    def manager(self, command_for=synthetic_command, clock=None, state=None) -> capture.CaptureManager:
        m = capture.CaptureManager(
            root=self.root, state_path=state or self.state, instance_id=INSTANCE, node_id="storage-node",
            source_for=lambda camera: f"rtsp://127.0.0.1:18554/{camera}_main", on_publish=self.published.append,
            ffmpeg=FFMPEG, clock=clock, command_for=command_for)
        self.managers.append(m)
        return m

    def test_start_is_idempotent_and_one_session_runs_per_camera(self) -> None:
        clock = Clock()
        m = self.manager(command_for=failing_command, clock=clock)
        deadline = clock.now + timedelta(hours=1)
        first, created = m.start("cam01", REQUEST, deadline, 300)
        self.assertTrue(created)
        again, created_again = m.start("cam01", REQUEST, deadline, 300)
        self.assertFalse(created_again)
        self.assertEqual(again.session_id, first.session_id)
        other, created_other = m.start("cam01", "11111111-2222-4333-8444-555555555555", deadline, 300)
        self.assertFalse(created_other, "a second request while one is active returns the active session")
        self.assertEqual(other.session_id, first.session_id)
        self.assertEqual(m.status("cam01").session_id, first.session_id)
        m.stop("cam01")
        wait_for(lambda: m.status("cam01") is None)

    def test_a_start_without_a_main_restream_is_refused_and_nothing_starts(self) -> None:
        clock = Clock()
        m = capture.CaptureManager(root=self.root, state_path=self.state, instance_id=INSTANCE,
                                   node_id="storage-node", source_for=lambda camera: None, clock=clock)
        self.managers.append(m)
        with self.assertRaises(capture.CaptureError) as caught:
            m.start("cam01", REQUEST, clock.now + timedelta(hours=1), 300)
        self.assertEqual((caught.exception.status, caught.exception.code), (503, "capture_source_unavailable"))
        self.assertIsNone(m.status("cam01"))
        self.assertFalse(self.state.exists())

    def test_a_deadline_in_the_past_is_refused(self) -> None:
        clock = Clock()
        m = self.manager(clock=clock)
        with self.assertRaises(capture.CaptureError) as caught:
            m.start("cam01", REQUEST, clock.now - timedelta(seconds=1), 300)
        self.assertEqual(caught.exception.code, "invalid_field")

    def test_parts_are_published_as_manual_clips_and_a_short_tail_is_not(self) -> None:
        """Six-second parts to a thirteen-second deadline: two published parts and a one-second tail."""
        clock = Clock()
        m = self.manager(clock=clock)
        session, _ = m.start("cam01", REQUEST, clock.now + timedelta(seconds=13), 6)
        wait_for(lambda: session.state == "completed")
        self.assertEqual(session.stop_reason, "deadline")
        # The clock is real, so the tail may or may not start before the deadline on a slow machine:
        # what must hold is that only whole parts are published and a tail is never in the index.
        published = [p for p in session.parts if p.state == "published"]
        self.assertTrue(published, "a 13 s deadline with 6 s parts has at least one whole part")
        self.assertTrue(all(p.state in ("published", "discarded") for p in session.parts))
        self.assertTrue(all((p.end - p.start).total_seconds() >= 5 for p in published))
        self.assertEqual(len(self.published), len(published), "a discarded tail never reaches the index")
        sidecar_paths = sorted(self.root.rglob("*.json"))
        self.assertEqual(len(sidecar_paths), len(published))
        sidecar = json.loads(sidecar_paths[0].read_text(encoding="utf-8"))
        self.assertEqual(sidecar["kind"], "clip")
        self.assertEqual(sidecar["category"], "manual")
        self.assertEqual(sidecar["producer_id"], session.session_id)
        self.assertEqual(sidecar["capture"]["session_id"], session.session_id)
        self.assertEqual(sidecar["capture"]["part_index"], 0)
        self.assertEqual(sidecar["source"]["profile"], "main")
        self.assertAlmostEqual(sidecar["duration_ms"], 6000, delta=400)
        self.assertEqual(self.published[0]["clip_id"], published[0].clip_id)
        self.assertEqual(published[0].sha256, sidecar["sha256"])

    def test_a_stop_ends_the_part_being_written_and_publishes_it_at_its_actual_end(self) -> None:
        clock = Clock()
        m = self.manager()
        session, _ = m.start("cam01", REQUEST, datetime.now(timezone.utc) + timedelta(minutes=5), 300)
        wait_for(lambda: session.parts and session.parts[0].state == "writing")
        time.sleep(7)
        m.stop("cam01")
        wait_for(lambda: session.state == "completed")
        self.assertEqual(session.stop_reason, "user")
        part = session.parts[0]
        self.assertEqual(part.state, "published")
        length = (part.end - part.start).total_seconds()
        self.assertTrue(5 <= length < 60, f"stopped part is {length} s long")
        self.assertIsNone(m.status("cam01"))
        with self.assertRaises(capture.CaptureError) as caught:
            m.stop("cam01")
        self.assertEqual(caught.exception.code, "capture_not_active")

    def test_a_restart_marks_the_active_session_and_its_writing_part_interrupted(self) -> None:
        now = datetime.now(timezone.utc).replace(microsecond=0)
        self.state.parent.mkdir(parents=True)
        session = capture.Session(
            session_id="7c1e3a52-9b0d-4e6f-8a2c-1d3e5f7a9b0c", camera_id="cam01", request_id=REQUEST,
            state="recording", started_at=now, deadline=now + timedelta(hours=1), part_seconds=900,
            parts=[capture.Part(clip_id="3b5d7f9a-1c2e-4a6b-8d0f-2e4a6c8e0b1d", index=0, start=now,
                                end=now + timedelta(seconds=900), state="writing")])
        self.state.write_text(json.dumps({"version": 1, "sessions": [session.stored()]}), encoding="utf-8")
        m = self.manager(command_for=failing_command)
        restored = m.sessions[session.session_id]
        self.assertEqual((restored.state, restored.stop_reason), ("interrupted", "restart"))
        self.assertEqual(restored.parts[0].state, "interrupted")
        self.assertIsNone(m.status("cam01"), "an interrupted session is never resumed")
        again = self.manager(command_for=failing_command)
        self.assertEqual(again.sessions[session.session_id].stop_reason, "restart")

    def test_repeated_recording_failures_end_the_session_as_failed(self) -> None:
        clock = Clock()
        m = self.manager(command_for=failing_command, clock=clock)
        original = capture.RETRY_PAUSE_SECONDS
        capture.RETRY_PAUSE_SECONDS = 0.01
        self.addCleanup(setattr, capture, "RETRY_PAUSE_SECONDS", original)
        session, _ = m.start("cam01", REQUEST, clock.now + timedelta(hours=1), 300)
        wait_for(lambda: session.state == "failed")
        self.assertEqual(session.stop_reason, "error")
        self.assertEqual(len(session.parts), capture.RECORD_ATTEMPTS)
        self.assertTrue(all(p.state == "interrupted" for p in session.parts))
        self.assertEqual(self.published, [])


class CaptureStartRouteTests(unittest.TestCase):
    def test_the_start_route_accepts_a_json_body_through_the_server_router(self) -> None:
        # The handler tests call functions directly and skip the server's Content-Length check;
        # this test reads the route the server would match and checks its body limit.
        router = Router()
        capture.register_capture_routes(router)
        route, params = router.match("POST", "/v1/capture/cam01")
        self.assertEqual(params, {"camera": "cam01"})
        self.assertGreaterEqual(route.max_body, 512)
        self.assertLess(route.max_body, 1024 * 1024)


class ClipListingTests(unittest.TestCase):
    """GET /v1/clips and the capture routes, called with the request shape the server builds."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = Path(tempfile.mkdtemp(prefix="capture-routes-"))
        cls.root = cls.tmp / "media"
        cls.root.mkdir()
        cls.index = index_module.Index(cls.tmp / "index.sqlite3")
        clock = Clock()
        cls.manager = capture.CaptureManager(
            root=cls.root, state_path=cls.tmp / "state" / "sessions.json", instance_id=INSTANCE,
            node_id="storage-node", source_for=lambda camera: "rtsp://127.0.0.1:18554/cam01_main",
            on_publish=cls.index.add_sidecar, ffmpeg=FFMPEG, clock=clock, command_for=synthetic_command)
        cls.session, _ = cls.manager.start("cam01", REQUEST, clock.now + timedelta(seconds=13), 6)
        wait_for(lambda: cls.session.state == "completed")
        cls.context = SimpleNamespace(
            config=SimpleNamespace(cameras=[SimpleNamespace(id="cam01")]),
            service=SimpleNamespace(root=cls.root, index=cls.index, capture=cls.manager))

    @classmethod
    def tearDownClass(cls) -> None:
        cls.manager.close()
        cls.index.close()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def request(self, role="hub", query=None, params=None, body=None):
        class Body:
            def __init__(self, value): self.value = value
        return SimpleNamespace(
            peer=SimpleNamespace(role=role), context=self.context, params=params or {}, query=query or {},
            json=lambda: body)

    def test_the_listing_names_each_manual_part_with_its_session(self) -> None:
        response = capture.get_clips(self.request(query={"camera": "cam01", "category": "manual"}))
        self.assertEqual(response.status, 200)
        clips = response.body["clips"]
        self.assertEqual(len(clips), 2)
        self.assertEqual([c["part_index"] for c in clips], [0, 1])
        self.assertTrue(all(c["capture_session_id"] == self.session.session_id for c in clips))
        self.assertTrue(all(c["requested_profile"] == "main" and c["actual_profile"] == "main" for c in clips))
        self.assertTrue(all(c["category"] == "manual" and c["state"] == "published" for c in clips))
        self.assertIsNone(response.body["next_cursor"])

    def test_the_listing_pages_by_cursor_and_filters_by_category(self) -> None:
        first = capture.get_clips(self.request(query={"camera": "cam01", "limit": "1"})).body
        self.assertEqual(len(first["clips"]), 1)
        self.assertIsNotNone(first["next_cursor"])
        second = capture.get_clips(self.request(query={"camera": "cam01", "limit": "1",
                                                       "cursor": first["next_cursor"]})).body
        self.assertEqual(len(second["clips"]), 1)
        self.assertNotEqual(first["clips"][0]["clip_id"], second["clips"][0]["clip_id"])
        motion = capture.get_clips(self.request(query={"camera": "cam01", "category": "motion"})).body
        self.assertEqual(motion["clips"], [])

    def test_only_the_hub_may_read_or_drive_capture(self) -> None:
        with self.assertRaises(capture.ApiError if hasattr(capture, "ApiError") else Exception) as caught:
            capture.get_clips(self.request(role="vision", query={"camera": "cam01"}))
        self.assertEqual(caught.exception.status, 403)

    def test_bad_query_values_are_refused_with_a_code(self) -> None:
        from picket_storage.server import ApiError
        for query in ({"camera": "cam01", "limit": "0"}, {"camera": "cam01", "category": "scheduled"},
                      {"camera": "cam01", "from": "2026-11-20T10:00:00", "to": "2026-11-20T11:00:00Z"},
                      {"camera": "cam01", "cursor": "not-a-cursor"}):
            with self.subTest(query=query):
                with self.assertRaises(ApiError) as caught:
                    capture.get_clips(self.request(query=query))
                self.assertEqual(caught.exception.status, 400)


class FilteredClipPagingTests(unittest.TestCase):
    """Category filter and paging over a mixed index: the category is read from each sidecar,
    so a page has to keep reading the index until it holds `limit` matching clips."""

    # Clip order by start time; the motion clips sit behind runs of other categories.
    ORDER = ["object", "object", "motion", "segment", "object", "object", "object", "motion",
             "manual", "motion", "object", "object"]

    @classmethod
    def setUpClass(cls) -> None:
        import uuid
        cls.tmp = Path(tempfile.mkdtemp(prefix="clip-filter-"))
        cls.root = cls.tmp / "media"
        cls.index = index_module.Index(cls.tmp / "index.sqlite3")
        base = datetime(2026, 11, 20, 10, 0, tzinfo=timezone.utc)
        cls.ids: dict[str, list[str]] = {}
        for n, category in enumerate(cls.ORDER):
            clip_id, segment_id = str(uuid.uuid4()), str(uuid.uuid4())
            relative = f"cam01/clips/{clip_id}.mp4"
            sidecar = {
                "segment_id": segment_id, "clip_id": clip_id, "camera_id": "cam01", "kind": "clip",
                "category": category, "relative_path": relative,
                "start_utc": format_utc(base + timedelta(minutes=n)),
                "end_utc": format_utc(base + timedelta(minutes=n, seconds=10)),
                "duration_ms": 10000, "byte_length": 1, "sha256": "0" * 64,
                "source": {"profile": "main", "origin": "test", "node_id": "storage-node"},
            }
            path = cls.root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"\0")
            path.with_suffix(".json").write_text(json.dumps(sidecar), encoding="utf-8")
            cls.index.add_sidecar(sidecar)
            cls.ids.setdefault(category, []).append(clip_id)
        cls.context = SimpleNamespace(
            config=SimpleNamespace(cameras=[SimpleNamespace(id="cam01")]),
            service=SimpleNamespace(root=cls.root, index=cls.index, capture=None))

    @classmethod
    def tearDownClass(cls) -> None:
        cls.index.close()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def page(self, **query):
        query = {"camera": "cam01", **{k: str(v) for k, v in query.items()}}
        response = capture.get_clips(SimpleNamespace(
            peer=SimpleNamespace(role="hub"), context=self.context, params={}, query=query, json=lambda: None))
        self.assertEqual(response.status, 200)
        return response.body

    def walk(self, **query) -> list[list[str]]:
        pages, cursor = [], None
        while True:
            body = self.page(**query, **({"cursor": cursor} if cursor else {}))
            pages.append([clip["clip_id"] for clip in body["clips"]])
            cursor = body["next_cursor"]
            if cursor is None:
                return pages
            self.assertLess(len(pages), len(self.ORDER) + 1, "paging does not end")

    def test_limit_one_pages_through_every_match_exactly_once(self) -> None:
        for category in ("motion", "object", "manual", "segment"):
            with self.subTest(category=category):
                pages = self.walk(category=category, limit=1)
                self.assertTrue(all(len(page) == 1 for page in pages), pages)
                self.assertEqual([page[0] for page in pages], self.ids[category])

    def test_a_filter_with_no_match_returns_an_empty_page_without_a_cursor(self) -> None:
        body = self.page(category="motion", **{"from": "2026-11-20T10:00:00Z", "to": "2026-11-20T10:02:00Z"})
        self.assertEqual(body, {"clips": [], "next_cursor": None})
        for limit in (1, 3, 100):
            with self.subTest(limit=limit):
                body = self.page(category="motion", limit=limit,
                                 **{"from": "2026-11-20T10:03:00Z", "to": "2026-11-20T10:07:00Z"})
                self.assertEqual(body, {"clips": [], "next_cursor": None})

    def test_a_filtered_page_is_full_when_enough_matches_exist(self) -> None:
        first = self.page(category="motion", limit=2)
        self.assertEqual([c["clip_id"] for c in first["clips"]], self.ids["motion"][:2])
        self.assertTrue(all(c["category"] == "motion" for c in first["clips"]))
        self.assertIsNotNone(first["next_cursor"])
        last = self.page(category="motion", limit=2, cursor=first["next_cursor"])
        self.assertEqual([c["clip_id"] for c in last["clips"]], self.ids["motion"][2:])
        self.assertIsNone(last["next_cursor"])
        self.assertEqual([len(page) for page in self.walk(category="object", limit=3)], [3, 3, 1])

    def test_unfiltered_pages_cover_the_index_once_and_end_without_an_empty_page(self) -> None:
        pages = self.walk(limit=4)
        self.assertEqual([len(page) for page in pages], [4, 4, 4])
        everything = [clip for page in pages for clip in page]
        self.assertEqual(len(everything), len(set(everything)))
        self.assertEqual(len(everything), len(self.ORDER))


if __name__ == "__main__":
    unittest.main()
