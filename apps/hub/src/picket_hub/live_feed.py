"""Shared SD and HD live feeds for Media Source Extensions.

The storage node streams each camera profile as fragmented MP4 in real time. This module reads each
profile once per camera and hands the same fragments to every viewer, who plays them with Media
Source Extensions a fraction of a second behind the camera. When Hub uses a direct RTSP fallback,
one FFmpeg process creates the fragmented MP4 stream for the shared profile.

A viewer gets the initial segment (`ftyp` and `moov`), then fragments from the first one that
starts on a keyframe, so its decoder never starts in the middle of a picture. A viewer that falls
behind is dropped rather than buffered without limit; its player reconnects. SD remains open and
reconnects after a source failure. HD stays open for its configured idle period after the last
viewer leaves. Storage MP4 bytes pass through unchanged.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from dataclasses import dataclass, field
from typing import Iterator

import httpx

from .storage_client import StorageStatus, StorageUnavailable

log = logging.getLogger("picket_hub.live_feed")

MAX_BOX_BYTES = 16 * 1024 * 1024    # no sane fragment is larger; more means the stream is corrupt
# The restreamer sends each picture and each sound packet as its own fragment: a 15 fps camera with
# AAC at 48 kHz makes about 62 per second, and a keyframe group of 4 s is about 250 of them.
MAX_GOP_FRAGMENTS = 2048
QUEUE_FRAGMENTS = MAX_GOP_FRAGMENTS + 1536   # a whole group, then about 25 s before a slow viewer is dropped
MAX_GOP_BYTES = 32 * 1024 * 1024
RECONNECT_BACKOFF_SECONDS = 5.0
MAX_RECONNECT_SECONDS = 60.0        # a source that stays down is asked again at most this far apart
NON_SYNC = 0x10000                  # sample_is_non_sync_sample, in the ISO sample flags


class FeedUnavailable(Exception):
    """The node's stream cannot be read or never produced an initial segment."""


@dataclass
class FeedInput:
    response: object
    source: str = "storage"
    degraded_reason: str | None = None
    failure_reason: str | None = None
    fallback_failure_reason: str | None = None


def split_boxes(buffer: bytearray) -> Iterator[tuple[bytes, bytes]]:
    """Complete top-level boxes at the front of `buffer`, as (type, whole box). They are removed
    from the buffer. A box that is not valid raises ValueError."""
    while len(buffer) >= 8:
        size = int.from_bytes(buffer[0:4], "big")
        if size < 8 or size > MAX_BOX_BYTES:
            raise ValueError("not an MP4 box")
        if len(buffer) < size:
            return
        kind = bytes(buffer[4:8])
        box = bytes(buffer[:size])
        del buffer[:size]
        yield kind, box


def _children(data: bytes, start: int, end: int) -> Iterator[tuple[bytes, int, int]]:
    position = start
    while position + 8 <= end:
        size = int.from_bytes(data[position:position + 4], "big")
        if size < 8 or position + size > end:
            return
        yield data[position + 4:position + 8], position + 8, position + size
        position += size


def video_track(moov: bytes) -> int | None:
    """The ID of the first video track in a `moov` box, or None when there is none."""
    for kind, start, end in _children(moov, 8, len(moov)):
        if kind != b"trak":
            continue
        track, video = None, False
        for inner, s, e in _children(moov, start, end):
            if inner == b"tkhd" and e - s >= 24:
                at = s + (20 if moov[s] == 1 else 12)     # the times before the ID are longer in version 1
                track = int.from_bytes(moov[at:at + 4], "big")
            elif inner == b"mdia":
                video = any(name == b"hdlr" and moov[hs + 8:hs + 12] == b"vide"
                            for name, hs, _ in _children(moov, s, e))
        if video and track is not None:
            return track
    return None


def starts_with_sync_sample(moof: bytes, track: int | None = None) -> bool:
    """Whether the first sample of `track` in a `moof` box is a keyframe. False when the box has no
    sample of that track or it cannot be told. Every sound packet is a sync sample, so a stream with
    sound needs its video track named; without a name the first track in the box counts."""
    for kind, start, end in _children(moof, 8, len(moof)):
        if kind != b"traf":
            continue
        if track is not None and not any(
                inner == b"tfhd" and int.from_bytes(moof[s + 4:s + 8], "big") == track
                for inner, s, _ in _children(moof, start, end)):
            continue
        default_flags = first_flags = None
        for inner, s, e in _children(moof, start, end):
            body = moof[s:e]
            if inner == b"tfhd" and len(body) >= 8:
                flags = int.from_bytes(body[1:4], "big")
                at = 8 + (8 if flags & 0x1 else 0) + (4 if flags & 0x2 else 0)
                at += (4 if flags & 0x8 else 0) + (4 if flags & 0x10 else 0)
                if flags & 0x20 and len(body) >= at + 4:
                    default_flags = int.from_bytes(body[at:at + 4], "big")
            elif inner == b"trun" and len(body) >= 8:
                flags = int.from_bytes(body[1:4], "big")
                at = 8 + (4 if flags & 0x1 else 0)
                if flags & 0x4 and len(body) >= at + 4:
                    first_flags = int.from_bytes(body[at:at + 4], "big")
                elif flags & 0x400:
                    at += (4 if flags & 0x100 else 0) + (4 if flags & 0x200 else 0)
                    if len(body) >= at + 4:
                        first_flags = int.from_bytes(body[at:at + 4], "big")
        chosen = first_flags if first_flags is not None else default_flags
        if chosen is not None:
            return not chosen & NON_SYNC
    return False


@dataclass(eq=False)
class Subscriber:
    queue: asyncio.Queue = field(default_factory=lambda: asyncio.Queue(QUEUE_FRAGMENTS))
    started: bool = False        # a keyframe fragment has been queued
    closed: bool = False         # dropped for lagging, or the stream ended


@dataclass(eq=False)
class Feed:
    camera_id: str
    profile: str = "hd"
    init: bytes = b""
    ended: bool = False
    reaper: asyncio.Task | None = None
    idle_since: float = 0.0
    waiting: int = 0                            # viewers that asked and wait for the initial segment
    gop: list = field(default_factory=list)     # fragments since the last keyframe, for a viewer who joins now
    gop_bytes: int = 0
    source: str = "storage"
    degraded_reason: str | None = None
    failure_reason: str | None = None
    fallback_failure_reason: str | None = None
    last_start: float = 0.0
    subscribers: set = field(default_factory=set)
    task: asyncio.Task | None = None
    ready: asyncio.Event = field(default_factory=asyncio.Event)

    def publish(self, fragment: bytes, keyframe: bool) -> None:
        if keyframe:
            if len(fragment) <= MAX_GOP_BYTES:
                self.gop = [fragment]
                self.gop_bytes = len(fragment)
                self.ready.set()
            else:
                self.gop.clear()
                self.gop_bytes = 0
                self.ready.clear()
        elif self.gop:
            if len(self.gop) >= MAX_GOP_FRAGMENTS or self.gop_bytes + len(fragment) > MAX_GOP_BYTES:
                self.gop.clear()
                self.gop_bytes = 0
                self.ready.clear()
            else:
                self.gop.append(fragment)
                self.gop_bytes += len(fragment)
        for sub in list(self.subscribers):
            if sub.closed:
                continue
            if not sub.started:
                if not keyframe:
                    continue
                sub.started = True
            try:
                sub.queue.put_nowait(fragment)
            except asyncio.QueueFull:
                sub.closed = True    # too slow to follow live; its player reconnects

    def finish(self) -> None:
        self.ended = True
        self.ready.set()
        for sub in self.subscribers:
            sub.closed = True
            with contextlib.suppress(asyncio.QueueFull):
                sub.queue.put_nowait(b"")    # wakes a viewer that is waiting


class FeedSet:
    """One reader of each camera profile, shared by its viewers."""

    def __init__(self, storage, start_timeout: float, linger: float = 0.0) -> None:
        self.storage = storage
        self.start_timeout = start_timeout
        self.linger = linger      # seconds a feed with no viewer stays open, so the next one starts at once
        self.feeds: dict[tuple[str, str], Feed] = {}
        self.linger_by_profile = {"sd": linger, "hd": linger}
        self.never_stop_hd = False
        self._lock = asyncio.Lock()
        self.reconnect_seconds = 5.0
        self.warm_tasks: dict[tuple[str, str], asyncio.Task] = {}
        self.recovery: dict[tuple[str, str], asyncio.Task] = {}   # one retry loop per profile kept open

    def set_linger(self, profile: str, seconds: float) -> None:
        if profile not in ("sd", "hd") or seconds < 0:
            raise ValueError("invalid profile linger")
        self.linger_by_profile[profile] = seconds
        if profile == "hd":
            self.never_stop_hd = seconds == 0
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        for feed in list(self.feeds.values()):
            if feed.profile == profile and feed.ended and self._kept(profile):
                self.keep(feed.camera_id, profile)
            if feed.profile != profile or feed.subscribers or feed.waiting:
                continue
            feed.idle_since = loop.time() if seconds > 0 and not feed.ended else 0.0
            if feed.reaper is not None and not feed.reaper.done():
                feed.reaper.cancel()
            if profile != "sd" and seconds > 0 and not feed.ended:
                feed.reaper = loop.create_task(self._reap(feed))

    def state(self, camera_id: str, profile: str) -> str:
        feed = self.feeds.get((camera_id, profile))
        if feed is None:
            return "idle"
        if feed.ended:
            return "unavailable"
        return "ready" if feed.init and feed.gop else "starting"

    async def subscribe(self, camera_id: str, profile: str = "hd") -> tuple[Feed, Subscriber]:
        """Joins the camera's feed, starting it when nobody has. Raises FeedUnavailable."""
        if profile not in ("sd", "hd"):
            raise ValueError("profile must be sd or hd")
        key = (camera_id, profile)
        async with self._lock:
            feed = self.feeds.get(key)
            if feed is not None and feed.ended:
                remaining = feed.last_start + RECONNECT_BACKOFF_SECONDS - asyncio.get_running_loop().time()
                if profile == "hd" and remaining > 0:   # SD is the first picture: a viewer never waits for a retry
                    raise FeedUnavailable("the profile is waiting before its next start")
                feed = None
            if feed is None:
                feed = self.feeds[key] = Feed(camera_id, profile)
                feed.last_start = asyncio.get_running_loop().time()
                feed.task = asyncio.create_task(self._read(feed), name=f"live-feed-{camera_id}-{profile}")
            feed.waiting += 1
            feed.idle_since = 0.0
        ready = False
        timed_out = False
        try:
            await asyncio.wait_for(feed.ready.wait(), self.start_timeout)
            ready = True
        except asyncio.TimeoutError:
            timed_out = True
        finally:
            feed.waiting -= 1
            if not ready:
                await asyncio.shield(self._release(feed))
        if timed_out:
            raise FeedUnavailable("no video from the node in time") from None
        if feed.failure_reason:
            await self._release(feed)
            raise FeedUnavailable(feed.failure_reason)
        if not feed.init:
            await self._release(feed)
            raise FeedUnavailable("the node's stream has no initial segment")
        if not feed.gop:
            await self._release(feed)
            raise FeedUnavailable("the node's stream has no keyframe")
        # Joined and filled in one step: the viewer starts on the keyframe the camera sent last, so
        # the picture appears at once, and its player skips ahead to the live edge.
        sub = Subscriber(started=bool(feed.gop))
        try:
            for fragment in feed.gop:
                sub.queue.put_nowait(fragment)
        except asyncio.QueueFull:
            await self._release(feed)
            raise FeedUnavailable("the cached keyframe group is too large") from None
        feed.subscribers.add(sub)
        return feed, sub

    async def warm(self, camera_id: str, profile: str) -> bool:
        """Start a shared profile pool and leave it ready under its normal idle policy."""
        try:
            feed, sub = await self.subscribe(camera_id, profile)
        except FeedUnavailable:
            return False
        await self.unsubscribe(feed, sub)
        return True

    def schedule_warm(self, camera_id: str, profile: str) -> asyncio.Task:
        key = (camera_id, profile)
        task = self.warm_tasks.get(key)
        if task is not None and not task.done():
            return task
        task = asyncio.create_task(self.warm(camera_id, profile), name=f"live-{profile}-warm-{camera_id}")
        self.warm_tasks[key] = task
        task.add_done_callback(lambda done, key=key: self.warm_tasks.pop(key, None)
                               if self.warm_tasks.get(key) is done else None)
        return task

    async def unsubscribe(self, feed: Feed, sub: Subscriber) -> None:
        feed.subscribers.discard(sub)
        await self._release(feed)

    async def _release(self, feed: Feed) -> None:
        """Stops the feed when nobody is on it and nobody is waiting to join."""
        if feed.subscribers or feed.waiting:
            return
        if feed.ended:
            return                         # keep its failure state and cooldown for the next viewer
        linger = self.linger_by_profile[feed.profile]
        if not feed.ended and ((feed.profile == "sd" and feed.init and feed.gop)
                               or (feed.profile == "hd" and self.never_stop_hd)):
            return                         # SD stays warm; the admin can keep HD warm too
        if linger > 0 and not feed.ended:
            feed.idle_since = asyncio.get_running_loop().time()
            if feed.reaper is None or feed.reaper.done():
                feed.reaper = asyncio.create_task(self._reap(feed))
            return
        async with self._lock:
            if feed.subscribers or feed.waiting or self.feeds.get((feed.camera_id, feed.profile)) is not feed:
                return
            del self.feeds[(feed.camera_id, feed.profile)]
        await self._stop(feed)

    async def _reap(self, feed: Feed) -> None:
        """Closes the feed once it has been without a viewer for `linger` seconds."""
        loop = asyncio.get_running_loop()
        while True:
            linger = self.linger_by_profile[feed.profile]
            wait = feed.idle_since + linger - loop.time()
            if wait > 0:
                await asyncio.sleep(wait)
                continue
            async with self._lock:
                if feed.subscribers or feed.waiting:
                    return                 # a viewer came back; the next release starts a new wait
                if self.feeds.get((feed.camera_id, feed.profile)) is feed:
                    del self.feeds[(feed.camera_id, feed.profile)]
            await self._stop(feed, reaping=True)
            return

    async def forget(self, camera_id: str) -> None:
        for profile in ("sd", "hd"):
            recovery = self.recovery.pop((camera_id, profile), None)
            if recovery is not None:
                recovery.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await recovery
            feed = self.feeds.pop((camera_id, profile), None)
            if feed is not None:
                await self._stop(feed)

    async def close(self) -> None:
        for task in self.warm_tasks.values():
            task.cancel()
        if self.warm_tasks:
            await asyncio.gather(*self.warm_tasks.values(), return_exceptions=True)
        self.warm_tasks.clear()
        for camera_id in {key[0] for key in (*self.feeds, *self.recovery)}:
            await self.forget(camera_id)

    @staticmethod
    async def _stop(feed: Feed, reaping: bool = False) -> None:
        if feed.reaper is not None and not reaping:
            feed.reaper.cancel()
        if feed.task is not None:
            feed.task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await feed.task
        feed.finish()

    async def _read(self, feed: Feed) -> None:
        response = None
        try:
            if callable(self.storage):
                opened = await self.storage(feed.camera_id, feed.profile)
            else:
                opened = await self.storage.open_live(feed.camera_id, feed.profile)
            if isinstance(opened, FeedInput):
                response = opened.response
                feed.source = opened.source
                feed.degraded_reason = opened.degraded_reason
                feed.fallback_failure_reason = opened.failure_reason
            else:
                response = opened
            buffer, init, moof, track = bytearray(), bytearray(), b"", None
            async for chunk in response.aiter_raw():
                buffer += chunk
                for kind, box in split_boxes(buffer):
                    if kind in (b"ftyp", b"moov") and not feed.init:
                        init += box
                        if kind == b"moov":
                            track = video_track(box)
                            if track is None:
                                # A camera that is still starting can send its sound first. Ending
                                # here lets the next viewer open it again; a kept feed would answer
                                # every viewer without a picture.
                                raise FeedUnavailable("the camera stream has no picture")
                            feed.init = bytes(init)
                    elif kind == b"moof":
                        moof = box
                    elif kind == b"mdat" and moof:
                        feed.publish(moof + box, starts_with_sync_sample(moof, track))
                        moof = b""
        except (StorageUnavailable, StorageStatus, httpx.HTTPError, OSError, ValueError) as exc:
            feed.failure_reason = "live profile reader failed"
            log.warning("live feed camera=%s profile=%s ended: %s", feed.camera_id, feed.profile, type(exc).__name__)
        except FeedUnavailable as exc:
            feed.failure_reason = feed.fallback_failure_reason or str(exc)
            log.warning("live feed camera=%s profile=%s ended: %s", feed.camera_id, feed.profile, exc)
        except Exception:
            feed.failure_reason = "live profile reader failed"
            log.exception("live feed camera=%s profile=%s failed unexpectedly", feed.camera_id, feed.profile)
        finally:
            if not feed.gop and feed.fallback_failure_reason and feed.failure_reason is None:
                feed.failure_reason = feed.fallback_failure_reason
            feed.finish()
            if response is not None:
                with contextlib.suppress(Exception):
                    await response.aclose()
            if self._kept(feed.profile) and self.feeds.get((feed.camera_id, feed.profile)) is feed:
                self.keep(feed.camera_id, feed.profile, self.reconnect_seconds)

    def retry_after_ms(self, camera_id: str, profile: str) -> int:
        feed = self.feeds.get((camera_id, profile))
        if feed is None or not feed.ended:
            return 0
        remaining = feed.last_start + RECONNECT_BACKOFF_SECONDS - asyncio.get_running_loop().time()
        return max(1, int(remaining * 1000)) if remaining > 0 else 0

    def _kept(self, profile: str) -> bool:
        """Whether a profile stays open without viewers: SD always, HD when it never idles."""
        return profile == "sd" or self.never_stop_hd

    def keep(self, camera_id: str, profile: str, delay: float = 0.0) -> None:
        """Open a profile that stays open, and retry until its source answers."""
        key = (camera_id, profile)
        running = self.recovery.get(key)
        if running is None or running.done():
            self.recovery[key] = asyncio.create_task(self._recover(key, delay),
                                                     name=f"live-feed-recover-{camera_id}-{profile}")

    async def _recover(self, key: tuple[str, str], delay: float) -> None:
        retry = self.reconnect_seconds
        while True:
            await asyncio.sleep(delay)
            if not self._kept(key[1]):
                return
            async with self._lock:
                feed = self.feeds.get(key)
                if feed is not None and feed.ended:
                    del self.feeds[key]
            await self.warm(*key)
            feed = self.feeds.get(key)
            if feed is not None and feed.init and not feed.ended:
                return                     # when this feed ends, its reader starts a new recovery
            delay, retry = retry, min(retry * 2, MAX_RECONNECT_SECONDS)
