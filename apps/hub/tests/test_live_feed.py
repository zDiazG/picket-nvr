"""Low-latency live video: the node's fragmented MP4 is split into boxes, and a viewer joins on a keyframe."""

import asyncio
import subprocess

import pytest

from picket_hub.live_feed import (QUEUE_FRAGMENTS, FeedSet, FeedUnavailable, split_boxes, starts_with_sync_sample,
                                  video_track)
from picket_hub.storage_client import StorageUnavailable

SECONDS, FPS, GOP = 3, 10, 10


@pytest.fixture(scope="module")
def stream(need_ffmpeg) -> bytes:
    """Three seconds of H.264 with a keyframe every second, in fragments of 100 ms like a live restreamer."""
    out = subprocess.run(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-f", "lavfi", "-i",
         f"testsrc=size=160x120:rate={FPS}", "-t", str(SECONDS), "-c:v", "libx264", "-preset", "ultrafast",
         "-pix_fmt", "yuv420p", "-g", str(GOP), "-f", "mp4", "-movflags",
         "frag_keyframe+empty_moov+default_base_moof", "-frag_duration", "100000", "pipe:1"],
        capture_output=True, check=True)
    return out.stdout


def fragments(data: bytes) -> tuple[bytes, list[tuple[bytes, bool]]]:
    buffer, init, moof, found = bytearray(data), b"", b"", []
    for kind, box in split_boxes(buffer):
        if kind in (b"ftyp", b"moov"):
            init += box
        elif kind == b"moof":
            moof = box
        elif kind == b"mdat":
            found.append((moof + box, starts_with_sync_sample(moof)))
    return init, found


def test_the_stream_splits_into_an_initial_segment_and_fragments_with_one_keyframe_per_second(stream):
    init, found = fragments(stream)
    assert init[4:8] == b"ftyp" and b"moov" in init
    assert len(found) > SECONDS * 2                      # short fragments, not one per keyframe
    assert sum(1 for _, key in found if key) == SECONDS  # only the first fragment of each second is a keyframe
    assert found[0][1] is True


def test_a_box_that_is_not_valid_is_refused():
    with pytest.raises(ValueError):
        list(split_boxes(bytearray(b"\x00\x00\x00\x02junkjunk")))


def test_a_partial_box_waits_for_the_rest(stream):
    buffer = bytearray(stream[:20])
    assert list(split_boxes(buffer)) == []
    assert len(buffer) == 20


class FakeResponse:
    def __init__(self, data: bytes, gate: asyncio.Event | None = None, gate_after: int | None = None) -> None:
        self.data, self.gate, self.gate_after, self.closed = data, gate, gate_after, False

    async def aiter_raw(self, size: int | None = None):
        assert size is None, "a chunk size makes the HTTP client wait until it has that many bytes"
        step = 4096
        gate_after = len(self.data) if self.gate_after is None else self.gate_after
        for at in range(0, gate_after, step):
            yield self.data[at:min(at + step, gate_after)]
            await asyncio.sleep(0)
        if self.gate is not None:
            await self.gate.wait()
        for at in range(gate_after, len(self.data), step):
            yield self.data[at:at + step]
            await asyncio.sleep(0)

    async def aclose(self) -> None:
        self.closed = True


class FakeStorage:
    def __init__(self, response=None, error=None) -> None:
        self.response, self.error, self.opened = response, error, 0
        self.profiles = []

    async def open_live(self, camera_id: str, profile: str = "hd"):
        self.opened += 1
        self.profiles.append((camera_id, profile))
        if self.error:
            raise self.error
        return self.response.get(profile) if isinstance(self.response, dict) else self.response


async def collect(feeds: FeedSet, sub, count: int):
    got = []
    while len(got) < count:
        got.append(await asyncio.wait_for(sub.queue.get(), 5))
    return got


def test_a_viewer_gets_the_init_and_then_starts_on_a_keyframe(stream):
    async def scenario():
        init, _ = fragments(stream)
        gate = asyncio.Event()
        response = FakeResponse(stream, gate)
        feeds = FeedSet(FakeStorage(response), 5)
        feed, sub = await feeds.subscribe("cam01")
        assert feed.init == init
        first = await asyncio.wait_for(sub.queue.get(), 5)
        assert starts_with_sync_sample(first[:int.from_bytes(first[:4], "big")])
        gate.set()
        await feeds.unsubscribe(feed, sub)
        assert response.closed and ("cam01", "hd") not in feeds.feeds

    asyncio.run(scenario())


def test_subscribe_waits_for_the_first_keyframe_after_the_init_segment(stream):
    async def scenario():
        init, _ = fragments(stream)
        gate = asyncio.Event()
        response = FakeResponse(stream, gate, gate_after=len(init))
        feeds = FeedSet(FakeStorage(response), 5)
        subscribe = asyncio.create_task(feeds.subscribe("cam01"))
        while not feeds.feeds.get(("cam01", "hd")) or not feeds.feeds[("cam01", "hd")].init:
            await asyncio.sleep(0)
        feed = feeds.feeds[("cam01", "hd")]
        assert not feed.ready.is_set()
        assert not subscribe.done(), "moov alone must not release a viewer"
        gate.set()
        joined, sub = await subscribe
        assert joined is feed and feed.gop
        first = sub.queue.get_nowait()
        assert starts_with_sync_sample(first[:int.from_bytes(first[:4], "big")])
        await feeds.unsubscribe(feed, sub)

    asyncio.run(scenario())


def test_a_stream_ending_after_init_but_before_any_keyframe_is_unavailable(stream):
    async def scenario():
        init, _ = fragments(stream)
        feeds = FeedSet(FakeStorage(FakeResponse(init)), 1)
        with pytest.raises(FeedUnavailable, match="no keyframe"):
            await feeds.subscribe("cam01")

    asyncio.run(scenario())


def test_two_viewers_share_one_read_of_the_node(stream):
    async def scenario():
        gate = asyncio.Event()
        storage = FakeStorage(FakeResponse(stream, gate))
        feeds = FeedSet(storage, 5)
        a_feed, a = await feeds.subscribe("cam01")
        b_feed, b = await feeds.subscribe("cam01")
        assert a_feed is b_feed and storage.opened == 1
        await feeds.unsubscribe(a_feed, a)
        assert ("cam01", "hd") in feeds.feeds         # one viewer is left, the read goes on
        await feeds.unsubscribe(b_feed, b)
        assert ("cam01", "hd") not in feeds.feeds
        gate.set()

    asyncio.run(scenario())


def test_sd_and_hd_have_independent_shared_feeds(stream):
    async def scenario():
        gate = asyncio.Event()
        storage = FakeStorage({"sd": FakeResponse(stream, gate), "hd": FakeResponse(stream, gate)})
        feeds = FeedSet(storage, 5)
        sd_feed, sd = await feeds.subscribe("cam01", "sd")
        sd_again, sd2 = await feeds.subscribe("cam01", "sd")
        hd_feed, hd = await feeds.subscribe("cam01", "hd")
        assert sd_feed is sd_again and sd_feed is not hd_feed
        assert storage.opened == 2
        assert sorted(storage.profiles) == [("cam01", "hd"), ("cam01", "sd")]
        await feeds.unsubscribe(sd_feed, sd)
        await feeds.unsubscribe(sd_feed, sd2)
        await feeds.unsubscribe(hd_feed, hd)
        gate.set()
        await feeds.close()

    asyncio.run(scenario())


def test_sd_feed_stays_open_after_its_last_viewer(stream):
    async def scenario():
        gate = asyncio.Event()
        storage = FakeStorage(FakeResponse(stream, gate))
        feeds = FeedSet(storage, 5)
        feed, sub = await feeds.subscribe("cam01", "sd")
        await feeds.unsubscribe(feed, sub)
        again, next_sub = await feeds.subscribe("cam01", "sd")
        assert again is feed and storage.opened == 1
        assert not next_sub.queue.empty()
        await feeds.unsubscribe(again, next_sub)
        gate.set()
        await feeds.close()

    asyncio.run(scenario())


def test_a_node_that_cannot_stream_is_unavailable():

    async def scenario():
        feeds = FeedSet(FakeStorage(error=StorageUnavailable("down")), 1)
        with pytest.raises(FeedUnavailable):
            await feeds.subscribe("cam01")

    asyncio.run(scenario())


def test_a_stream_with_sound_only_is_not_kept_for_the_next_viewer(stream):
    """Regression: a camera that was still starting gave its sound first. The feed stayed open without
    a picture and every later viewer was refused until the hub restarted."""
    sound = subprocess.run(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-f", "lavfi", "-i", "sine=frequency=440",
         "-t", "2", "-c:a", "aac", "-f", "mp4", "-movflags", "frag_keyframe+empty_moov+default_base_moof",
         "-frag_duration", "100000", "pipe:1"], capture_output=True, check=True).stdout

    async def scenario():
        gate = asyncio.Event()
        storage = FakeStorage(FakeResponse(sound, gate))
        feeds = FeedSet(storage, 5)
        with pytest.raises(FeedUnavailable, match="no picture"):
            await feeds.subscribe("cam01", "sd")
        storage.response = FakeResponse(stream, gate)
        feed, sub = await feeds.subscribe("cam01", "sd")
        assert video_track(feed.init[feed.init.index(b"moov") - 4:]) is not None
        await feeds.unsubscribe(feed, sub)
        gate.set()
        await feeds.close()

    asyncio.run(scenario())


def test_a_viewer_who_joins_late_is_given_the_current_group_of_pictures_at_once(stream):
    async def scenario():
        gate = asyncio.Event()
        feeds = FeedSet(FakeStorage(FakeResponse(stream, gate)), 5)
        first_feed, first = await feeds.subscribe("cam01")
        await asyncio.sleep(0.05)                      # the whole stream has been read by now
        feed, late = await feeds.subscribe("cam01")
        assert feed is first_feed
        queued = []
        while not late.queue.empty():
            queued.append(late.queue.get_nowait())
        assert queued, "a late viewer waits for nothing"
        assert starts_with_sync_sample(queued[0][:int.from_bytes(queued[0][:4], "big")])
        assert queued == feed.gop                      # from the last keyframe to the newest fragment
        gate.set()
        await feeds.close()

    asyncio.run(scenario())


def test_a_feed_stays_open_for_a_while_after_the_last_viewer_so_the_next_one_starts_at_once(stream):
    async def scenario():
        gate = asyncio.Event()
        storage = FakeStorage(FakeResponse(stream, gate))
        feeds = FeedSet(storage, 5, linger=0.2)
        feed, sub = await feeds.subscribe("cam01")
        await asyncio.sleep(0.05)                           # the reader has the stream's pictures by now
        await feeds.unsubscribe(feed, sub)
        assert ("cam01", "hd") in feeds.feeds               # nobody watches, the read goes on
        again, sub2 = await feeds.subscribe("cam01")
        assert again is feed and storage.opened == 1
        assert not sub2.queue.empty()                       # the current group of pictures, at once
        await feeds.unsubscribe(again, sub2)
        await asyncio.sleep(0.5)
        assert ("cam01", "hd") not in feeds.feeds           # idle for the whole wait: closed
        gate.set()
        await feeds.close()

    asyncio.run(scenario())


def test_reducing_hd_linger_applies_to_an_already_idle_pool(stream):
    async def scenario():
        gate = asyncio.Event()
        storage = FakeStorage(FakeResponse(stream, gate))
        feeds = FeedSet(storage, 5, linger=60)
        feed, sub = await feeds.subscribe("cam01", "hd")
        await feeds.unsubscribe(feed, sub)
        feeds.set_linger("hd", 0.1)
        await asyncio.sleep(0.05)
        assert ("cam01", "hd") in feeds.feeds
        await asyncio.sleep(0.1)
        assert ("cam01", "hd") not in feeds.feeds
        gate.set()
        await feeds.close()

    asyncio.run(scenario())


def test_zero_hd_linger_disables_idle_shutdown(stream):
    async def scenario():
        gate = asyncio.Event()
        feeds = FeedSet(FakeStorage(FakeResponse(stream, gate)), 5)
        feeds.set_linger("hd", 0)
        feed, sub = await feeds.subscribe("cam01", "hd")
        await feeds.unsubscribe(feed, sub)
        await asyncio.sleep(0.05)
        assert feeds.feeds[("cam01", "hd")] is feed
        gate.set()
        await feeds.close()

    asyncio.run(scenario())


def test_never_idle_hd_retries_until_storage_returns(stream):
    async def scenario():
        first_gate, restored_gate = asyncio.Event(), asyncio.Event()
        restored_opened = asyncio.Event()

        class Storage:
            def __init__(self) -> None:
                self.responses = [FakeResponse(stream, first_gate), FakeResponse(b""),
                                  FakeResponse(stream, restored_gate)]
                self.opened = 0

            async def open_live(self, *_):
                response = self.responses[self.opened]
                self.opened += 1
                if self.opened == 3:
                    restored_opened.set()
                return response

        storage = Storage()
        feeds = FeedSet(storage, start_timeout=0.1)
        feeds.reconnect_seconds = 0.01
        feeds.set_linger("hd", 0)
        assert await feeds.warm("cam01", "hd")
        first_gate.set()

        await asyncio.wait_for(restored_opened.wait(), 2)
        feed = feeds.feeds[("cam01", "hd")]
        await asyncio.wait_for(feed.ready.wait(), 2)
        assert feeds.state("cam01", "hd") == "ready"
        assert storage.opened == 3

        restored_gate.set()
        await feeds.close()

    asyncio.run(scenario())


class RestoredStorage:
    """Down for a number of requests, then serves the stream."""
    def __init__(self, stream, gate, failures: int) -> None:
        self.stream, self.gate, self.failures, self.opened = stream, gate, failures, 0
        self.restored = asyncio.Event()

    async def open_live(self, *_):
        self.opened += 1
        if self.opened <= self.failures:
            raise StorageUnavailable("down")
        self.restored.set()
        return FakeResponse(self.stream, self.gate)


def test_sd_retries_through_an_outage_longer_than_one_attempt(stream):
    async def scenario():
        gate = asyncio.Event()
        storage = RestoredStorage(stream, gate, failures=4)
        feeds = FeedSet(storage, start_timeout=2)
        feeds.reconnect_seconds = 0.01
        assert not await feeds.warm("cam01", "sd")
        await asyncio.wait_for(storage.restored.wait(), 5)
        feed = feeds.feeds[("cam01", "sd")]
        await asyncio.wait_for(feed.ready.wait(), 5)
        assert feeds.state("cam01", "sd") == "ready" and storage.opened == 5
        await feeds.close()

    asyncio.run(scenario())


def test_sd_returns_after_its_source_drops_while_a_viewer_watches(stream):
    async def scenario():
        first, second = asyncio.Event(), asyncio.Event()
        responses = [FakeResponse(stream, first), FakeResponse(stream, second)]
        reopened = asyncio.Event()

        class Storage:
            async def open_live(self, *_):
                response = responses.pop(0)
                if not responses:
                    reopened.set()
                return response

        feeds = FeedSet(Storage(), start_timeout=2)
        feeds.reconnect_seconds = 0.01
        feed, sub = await feeds.subscribe("cam01", "sd")
        first.set()
        await feed.task
        await feeds.unsubscribe(feed, sub)
        await asyncio.wait_for(reopened.wait(), 5)
        await asyncio.wait_for(feeds.feeds[("cam01", "sd")].ready.wait(), 5)
        assert feeds.state("cam01", "sd") == "ready"
        await feeds.close()

    asyncio.run(scenario())


def test_forgetting_a_camera_ends_its_retries():
    async def scenario():
        storage = FakeStorage(error=StorageUnavailable("down"))
        feeds = FeedSet(storage, start_timeout=2)
        feeds.reconnect_seconds = 60
        feeds.keep("cam01", "sd")
        while not storage.opened:
            await asyncio.sleep(0)
        recovery = feeds.recovery[("cam01", "sd")]
        await feeds.forget("cam01")
        assert recovery.done() and not feeds.feeds and not feeds.recovery

    asyncio.run(scenario())


class WaitingResponse:
    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.closed = False

    async def aiter_raw(self, size: int | None = None):
        assert size is None
        self.started.set()
        await asyncio.Event().wait()
        yield b""

    async def aclose(self) -> None:
        self.closed = True


def test_cancelled_cold_subscriber_decrements_waiting_and_releases_feed():
    async def run():
        response = WaitingResponse()

        class Storage:
            async def open_live(self, *_):
                return response

        feeds = FeedSet(Storage(), start_timeout=60)
        joining = asyncio.create_task(feeds.subscribe("cam01", "sd"))
        await response.started.wait()
        feed = feeds.feeds[("cam01", "sd")]
        assert feed.waiting == 1

        joining.cancel()
        with pytest.raises(asyncio.CancelledError):
            await joining

        assert feed.waiting == 0
        assert ("cam01", "sd") not in feeds.feeds
        assert response.closed

    asyncio.run(run())


def test_cached_gop_drops_deltas_until_next_keyframe_when_capped(monkeypatch):
    from picket_hub import live_feed
    from picket_hub.live_feed import Feed

    monkeypatch.setattr(live_feed, "MAX_GOP_FRAGMENTS", 2)
    monkeypatch.setattr(live_feed, "MAX_GOP_BYTES", 4)
    feed = Feed("cam01", "sd")
    feed.publish(b"key", True)
    feed.publish(b"d", False)
    assert feed.gop == [b"key", b"d"]
    feed.publish(b"e", False)
    assert feed.gop == [] and feed.gop_bytes == 0
    feed.publish(b"f", False)
    assert feed.gop == []
    feed.publish(b"k", True)
    assert feed.gop == [b"k"] and feed.gop_bytes == 1


def test_cached_gop_byte_cap_drops_until_next_keyframe(monkeypatch):
    from picket_hub import live_feed
    from picket_hub.live_feed import Feed

    monkeypatch.setattr(live_feed, "MAX_GOP_FRAGMENTS", 10)
    monkeypatch.setattr(live_feed, "MAX_GOP_BYTES", 4)
    feed = Feed("cam01", "sd")
    feed.publish(b"key", True)
    feed.publish(b"d", False)
    assert feed.gop_bytes == 4
    feed.publish(b"e", False)
    assert feed.gop == [] and feed.gop_bytes == 0 and not feed.ready.is_set()
    feed.publish(b"f", False)
    assert feed.gop == []
    feed.publish(b"k", True)
    assert feed.gop == [b"k"] and feed.ready.is_set()


def test_subscribe_converts_an_oversized_cache_to_feed_unavailable():
    from picket_hub.live_feed import Feed

    async def run():
        feed = Feed("cam01", "sd", init=b"init")
        # The production cap keeps this path unreachable; guard it against regressions anyway.
        feed.gop = [b"fragment"] * (QUEUE_FRAGMENTS + 1)
        feed.ready.set()
        feeds = FeedSet(FakeStorage(), start_timeout=1)
        feeds.feeds[("cam01", "sd")] = feed
        with pytest.raises(FeedUnavailable, match="cached keyframe group"):
            await feeds.subscribe("cam01", "sd")

    asyncio.run(run())


@pytest.fixture(scope="module")
def stream_with_sound(need_ffmpeg) -> bytes:
    """The stream above with AAC, one track per fragment, the way the restreamer sends it."""
    out = subprocess.run(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin",
         "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000",
         "-f", "lavfi", "-i", f"testsrc=size=160x120:rate={FPS}", "-map", "0:a", "-map", "1:v",
         "-t", str(SECONDS), "-c:a", "aac", "-c:v", "libx264", "-preset", "ultrafast", "-tune", "zerolatency",
         "-pix_fmt", "yuv420p", "-g", str(GOP), "-f", "mp4", "-movflags",
         "frag_every_frame+empty_moov+default_base_moof+separate_moof", "pipe:1"],
        capture_output=True, check=True)
    return out.stdout


def test_a_sound_packet_is_not_a_keyframe(stream_with_sound):
    boxes = list(split_boxes(bytearray(stream_with_sound)))
    track = video_track(next(box for kind, box in boxes if kind == b"moov"))
    assert track == 2
    moofs = [box for kind, box in boxes if kind == b"moof"]
    assert sum(starts_with_sync_sample(moof) for moof in moofs) > SECONDS, "the sound is sync samples too"
    assert sum(starts_with_sync_sample(moof, track) for moof in moofs) == SECONDS


def test_a_viewer_of_a_stream_with_sound_starts_on_the_cached_keyframe(stream_with_sound):
    async def scenario():
        gate = asyncio.Event()
        feeds = FeedSet(FakeStorage(FakeResponse(stream_with_sound, gate)), start_timeout=5)
        try:
            assert await feeds.warm("cam01", "sd")
            await asyncio.sleep(0.2)     # the source is read to its end; the last group is a second long
            feed, sub = await feeds.subscribe("cam01", "sd")
            first = sub.queue.get_nowait()
            track = video_track(feed.init[feed.init.index(b"moov") - 4:])
            assert starts_with_sync_sample(first[:int.from_bytes(first[:4], "big")], track)
            assert sub.queue.qsize() > GOP, "the pictures since that keyframe and their sound follow at once"
        finally:
            gate.set()
            await feeds.close()

    asyncio.run(scenario())
