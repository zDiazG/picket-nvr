"""Recording: keep or drop by mode, retention, headroom, the spool and fallback."""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from harness import schema_lite, synthetic  # noqa: E402
from harness.fake_uploader import FakeUploader  # noqa: E402
from picket_vision import media, recording, uploader  # noqa: E402
from picket_vision.config import RecordingPolicy  # noqa: E402
from picket_vision.ids import uuid7  # noqa: E402
from picket_vision.timeutil import format_utc, parse_utc  # noqa: E402

FIXTURES = ROOT / "tests" / "fixtures" / "contracts"
CLIP_SCHEMA = json.loads((FIXTURES / "schemas" / "clip-metadata.schema.json").read_text())
T0 = datetime(2026, 1, 1, 10, 0, 0, tzinfo=timezone.utc)
PRODUCER = "7b0f1c52-9d3e-4f6a-8a21-5c4d3e2f1a09"


def box(kind: bytes, payload: bytes = b"") -> bytes:
    return (8 + len(payload)).to_bytes(4, "big") + kind + payload


def fake_mp4(tag: int, size: int = 400) -> bytes:
    """A file shaped like a fragmented MP4: ftyp, empty moov, then fragments. 32 bytes of init."""
    return box(b"ftyp", b"isom" * 2) + box(b"moov", b"\0" * 8) + box(b"moof", b"\0" * 8) + \
        box(b"mdat", bytes([tag % 256]) * size)


def fake_probe(_path: Path) -> media.Probe:
    return media.Probe(10.0, "h264", "aac")


class Clock:
    def __init__(self, now: datetime = T0) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


def check_clip_metadata(test: unittest.TestCase, data: dict) -> None:
    schema_lite.check(data, CLIP_SCHEMA)
    start, end = parse_utc(data["start_utc"]), parse_utc(data["end_utc"])
    test.assertGreater(end, start)
    test.assertEqual(data["duration_ms"], round((end - start).total_seconds() * 1000))
    test.assertLessEqual(data["init_byte_length"], data["byte_length"])
    align = data["alignment"]
    ms = timedelta(milliseconds=1)
    test.assertEqual(parse_utc(align["requested_start_utc"]) - start, align["start_shift_ms"] * ms)
    test.assertEqual(end - parse_utc(align["requested_end_utc"]), align["end_shift_ms"] * ms)


class Base(unittest.TestCase):
    mode = "motion"
    pre = 5
    post = 5
    local = False      # start in the local mode fallback (the spool keeps every segment in every mode)

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.clock = Clock()
        self.free = 10**12
        self.counter = 0
        self.fake = FakeUploader()
        self.build()

    def build(self, **extra) -> None:
        self.spool = recording.Spool(self.dir / "spool", extra.pop("spool_bytes", 10**9),
                                     extra.pop("spool_age", 86400), self.clock)
        values = dict(
            node_id="vision-main", producer_id=PRODUCER,
            policies={"cam01": RecordingPolicy(self.mode, self.pre, self.post)},
            cache_dir=self.dir / "cache", spool=self.spool, uploader=self.fake, cache_max_bytes=10**9,
            cache_max_age_seconds=600, headroom_seconds=3600, fallback_after_seconds=120, ping_interval=0,
            clock=self.clock, free_bytes=lambda _p: self.free, probe=fake_probe)
        values.update(extra)
        self.manager = recording.RecordingManager(**values)
        if self.local:
            self.enter_local_mode()

    def enter_local_mode(self) -> None:
        """Storage unreachable for long and the spool nearly full, as the manager would find it."""
        self.fake.online = False
        self.manager.down_since = T0 - timedelta(days=1)
        self.manager.fallback_active = self.manager.local_mode_active = True

    def segment(self, offset: int, length: int = 10, camera: str = "cam01", size: int = 400):
        """Add a segment covering T0+offset .. T0+offset+length."""
        self.counter += 1
        path = self.dir / f"incoming-{self.counter}.mp4"
        path.write_bytes(fake_mp4(self.counter, size))
        return self.manager.add_segment(camera, path, T0 + timedelta(seconds=offset),
                                        T0 + timedelta(seconds=offset + length))

    def cached(self, offset: int, length: int = 10, camera: str = "cam01", size: int = 400) -> recording.CachedSegment:
        """A segment in the cache, placed as a restart finds one: a media file and its record under
        ``cache/<camera>/``. Nothing adds to the cache at run time, so this places one directly."""
        self.counter += 1
        start, end = T0 + timedelta(seconds=offset), T0 + timedelta(seconds=offset + length)
        segment_id = uuid7(recording.to_ms(end))
        target = self.manager._camera_dir(camera) / f"{segment_id}.mp4"
        target.write_bytes(fake_mp4(self.counter, size))
        target.with_suffix(".json").write_text(json.dumps({"camera_id": camera, "start_utc": format_utc(start),
                                                           "end_utc": format_utc(end)}))
        segment = recording.CachedSegment(segment_id, camera, start, end, target, target.stat().st_size)
        self.manager.writes.append((self.clock(), segment.size))   # what add_segment records for the write rate
        self.manager.pending.setdefault(camera, []).append(segment)
        return segment

    def at(self, seconds: float) -> None:
        self.clock.now = T0 + timedelta(seconds=seconds)
        self.manager.tick(self.clock.now)

    def spooled(self) -> list[recording.SpoolItem]:
        return self.spool.items()


class Schema(unittest.TestCase):
    def test_the_checker_agrees_with_the_contract_fixtures(self) -> None:
        for kind in ("valid", "invalid"):
            for path in sorted((FIXTURES / "clip-metadata" / kind).glob("*.json")):
                with self.subTest(f"{kind}/{path.name}"):
                    try:
                        schema_lite.check(json.loads(path.read_text()), CLIP_SCHEMA)
                        ok = True
                    except schema_lite.Invalid:
                        ok = False
                    self.assertEqual(ok, kind == "valid")


class ModeAll(Base):
    mode = "all"

    def test_every_segment_is_spooled_as_a_continuous_segment_at_once(self) -> None:
        self.segment(0)
        self.segment(10)
        items = self.spooled()
        self.assertEqual([i.kind for i in items], ["segment", "segment"])
        for item in items:
            self.assertEqual(item.metadata["profile"], "main")
            self.assertEqual(item.metadata["init_byte_length"], 32)
            self.assertEqual(item.metadata["segment_id"][14], "7")
        self.assertEqual(self.manager.state()["cache"]["segments"], 0)


class UploadEverything(Base):
    """ADR-0025: storage applies the mode, so the mode never drops footage while storage is reachable."""

    def test_no_mode_drops_a_segment_and_all_of_them_reach_storage(self) -> None:
        for mode in ("all", "motion", "events"):
            with self.subTest(mode):
                self.build()
                self.manager.policies["cam01"] = RecordingPolicy(mode, 5, 5)
                self.fake.store.clear()
                for offset in (0, 10, 20):
                    self.segment(offset)
                self.at(200)
                self.assertEqual(self.manager.state()["dropped_by_mode"], 0)
                self.assertEqual(self.manager.state()["cache"]["segments"], 0)
                self.assertEqual(self.manager.drain(), 3)
                self.assertEqual({kind for _, _, kind in self.fake.store.values()}, {"segment"})
                self.assertEqual(len(self.fake.store), 3)
                shutil.rmtree(self.dir / "spool" / "activity", ignore_errors=True)


class ModeMotion(Base):
    local = True

    def test_a_segment_without_activity_is_dropped_only_after_the_decision_time(self) -> None:
        seg = self.cached(0)
        self.at(10 + 5 + 1)    # end + pre, inside the grace
        self.assertTrue(seg.path.exists())
        self.at(10 + 5 + 3)
        self.assertFalse(seg.path.exists())
        self.assertEqual(self.spooled(), [])
        self.assertEqual(self.manager.state()["dropped_by_mode"], 1)

    def test_motion_keeps_the_overlapping_segment_and_widens_by_pre_and_post(self) -> None:
        for offset in (0, 10, 20, 30, 40):
            self.cached(offset)
        self.manager.mark_active("cam01", T0 + timedelta(seconds=22), T0 + timedelta(seconds=24), "motion",
                                 {"motion_score": 0.4})
        self.at(50 + 5 + 3)
        kept = {i.start: i for i in self.spooled()}
        # widened interval is 17..29 s: it touches the segments at 10-20 and 20-30 only
        self.assertEqual(sorted((s - T0).seconds for s in kept), [10, 20])
        first = kept[T0 + timedelta(seconds=10)].metadata
        check_clip_metadata(self, first)
        self.assertEqual(first["trigger"]["kind"], "motion")
        self.assertEqual(first["trigger"]["motion_score"], 0.4)
        self.assertEqual(first["alignment"]["start_shift_ms"], 7000)   # requested 17 s, file starts at 10 s
        self.assertEqual(first["alignment"]["end_shift_ms"], 0)
        second = kept[T0 + timedelta(seconds=20)].metadata
        check_clip_metadata(self, second)
        self.assertEqual(second["alignment"]["end_shift_ms"], 1000)    # requested end 29 s, file ends at 30 s
        self.assertEqual(self.manager.state()["dropped_by_mode"], 3)

    def test_a_late_mark_still_keeps_a_segment_waiting_for_its_decision(self) -> None:
        seg = self.cached(0)
        self.at(12)   # too early to drop
        self.manager.mark_active("cam01", T0 + timedelta(seconds=12), T0 + timedelta(seconds=13))
        self.at(13)   # pre capture reaches back to 7 s, inside the segment
        self.assertEqual(len(self.spooled()), 1)
        self.assertFalse(seg.path.exists())

    def test_event_marks_do_not_keep_a_motion_mode_segment(self) -> None:
        self.cached(0)
        self.manager.mark_active("cam01", T0, T0 + timedelta(seconds=5), "event")
        self.at(30)
        self.assertEqual(self.spooled(), [])

    def test_repeated_marks_merge_and_extend(self) -> None:
        for end in (5, 8, 11):
            self.manager.mark_active("cam01", T0, T0 + timedelta(seconds=end))
        self.assertEqual(len(self.manager.active["cam01"]), 1)
        self.assertEqual(self.manager.active["cam01"][0].end, T0 + timedelta(seconds=11))
        with self.assertRaises(ValueError):
            self.manager.mark_active("cam01", T0, T0, "sound")


class ModeEvents(Base):
    mode = "events"
    local = True

    def test_events_with_objects_make_an_object_trigger(self) -> None:
        self.cached(0)
        self.manager.mark_active("cam01", T0 + timedelta(seconds=2), T0 + timedelta(seconds=4), "motion")
        self.manager.mark_active(
            "cam01", T0 + timedelta(seconds=2), T0 + timedelta(seconds=4), "event",
            {"objects": [{"label": "person", "score": 0.8}], "model": "ssd-mobilenet-v2",
             "event_ids": ["01930000-0000-7000-8000-0000000000aa"]})
        self.at(20)
        (item,) = self.spooled()
        check_clip_metadata(self, item.metadata)
        self.assertEqual(item.metadata["trigger"]["kind"], "object")
        self.assertEqual(item.metadata["trigger"]["model"], "ssd-mobilenet-v2")

    def test_motion_marks_alone_keep_nothing(self) -> None:
        self.cached(0)
        self.manager.mark_active("cam01", T0, T0 + timedelta(seconds=9), "motion")
        self.at(30)
        self.assertEqual(self.spooled(), [])


class CacheRetention(Base):
    local = True

    def test_age_bound_drops_pending_segments(self) -> None:
        self.build(cache_max_age_seconds=20, decision_grace=1000)   # decisions never come first
        seg = self.cached(0)
        self.at(35)
        self.assertFalse(seg.path.exists())
        self.assertEqual(self.manager.state()["cache"]["dropped_age"], 1)

    def test_byte_bound_drops_the_oldest_first(self) -> None:
        self.build(cache_max_bytes=2 * (32 + 8 + 8 + 8 + 1000) + 5, decision_grace=1000)
        first, second, third = (self.cached(offset, size=1000) for offset in (0, 10, 20))
        self.at(25)
        self.assertFalse(first.path.exists())
        self.assertTrue(second.path.exists() and third.path.exists())
        self.assertEqual(self.manager.state()["cache"]["dropped_bytes"], 1)


class Headroom(Base):
    def test_low_free_space_deletes_the_oldest_hour_first_and_alerts(self) -> None:
        self.build(decision_grace=100000, cache_max_age_seconds=86400)
        self.enter_local_mode()
        old = [self.cached(offset) for offset in (0, 10)]
        late = self.cached(4000)   # more than an hour after the oldest
        self.assertGreater(self.manager.write_rate(), 0)
        # space is short while any footage of the first hour exists, and fine once it is gone
        self.manager.free_bytes = lambda _p: 1 if any(s.path.exists() for s in old) else 10**12
        self.at(30)
        self.assertFalse(any(s.path.exists() for s in old))
        self.assertTrue(late.path.exists(), "only the oldest hour went")
        self.assertIn("cache-headroom-low", [key for key, _ in self.manager.conditions(self.clock.now)])
        self.assertEqual(self.manager.state()["headroom_deleted"], 2)

    def test_enough_free_space_deletes_nothing(self) -> None:
        self.build(decision_grace=100000)
        self.enter_local_mode()
        seg = self.cached(0)
        self.at(30)
        self.assertTrue(seg.path.exists())
        self.assertNotIn("cache-headroom-low", [key for key, _ in self.manager.conditions(self.clock.now)])

    def spool_two(self) -> None:
        self.manager.policies["cam01"] = RecordingPolicy("all", 5, 5)
        self.segment(0)
        self.segment(10)

    def test_the_spool_is_alerted_about_before_anything_is_deleted_from_it(self) -> None:
        self.build(decision_grace=100000, spool_grace_seconds=300)
        self.spool_two()
        self.manager.free_bytes = lambda _p: 1 if self.spooled() else 10**12
        self.at(30)
        self.assertEqual(len(self.spooled()), 2, "the grace period protects the spool")
        keys = [key for key, _ in self.manager.conditions(self.clock.now)]
        self.assertIn("spool-at-risk", keys)
        self.at(30 + 200)
        self.assertEqual(len(self.spooled()), 2)
        self.at(30 + 301)
        self.assertEqual(self.spooled(), [])
        self.assertEqual(self.manager.state()["headroom_spool_deleted"], 2)

    def test_space_returning_during_the_grace_period_clears_the_risk(self) -> None:
        self.build(decision_grace=100000, spool_grace_seconds=300)
        self.spool_two()
        self.manager.free_bytes = lambda _p: 1
        self.at(30)
        self.manager.free_bytes = lambda _p: 10**12
        self.at(60)
        self.assertNotIn("spool-at-risk", [key for key, _ in self.manager.conditions(self.clock.now)])
        self.manager.free_bytes = lambda _p: 1
        self.at(400)    # a new episode starts its own grace period
        self.assertEqual(len(self.spooled()), 2)

    def test_the_cache_goes_before_the_spool_and_one_tick_deletes_at_most_an_hour(self) -> None:
        self.build(decision_grace=100000, cache_max_age_seconds=86400, spool_grace_seconds=0)
        self.spool_two()
        self.enter_local_mode()
        self.manager.policies["cam02"] = self.manager.policies["cam01"] = RecordingPolicy("motion", 5, 5)
        hour_one = [self.cached(offset) for offset in (0, 10)]
        hour_two = [self.cached(4000), self.cached(4010)]
        hour_three = [self.cached(9000)]
        self.manager.free_bytes = lambda _p: 1
        self.at(30)
        self.assertFalse(any(s.path.exists() for s in hour_one))
        self.assertTrue(all(s.path.exists() for s in hour_two + hour_three), "one hour per tick")
        self.assertEqual(len(self.spooled()), 2, "the spool is untouched while cache footage remains")
        self.at(31)
        self.assertFalse(any(s.path.exists() for s in hour_two))
        self.assertTrue(hour_three[0].path.exists())
        self.at(32)
        self.assertFalse(hour_three[0].path.exists())
        self.assertEqual(len(self.spooled()), 2)
        self.at(33)    # cache empty and a zero grace period: now the spool goes, again by the oldest hour
        self.assertEqual(self.spooled(), [])


class Fallback(Base):
    mode = "motion"

    def test_mixed_main_and_sub_segments_drain_in_recording_order(self) -> None:
        self.build(profiles={"cam01": "main"})
        self.enter_local_mode()
        main = self.segment(0)
        self.manager.profiles["cam01"] = "sub"
        sub = self.segment(10)
        self.fake.online = True
        self.assertEqual([item.metadata["profile"] for item in self.spooled()], ["main", "sub"])
        self.assertEqual(self.manager.drain(), 2)
        self.assertEqual(self.fake.calls[-2:], [main.id, sub.id])
        self.assertEqual(self.spooled(), [])

    def test_storage_down_past_the_threshold_alerts_while_the_spool_keeps_every_segment(self) -> None:
        self.build(decision_grace=1000)
        first = self.segment(0)
        self.assertEqual(len(self.spooled()), 1, "spooled at once, whatever the mode")
        self.fake.online = False
        self.at(0)
        self.assertFalse(self.manager.fallback_active)
        self.at(60)
        self.assertFalse(self.manager.fallback_active)
        self.at(125)
        self.assertTrue(self.manager.fallback_active)
        keys = [key for key, _ in self.manager.conditions(self.clock.now)]
        self.assertIn("storage-unreachable", keys)
        self.assertNotIn("local-mode-fallback", keys, "the spool still has room")
        self.assertFalse(self.manager.local_mode_active)
        self.segment(130)    # no motion at all: everything is recorded
        items = self.spooled()
        self.assertEqual([i.kind for i in items], ["segment", "segment"])
        meta = items[1].metadata
        self.assertEqual((meta["profile"], meta["camera_id"], meta["init_byte_length"]), ("main", "cam01", 32))
        self.assertTrue(meta["segment_id"][14] == "7")
        del first

    def test_a_nearly_full_spool_with_storage_down_switches_to_the_fallback_until_it_returns(self) -> None:
        one = len(fake_mp4(1))
        self.build(spool_bytes=10 * one)
        self.fake.online = False
        self.at(0)
        self.at(125)
        for offset in range(8):
            self.segment(130 + offset * 10)
        self.assertEqual(len(self.spooled()), 8)
        self.at(300)
        self.assertFalse(self.manager.local_mode_active, "8 of 10 slots used is not yet nearly full")
        self.segment(210)
        self.at(310)
        self.assertTrue(self.manager.local_mode_active, "9 of 10 slots is 90 percent")
        self.assertIn("local-mode-fallback", [key for key, _ in self.manager.conditions(self.clock.now)])
        seg = self.segment(400)
        self.assertEqual(self.spooled()[-1].kind, "segment", "fallback spools it, whatever the mode")
        self.assertEqual(self.manager.state()["cache"]["segments"], 0)
        self.manager.mark_active("cam01", T0 + timedelta(seconds=402), T0 + timedelta(seconds=405))
        self.at(430)
        self.assertIn(seg.id, [item.id for item in self.spooled()], "an activity window drops nothing")
        self.assertEqual(self.spooled()[-1].kind, "segment")
        self.assertEqual(self.manager.state()["dropped_by_mode"], 0)
        self.fake.online = True
        self.at(480)
        self.assertFalse(self.manager.local_mode_active)
        self.assertEqual(self.manager.state()["local_mode_active"], False)
        later = self.segment(500)
        self.assertEqual(self.spooled()[-1].id, later.id, "back to uploading everything")

    def test_a_spool_that_is_full_by_age_counts_as_nearly_full(self) -> None:
        self.build(spool_age=1000)
        self.fake.online = False
        self.segment(0)
        self.at(125)
        self.assertFalse(self.manager.local_mode_active)
        self.at(950)    # the oldest item is 940 s old, over 90 % of 1000 s
        self.assertTrue(self.manager.local_mode_active)

    def test_return_drains_in_time_order_and_empties_the_spool(self) -> None:
        self.fake.online = False
        self.at(0)
        self.at(125)
        for offset in (130, 140, 150, 160):
            self.segment(offset)
        self.fake.online = True
        self.at(170)
        self.assertFalse(self.manager.fallback_active, "fallback stops when storage answers")
        self.assertEqual(self.manager.drain(), 4)
        self.assertEqual(self.spooled(), [])
        order = [call for call in self.fake.calls[:4]]
        self.assertEqual(order, sorted(order), "uuid7 ids sort by time: the calls went oldest first")
        self.assertEqual(len(self.fake.store), 4)
        self.assertEqual(sorted(path.name for path in (self.dir / "spool").iterdir()),
                         [".tmp", "activity", "rejected"])

    def test_a_transient_failure_stops_the_drain_and_keeps_order(self) -> None:
        for offset in (0, 10, 20):
            self.segment(offset)
        self.fake.fail_next = 1
        self.assertEqual(self.manager.drain(), 0)
        self.assertEqual(len(self.spooled()), 3)
        self.assertEqual(len(self.fake.calls), 1, "no later item was tried first")
        self.assertEqual(self.manager.drain(), 3)

    def test_a_lost_answer_is_repeated_safely_and_the_item_stays_until_a_receipt(self) -> None:
        self.segment(0)
        self.fake.lose_answer_next = 1
        self.assertEqual(self.manager.drain(), 0)
        self.assertEqual(len(self.spooled()), 1)
        self.assertEqual(len(self.fake.store), 1)
        self.assertEqual(self.manager.drain(), 1)
        self.assertEqual(len(self.fake.store), 1, "same id and checksum: no second copy")
        self.assertEqual(self.spooled(), [])

    def test_a_receipt_that_does_not_match_keeps_the_item(self) -> None:
        self.segment(0)
        original = self.fake.put_segment

        def wrong(path, metadata):
            receipt = original(path, metadata)
            return uploader.Receipt(receipt.media_id, "0" * 64, receipt.byte_length, receipt.camera_id)
        self.fake.put_segment = wrong
        self.assertEqual(self.manager.drain(), 0)
        self.assertEqual(len(self.spooled()), 1)

    def test_a_permanent_refusal_sets_the_item_aside_and_the_queue_goes_on(self) -> None:
        first, second = self.segment(0), self.segment(10)
        bad = self.spooled()[0].metadata["segment_id"]
        self.fake.reject_ids.add(bad)
        self.assertEqual(self.manager.drain(), 1)
        self.assertEqual(self.spooled(), [])
        self.assertEqual(len(list((self.dir / "spool" / "rejected").glob("*.mp4"))), 1)
        self.assertIn("spool-rejected", [key for key, _ in self.manager.conditions(self.clock.now)])
        del first, second


class SpoolBounds(Base):
    mode = "all"

    def reject_all(self, count: int) -> None:
        for offset in range(count):
            self.segment(offset * 10)
        for item in self.spooled():
            self.spool.reject(item)

    def test_rejected_is_bounded_by_count_oldest_pruned_and_counted(self) -> None:
        self.spool.rejected_max_items = 3
        ids = []
        for offset in range(5):
            self.segment(offset * 10)
            item = self.spooled()[0]
            ids.append(item.id)
            self.spool.reject(item)
        kept = sorted(f.stem for f in (self.dir / "spool" / "rejected").glob("*.mp4"))
        self.assertEqual(kept, sorted(ids[2:]))
        self.assertEqual(len(list((self.dir / "spool" / "rejected").glob("*.json"))), 3)
        self.assertEqual((self.spool.rejected, self.spool.rejected_pruned), (5, 2))
        state = self.manager.state()["spool"]
        self.assertEqual((state["rejected"], state["rejected_pruned"], state["rejected_held"]), (5, 2, 3))

    def test_rejected_is_bounded_by_bytes(self) -> None:
        one = len(fake_mp4(1))
        self.spool.rejected_max_bytes = 2 * one + 10
        self.reject_all(4)
        held, size = self.spool.rejected_held()
        self.assertEqual(held, 2)
        self.assertLessEqual(size, 2 * one + 10)
        self.assertEqual(self.spool.rejected_pruned, 2)

    def test_a_restart_applies_the_bound_to_what_is_already_there(self) -> None:
        self.reject_all(4)
        again = recording.Spool(self.dir / "spool", 10**9, 86400, self.clock, rejected_max_items=1)
        self.assertEqual(again.rejected_held()[0], 1)

    def test_the_byte_bound_drops_the_oldest_and_alerts(self) -> None:
        one = len(fake_mp4(1))
        self.build(spool_bytes=2 * one + 10)
        for offset in (0, 10, 20):
            self.segment(offset)
        starts = [(i.start - T0).seconds for i in self.spooled()]
        self.assertEqual(starts, [10, 20])
        self.assertEqual(self.spool.dropped_bytes, 1)
        self.assertIn("spool-dropping", [key for key, _ in self.manager.conditions(self.clock.now)])
        later = self.clock.now + timedelta(hours=2)
        self.assertNotIn("spool-dropping", [key for key, _ in self.manager.conditions(later)])

    def test_the_age_bound_drops_expired_items(self) -> None:
        self.build(spool_age=60)
        self.segment(0)
        self.at(200)
        self.assertEqual(self.spooled(), [])
        self.assertEqual(self.spool.dropped_age, 1)


class Restart(Base):
    mode = "all"

    def test_the_spool_resumes_and_partial_writes_are_removed(self) -> None:
        self.segment(0)
        self.segment(10)
        spool_dir = self.dir / "spool"
        (spool_dir / ".tmp" / "half.mp4").write_bytes(b"partial")
        (spool_dir / "orphan.mp4").write_bytes(b"no record")
        (spool_dir / "broken.json").write_text("{")
        again = recording.Spool(spool_dir, 10**9, 86400, self.clock)
        self.assertEqual([i.id for i in again.items()], [i.id for i in self.spooled()])
        self.assertEqual(len(again.items()), 2)
        self.assertFalse((spool_dir / "orphan.mp4").exists())
        self.assertEqual(list((spool_dir / ".tmp").iterdir()), [])
        self.assertFalse((spool_dir / "broken.json").exists())

    def test_cache_leftovers_move_to_the_spool_on_restart_and_strays_are_removed(self) -> None:
        self.build()
        self.manager.policies["cam01"] = RecordingPolicy("motion", 5, 5)
        seg = self.cached(0)
        stray = self.dir / "cache" / "cam01" / "stray.mp4"
        stray.write_bytes(b"x")
        self.build()
        self.assertEqual([i.id for i in self.spooled()], [seg.id], "keep every segment while detection is not built")
        self.assertFalse(seg.path.exists())
        self.assertFalse(seg.path.with_suffix(".json").exists())
        self.assertFalse(stray.exists())
        self.assertEqual(self.manager.state()["cache"]["segments"], 0)
        self.assertEqual(self.manager.drain(), 1)

    def test_a_leftover_for_a_camera_no_longer_configured_is_dropped_not_spooled(self) -> None:
        # A spool item for an unknown camera would be held by storage's transient unknown_camera answer,
        # and the drain stops at it. The restart applies the same gate as a new segment.
        self.build()
        gone = self.cached(0, camera="cam09")
        kept = self.cached(10)
        self.build()   # the new manager is configured for cam01 only
        self.assertEqual([i.id for i in self.spooled()], [kept.id])
        self.assertFalse(gone.path.exists())
        self.assertFalse(gone.path.with_suffix(".json").exists())
        self.assertEqual(self.manager.stats.refused, 1)
        self.assertEqual(self.manager.drain(), 1)
        self.assertEqual(list(self.fake.store), [kept.id], "the upload is not held back by the dropped leftover")

    def test_an_item_survives_a_restart_and_is_delivered_once(self) -> None:
        self.segment(0)
        self.build()
        self.assertEqual(self.manager.drain(), 1)
        self.assertEqual(len(self.fake.store), 1)


class Activity(Base):
    mode = "motion"

    def mark(self, start: int, end: int, kind: str = "motion", detail: dict | None = None) -> None:
        self.manager.mark_active("cam01", T0 + timedelta(seconds=start), T0 + timedelta(seconds=end), kind, detail)

    def test_a_window_is_sent_and_a_growing_window_is_resent_with_a_higher_revision(self) -> None:
        self.mark(0, 5)
        self.assertEqual(self.manager.drain_activity(), 1)
        (window,) = self.fake.activity.values()
        self.assertEqual((window["revision"], window["kind"], window["end_utc"]), (1, "motion", "2026-01-01T10:00:05.000Z"))
        self.assertEqual(window["camera_id"], "cam01")
        self.assertEqual(set(window) - {"camera_id"}, {"window_id", "revision", "kind", "start_utc", "end_utc"})
        self.assertEqual(self.manager.drain_activity(), 0, "nothing changed, nothing is sent")
        self.mark(0, 5)
        self.assertEqual(self.manager.drain_activity(), 0, "the same report does not raise the revision")
        self.mark(3, 9)
        self.assertEqual(self.manager.drain_activity(), 1)
        (window,) = self.fake.activity.values()
        self.assertEqual((window["revision"], window["end_utc"]), (2, "2026-01-01T10:00:09.000Z"))
        self.assertEqual(self.manager.state()["activity"], {"pending": 0, "sent": 2, "rejected": 0, "dropped": 0})

    def test_label_and_event_id_come_from_the_detail(self) -> None:
        self.mark(0, 5, "event", {"objects": [{"label": "person", "score": 0.9}],
                                  "event_ids": ["01930000-0000-7000-8000-0000000000aa"]})
        self.mark(20, 25, "object", {"objects": ["Not A Label"]})
        self.manager.drain_activity()
        by_kind = {w["kind"]: w for w in self.fake.activity.values()}
        self.assertEqual(by_kind["event"]["label"], "person")
        self.assertEqual(by_kind["event"]["event_id"], "01930000-0000-7000-8000-0000000000aa")
        self.assertNotIn("label", by_kind["object"])

    def test_windows_wait_while_storage_is_away_and_survive_a_restart(self) -> None:
        self.fake.online = False
        self.mark(0, 5)
        self.mark(30, 35)
        self.assertEqual(self.manager.drain_activity(), 0)
        self.assertEqual(self.manager.state()["activity"]["pending"], 2)
        self.assertIn("activity upload failed", self.manager.state()["last_error"])
        self.build()
        self.assertEqual(self.manager.state()["activity"]["pending"], 2)
        self.fake.online = True
        self.assertEqual(self.manager.drain_activity(), 2)
        self.assertEqual(len(self.fake.activity), 2)
        self.build()
        self.assertEqual(self.manager.state()["activity"]["pending"], 0, "acknowledged windows stay acknowledged")

    def test_a_refused_report_is_dropped_and_counted_not_resent_forever(self) -> None:
        self.mark(0, 5)

        def refuse(*_args):
            raise uploader.UploadRejected("storage answered 400")
        self.fake.post_activity = refuse
        self.manager.drain_activity()
        self.assertEqual(self.manager.state()["activity"], {"pending": 0, "sent": 0, "rejected": 1, "dropped": 0})

    def test_reports_are_batched_per_camera(self) -> None:
        self.manager.policies["cam02"] = self.manager.policies["cam01"]
        for index in range(recording.BATCH + 3):
            self.mark(index * 10, index * 10 + 2)
        self.manager.mark_active("cam02", T0, T0 + timedelta(seconds=1))
        self.assertEqual(self.manager.drain_activity(), recording.BATCH + 4)
        self.assertEqual(len(self.fake.activity_reports), 3)
        self.assertEqual(len(set(self.fake.activity_reports)), 3, "every report has its own id")

    def test_the_outbox_forgets_old_windows_and_counts_unsent_ones(self) -> None:
        self.build(outbox_max_age_seconds=3600)
        self.mark(0, 5)
        self.manager.drain_activity()
        self.mark(100, 105)
        self.clock.now = T0 + timedelta(hours=2)
        self.manager.outbox.enforce(self.clock.now)
        self.assertEqual(list((self.dir / "spool" / "activity").glob("*.json")), [])
        self.assertEqual(self.manager.outbox.dropped, 1, "only the unsent window counts as lost")

    def test_the_outbox_byte_bound_drops_acknowledged_windows_first(self) -> None:
        self.build(outbox_max_bytes=700)
        self.mark(0, 5)
        self.manager.drain_activity()
        for index in range(1, 6):
            self.mark(index * 100, index * 100 + 5)
        files = list((self.dir / "spool" / "activity").glob("*.json"))
        self.assertLess(len(files), 6)
        self.assertGreaterEqual(self.manager.outbox.pending(), 1)

    def test_a_mode_decision_still_uses_the_same_windows_for_cached_segments(self) -> None:
        self.cached(0)
        self.mark(2, 4)
        self.at(30)
        (item,) = self.spooled()
        self.assertEqual(item.kind, "clip")

    def test_in_fallback_the_same_windows_leave_the_segment_a_segment(self) -> None:
        self.enter_local_mode()
        self.segment(0)
        self.mark(2, 4)
        self.at(30)
        (item,) = self.spooled()
        self.assertEqual(item.kind, "segment", "fallback keeps every mode's footage as segments")


class Coverage(Base):
    def test_cache_and_spool_make_one_coverage_with_gaps(self) -> None:
        self.manager.policies["cam01"] = RecordingPolicy("all", 5, 5)
        self.segment(0)
        self.segment(10)
        self.segment(60)
        self.enter_local_mode()
        self.segment(70)    # fallback: spooled, the same as mode all
        covered, gaps = self.manager.coverage("cam01")
        self.assertEqual([((a - T0).seconds, (b - T0).seconds) for a, b in covered], [(0, 20), (60, 80)])
        self.assertEqual([((a - T0).seconds, (b - T0).seconds) for a, b in gaps], [(20, 60)])
        self.assertEqual(self.manager.coverage("cam02"), ([], []))


class Ingest(unittest.TestCase):
    def setUp(self) -> None:
        synthetic.require_ffmpeg(self)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.clock = Clock()
        spool = recording.Spool(self.dir / "spool", 10**9, 86400, self.clock)
        self.manager = recording.RecordingManager(
            node_id="vision-main", producer_id=PRODUCER, policies={"cam01": RecordingPolicy("all", 5, 5)},
            cache_dir=self.dir / "cache", spool=spool, uploader=FakeUploader(), cache_max_bytes=10**9,
            cache_max_age_seconds=600, headroom_seconds=3600, fallback_after_seconds=120, clock=self.clock)
        self.spool = spool

    def test_the_window_comes_from_the_close_time_and_the_measured_duration(self) -> None:
        path = synthetic.make_fragmented_mp4(self.dir / "in.mp4", seconds=3.0)
        closed = T0 + timedelta(seconds=100)
        segment = self.manager.ingest("cam01", path, closed)
        self.assertEqual(segment.end, closed)
        self.assertAlmostEqual((segment.end - segment.start).total_seconds(), 3.0, delta=0.3)
        (item,) = self.spool.items()
        self.assertEqual(item.kind, "segment")
        self.assertEqual(item.metadata["end_utc"], "2026-01-01T10:01:40.000Z")
        self.assertGreater(item.metadata["init_byte_length"], 0)

    def test_a_file_that_does_not_probe_is_refused_and_removed(self) -> None:
        path = self.dir / "bad.mp4"
        path.write_bytes(b"not media")
        self.assertIsNone(self.manager.ingest("cam01", path, T0))
        self.assertFalse(path.exists())
        self.assertEqual(self.manager.state()["refused"], 1)
        self.assertEqual(self.spool.items(), [])

    def test_a_camera_without_a_policy_is_refused(self) -> None:
        path = synthetic.make_fragmented_mp4(self.dir / "in.mp4", seconds=2.0)
        self.assertIsNone(self.manager.ingest("cam09", path, T0))


class MissingSpoolFile(Base):
    mode = "all"

    def test_a_failed_put_does_not_start_the_storage_outage_timer(self) -> None:
        self.segment(0)
        self.fake.lose_answer_next = 1
        self.assertEqual(self.manager.drain(), 0)
        self.assertIsNone(self.manager.down_since, "only failed health checks establish storage outage time")

    def test_a_missing_first_item_is_skipped_and_the_second_still_uploads(self) -> None:
        self.segment(0)
        self.segment(10)
        first, second = self.spooled()
        first.path.unlink()
        with self.assertLogs("picket_vision.recording", "WARNING"):
            self.assertEqual(self.manager.drain(), 1)
        self.assertEqual(self.spooled(), [], "the missing item's record is dropped with it")
        self.assertNotIn(first.id, self.fake.store)
        self.assertEqual(list(self.fake.store), [second.id])
        state = self.manager.state()
        self.assertEqual((state["spool"]["missing"], state["uploaded"]), (1, 1))
        self.assertEqual(state["last_error"], "spooled file missing")

    def test_a_missing_item_is_logged_with_its_id_and_camera_but_not_its_path(self) -> None:
        self.segment(0)
        first = self.spooled()[0]
        first.path.unlink()
        with self.assertLogs("picket_vision.recording", "WARNING") as logs:
            self.manager.drain()
        self.assertEqual(len(logs.records), 1)
        message = logs.output[0]
        self.assertIn(first.id, message)
        self.assertIn("cam01", message)
        self.assertNotIn(str(self.dir), message, "the warning names the item, not its path")

    def test_a_missing_item_is_not_a_link_failure(self) -> None:
        self.segment(0)
        self.segment(10)
        first, _ = self.spooled()
        first.path.unlink()
        with self.assertLogs("picket_vision.recording", "WARNING"):
            self.manager.drain()
        self.assertIsNone(self.manager.down_since, "only a real link error marks storage down")
        self.assertFalse(self.manager.fallback_active)
        self.assertNotIn("storage-unreachable", [key for key, _ in self.manager.conditions(self.clock.now)])


class FallbackKeepsEveryMode(Base):
    """Detection is not built. In local fallback no mode can judge a segment, so every mode keeps it."""
    mode = "motion"
    local = True

    def test_motion_fallback_with_zero_activity_windows_keeps_every_segment(self) -> None:
        self.segment(0)
        self.segment(10)
        self.assertEqual(self.manager.active, {}, "no activity window exists")
        self.at(200)    # past end + pre + decision grace: the mode would have dropped both by now
        self.assertEqual([item.kind for item in self.spooled()], ["segment", "segment"])
        state = self.manager.state()
        self.assertEqual((state["dropped_by_mode"], state["cache"]["segments"]), (0, 0))
        self.assertTrue(state["local_mode_active"], "the fallback itself is still raised")

    def test_events_fallback_with_zero_activity_windows_keeps_every_segment(self) -> None:
        self.manager.policies["cam01"] = RecordingPolicy("events", 5, 5)
        self.segment(0)
        self.at(200)
        self.assertEqual([item.kind for item in self.spooled()], ["segment"])
        self.assertEqual(self.manager.state()["dropped_by_mode"], 0)


if __name__ == "__main__":
    unittest.main()
