"""Live video for the browser without HLS segments.

HLS cuts a segment at a keyframe, and the cameras send one every few seconds, so an HLS picture is
always a segment or two behind. The storage node already streams the camera as fragmented MP4 in
real time. This module reads that stream once per camera and hands the same fragments to every
viewer, who plays them with Media Source Extensions a fraction of a second behind the camera.

A viewer gets the initial segment (`ftyp` and `moov`), then fragments from the first one that
starts on a keyframe, so its decoder never starts in the middle of a picture. A viewer that falls
behind is dropped rather than buffered without limit; its player reconnects. The reader stops when
the last viewer leaves. Nothing is decoded or re-encoded here.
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
QUEUE_FRAGMENTS = 256               # about 25 s of a 10 fps camera before a slow viewer is dropped
NON_SYNC = 0x10000                  # sample_is_non_sync_sample, in the ISO sample flags


class FeedUnavailable(Exception):
    """The node's stream cannot be read or never produced an initial segment."""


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


def starts_with_sync_sample(moof: bytes) -> bool:
    """Whether the first sample of a `moof` box is a keyframe. False when it cannot be told."""
    for kind, start, end in _children(moof, 8, len(moof)):
        if kind != b"traf":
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
    init: bytes = b""
    ended: bool = False
    reaper: asyncio.Task | None = None
    idle_since: float = 0.0
    waiting: int = 0                            # viewers that asked and wait for the initial segment
    gop: list = field(default_factory=list)     # fragments since the last keyframe, for a viewer who joins now
    subscribers: set = field(default_factory=set)
    task: asyncio.Task | None = None
    ready: asyncio.Event = field(default_factory=asyncio.Event)

    def publish(self, fragment: bytes, keyframe: bool) -> None:
        if keyframe:
            self.gop = [fragment]
            self.ready.set()
        elif self.gop:
            self.gop.append(fragment)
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
    """One reader of the node's stream per camera, shared by its viewers."""

    def __init__(self, storage, start_timeout: float, linger: float = 0.0) -> None:
        self.storage = storage
        self.start_timeout = start_timeout
        self.linger = linger      # seconds a feed with no viewer stays open, so the next one starts at once
        self.feeds: dict[str, Feed] = {}
        self._lock = asyncio.Lock()

    async def subscribe(self, camera_id: str) -> tuple[Feed, Subscriber]:
        """Joins the camera's feed, starting it when nobody has. Raises FeedUnavailable."""
        async with self._lock:
            feed = self.feeds.get(camera_id)
            if feed is None or feed.ended:
                feed = self.feeds[camera_id] = Feed(camera_id)
                feed.task = asyncio.create_task(self._read(feed), name=f"live-feed-{camera_id}")
            feed.waiting += 1
        try:
            await asyncio.wait_for(feed.ready.wait(), self.start_timeout)
        except asyncio.TimeoutError:
            feed.waiting -= 1
            await self._release(feed)
            raise FeedUnavailable("no video from the node in time") from None
        feed.waiting -= 1
        if not feed.init:
            await self._release(feed)
            raise FeedUnavailable("the node's stream has no initial segment")
        if not feed.gop:
            await self._release(feed)
            raise FeedUnavailable("the node's stream has no keyframe")
        # Joined and filled in one step: the viewer starts on the keyframe the camera sent last, so
        # the picture appears at once, and its player skips ahead to the live edge.
        sub = Subscriber(started=bool(feed.gop))
        for fragment in feed.gop:
            sub.queue.put_nowait(fragment)
        feed.subscribers.add(sub)
        return feed, sub

    async def unsubscribe(self, feed: Feed, sub: Subscriber) -> None:
        feed.subscribers.discard(sub)
        await self._release(feed)

    async def _release(self, feed: Feed) -> None:
        """Stops the feed when nobody is on it and nobody is waiting to join."""
        if feed.subscribers or feed.waiting:
            return
        if self.linger > 0 and not feed.ended:
            feed.idle_since = asyncio.get_running_loop().time()
            if feed.reaper is None or feed.reaper.done():
                feed.reaper = asyncio.create_task(self._reap(feed))
            return
        async with self._lock:
            if feed.subscribers or feed.waiting or self.feeds.get(feed.camera_id) is not feed:
                return
            del self.feeds[feed.camera_id]
        await self._stop(feed)

    async def _reap(self, feed: Feed) -> None:
        """Closes the feed once it has been without a viewer for `linger` seconds."""
        loop = asyncio.get_running_loop()
        while True:
            wait = feed.idle_since + self.linger - loop.time()
            if wait > 0:
                await asyncio.sleep(wait)
                continue
            async with self._lock:
                if feed.subscribers or feed.waiting:
                    return                 # a viewer came back; the next release starts a new wait
                if self.feeds.get(feed.camera_id) is feed:
                    del self.feeds[feed.camera_id]
            await self._stop(feed, reaping=True)
            return

    async def forget(self, camera_id: str) -> None:
        feed = self.feeds.pop(camera_id, None)
        if feed is not None:
            await self._stop(feed)

    async def close(self) -> None:
        for camera_id in list(self.feeds):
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
            response = await self.storage.open_live(feed.camera_id)
            buffer, init, moof = bytearray(), bytearray(), b""
            async for chunk in response.aiter_raw():
                buffer += chunk
                for kind, box in split_boxes(buffer):
                    if kind in (b"ftyp", b"moov") and not feed.init:
                        init += box
                        if kind == b"moov":
                            feed.init = bytes(init)
                    elif kind == b"moof":
                        moof = box
                    elif kind == b"mdat" and moof:
                        feed.publish(moof + box, starts_with_sync_sample(moof))
                        moof = b""
        except (StorageUnavailable, StorageStatus, httpx.HTTPError, OSError, ValueError) as exc:
            log.warning("live feed camera=%s ended: %s", feed.camera_id, type(exc).__name__)
        finally:
            feed.finish()
            if response is not None:
                with contextlib.suppress(Exception):
                    await response.aclose()
