"""Archive playback: turns storage coverage into a playlist over the stored fMP4 segments.

Storage keeps one fragmented MP4 per segment, each with its own initialization part (an empty
`moov`) followed by `moof`/`mdat` fragments. Every segment starts at a keyframe and carries its own
timestamps, so the segments are independent: the HLS playlist gives each one its own
`EXT-X-MAP` byte range and an `EXT-X-DISCONTINUITY`. The hub reads the first bytes of a segment
once to find where the initialization ends and caches the answer, because a segment never changes.

Storage coverage lists the media IDs of a recorded interval in time order. Current answers also
carry `segments`, the real start and length of each of those media and whether its audio covers
its picture (`audio_complete`, see the contract's `IntervalSegment`). The hub uses them as they
are. An answer without `segments` or without `audio_complete` comes from an older node: its
segments count as complete audio, which is how they play today.

Audio runs. A browser source buffers only the time that every track of a playlist covers, and it
cannot switch the set of tracks inside one playlist. A playlist therefore plays one run of
consecutive segments of one audio class: complete audio (played as stored, with byte ranges), or
video only (no audio track, or incomplete audio). A video-only segment's initialization drops its
audio track, and its media is served by the hub with the audio fragments removed (`video_fragments`).
The playlist ends with `#EXT-X-PICKET-NEXT`, the start of the first segment after the run, when the
window has more segments; the client requests a new playlist from there.
"""

from __future__ import annotations

import asyncio
import math
import struct
from collections import OrderedDict
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from . import mp4
from .storage_client import StorageClient, StorageStatus, StorageUnavailable

MAX_PLAYLIST_SPAN = timedelta(hours=24)
COVERAGE_PADDING = timedelta(hours=1)
PREFIX_BYTES = 64 * 1024
MAX_INIT_BYTES = 1024 * 1024
MAX_COVERAGE_PAGES = 40
MAX_SEGMENTS = 2000
LAYOUT_CACHE = 20_000
FETCH_CONCURRENCY = 8
MAX_FRAGMENT_BYTES = 64 * 1024 * 1024   # one moof of a segment; a larger box is not read by this hub


class MediaFormatError(ValueError):
    """The file is not a fragmented MP4 this hub can address."""


def parse_utc(text: str) -> datetime:
    moment = datetime.fromisoformat(text)
    if moment.tzinfo is None:
        raise ValueError("a time needs a zone")
    return moment.astimezone(timezone.utc)


def format_utc(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def init_length(prefix: bytes) -> int | None:
    """Byte length of the initialization part (everything before the first `moof`), or None when
    `prefix` is too short to tell. Raises MediaFormatError for something that is not fragmented MP4."""
    offset, seen_moov = 0, False
    while True:
        if offset + 8 > len(prefix):
            return None
        size, kind = struct.unpack(">I4s", prefix[offset:offset + 8])
        header = 8
        if size == 1:
            if offset + 16 > len(prefix):
                return None
            size = struct.unpack(">Q", prefix[offset + 8:offset + 16])[0]
            header = 16
        if size < header:
            raise MediaFormatError("a box has an impossible size")
        if kind == b"moof":
            if not seen_moov:
                raise MediaFormatError("a fragment comes before the initialization")
            return offset
        if kind == b"moov":
            seen_moov = True
        if kind == b"mdat" and not seen_moov:
            raise MediaFormatError("the file is not fragmented")
        offset += size


@dataclass(frozen=True)
class Layout:
    init: int                      # length of the stored initialization part
    size: int                      # length of the stored file
    init_bytes: bytes              # the stored initialization part
    audio_tracks: frozenset[int]   # track IDs of the audio tracks it declares


@dataclass(frozen=True)
class Entry:
    media_id: str
    start: datetime
    end: datetime
    layout: Layout
    audio: str                     # "none", "complete" or "incomplete" (see audio_state)

    @property
    def seconds(self) -> float:
        return (self.end - self.start).total_seconds()


def audio_state(segment: dict) -> str:
    """How the audio of a coverage segment stands: "complete", "incomplete", or "none" when the segment
    has no audio track (`audio_complete` null). A segment without the field counts as complete, as
    clients read a missing `audio_complete`."""
    if "audio_complete" not in segment:
        return "complete"
    value = segment["audio_complete"]
    if value is None:
        return "none"
    return "complete" if value else "incomplete"


def is_video_only(entry: Entry) -> bool:
    """A segment plays video only unless its audio covers its picture."""
    return entry.audio != "complete"


def runs(entries: list[Entry]) -> list[list[Entry]]:
    """Consecutive entries of one audio class (see the module note). Boundaries fall on segment
    boundaries only, and every run has at least one segment."""
    found: list[list[Entry]] = []
    for entry in entries:
        if found and is_video_only(found[-1][-1]) == is_video_only(entry):
            found[-1].append(entry)
        else:
            found.append([entry])
    return found


def video_init(layout: Layout) -> bytes:
    """The initialization part without its audio tracks, as the video-only window declares it."""
    if not layout.audio_tracks:
        return layout.init_bytes
    return mp4.without_tracks(layout.init_bytes, set(layout.audio_tracks))


class _Reader:
    """The bytes of an upstream stream, taken in order. It holds one chunk beyond what it is asked for."""

    def __init__(self, chunks: AsyncIterator[bytes]) -> None:
        self.chunks = chunks
        self.buffer = bytearray()
        self.done = False

    async def fill(self, need: int) -> bool:
        while len(self.buffer) < need and not self.done:
            try:
                self.buffer += await self.chunks.__anext__()
            except StopAsyncIteration:
                self.done = True
        return len(self.buffer) >= need

    def take(self, count: int) -> bytes:
        taken = bytes(self.buffer[:count])
        del self.buffer[:count]
        return taken


async def video_fragments(chunks: AsyncIterator[bytes], drop: set[int]) -> AsyncIterator[bytes]:
    """The fragments of one segment (everything after its initialization part), with the fragments of
    the tracks in `drop` removed. Each moof is rewritten (mp4.drop_tracks_from_moof); every other box
    passes through as it arrives. Memory holds one moof and one chunk at a time."""
    reader = _Reader(chunks)
    while True:
        if not await reader.fill(8):
            if reader.buffer:
                raise MediaFormatError("the segment ends inside a box")
            return
        size, kind = struct.unpack(">I4s", bytes(reader.buffer[:8]))
        header = 8
        if size == 1:
            if not await reader.fill(16):
                raise MediaFormatError("the segment ends inside a box")
            size = struct.unpack(">Q", bytes(reader.buffer[8:16]))[0]
            header = 16
        if 0 < size < header:
            raise MediaFormatError("a box has an impossible size")
        if kind == b"moof":
            if size == 0 or size > MAX_FRAGMENT_BYTES:
                raise MediaFormatError("a fragment is not of a size this hub rewrites")
            if not await reader.fill(size):
                raise MediaFormatError("the segment ends inside a fragment")
            try:
                yield mp4.drop_tracks_from_moof(reader.take(size), drop)
            except mp4.BoxError as exc:
                raise MediaFormatError(str(exc)) from None
            continue
        yield reader.take(header)
        remaining = None if size == 0 else size - header
        while remaining is None or remaining > 0:
            if not await reader.fill(1):
                if remaining is None:
                    return
                raise MediaFormatError("the segment ends inside a box")
            count = len(reader.buffer) if remaining is None else min(len(reader.buffer), remaining)
            yield reader.take(count)
            if remaining is not None:
                remaining -= count


class Archive:
    def __init__(self, storage: StorageClient, nominal_segment_seconds: int = 300) -> None:
        self.storage = storage
        self.nominal = nominal_segment_seconds
        self._layouts: OrderedDict[str, Layout] = OrderedDict()

    async def layout(self, media_id: str) -> Layout:
        cached = self._layouts.get(media_id)
        if cached is not None:
            self._layouts.move_to_end(media_id)
            return cached
        want = PREFIX_BYTES
        while True:
            prefix, total = await self.storage.media_prefix(media_id, want)
            length = init_length(prefix)
            if length is not None:
                break
            if want >= MAX_INIT_BYTES or want >= total:
                raise MediaFormatError("the initialization part is not where it should be")
            want *= 4
        init = prefix[:length]
        try:
            tracks = mp4.tracks(init)
        except mp4.BoxError as exc:
            raise MediaFormatError(str(exc)) from None
        found = Layout(init=length, size=total, init_bytes=init,
                       audio_tracks=frozenset(track for track, kind in tracks.items() if kind == b"soun"))
        self._layouts[media_id] = found
        while len(self._layouts) > LAYOUT_CACHE:
            self._layouts.popitem(last=False)
        return found

    async def segments(self, camera: str, start: datetime, end: datetime) -> list[tuple[str, datetime, datetime, str]]:
        """(media_id, start, end, audio state) of every verified segment that overlaps [start, end), in
        time order."""
        low, high = start - COVERAGE_PADDING, end + COVERAGE_PADDING
        found: list[tuple[str, datetime, datetime, str]] = []
        cursor = None
        for _ in range(MAX_COVERAGE_PAGES):
            page = await self.storage.coverage(camera, format_utc(low), format_utc(high), cursor)
            for interval in page.get("intervals", []):
                ids = interval.get("media_ids") or []
                if interval.get("state") != "recorded" or not ids:
                    continue
                timed = interval.get("segments")
                if timed is not None:
                    for segment in timed:
                        s = parse_utc(segment["start_utc"])
                        e = s + timedelta(milliseconds=segment["duration_ms"])
                        if e > start and s < end:
                            found.append((segment["media_id"], s, e, audio_state(segment)))
                    continue
                first, last = parse_utc(interval["start_utc"]), parse_utc(interval["end_utc"])
                step = (last - first) / len(ids)
                for index, media_id in enumerate(ids):
                    s, e = first + step * index, first + step * (index + 1)
                    if e > start and s < end:
                        found.append((media_id, s, e, "complete"))
            cursor = page.get("next_cursor")
            if not cursor:
                break
        found.sort(key=lambda item: item[1])
        deduplicated, seen = [], set()
        for item in found:
            if item[0] not in seen:
                seen.add(item[0])
                deduplicated.append(item)
        return deduplicated[:MAX_SEGMENTS]

    async def entries(self, camera: str, start: datetime, end: datetime) -> list[Entry]:
        wanted = await self.segments(camera, start, end)
        gate = asyncio.Semaphore(FETCH_CONCURRENCY)

        async def one(media_id: str) -> Layout | None:
            async with gate:
                try:
                    return await self.layout(media_id)
                except StorageStatus as exc:
                    if exc.status in (404, 410):   # removed by retention since the coverage answer
                        return None
                    raise
                except MediaFormatError:
                    return None

        layouts = await asyncio.gather(*(one(item[0]) for item in wanted))
        return [Entry(m, s, e, layout, audio)
                for (m, s, e, audio), layout in zip(wanted, layouts) if layout is not None]


def iso_ms(moment: datetime) -> str:
    """ISO 8601 UTC with milliseconds and a Z, as the playlist's program date times and NEXT tag carry it."""
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def hls_playlist(entries: list[Entry], media_base: str) -> str:
    """An HLS VOD playlist (protocol version 7) of the first run of `entries` (see runs). A complete-audio
    run gets one EXT-X-MAP byte range of the medium and one EXT-X-BYTERANGE per segment. A video-only run
    names the video init and video routes of each segment instead; those carry no byte ranges and no
    audio. When entries after the run remain in the window, EXT-X-PICKET-NEXT names the start of the
    first of them, so a client can request the next playlist from there."""
    groups = runs(entries)
    run = groups[0] if groups else []
    target = max(1, math.ceil(max((e.seconds for e in run), default=1)))
    lines = ["#EXTM3U", "#EXT-X-VERSION:7", f"#EXT-X-TARGETDURATION:{target}", "#EXT-X-MEDIA-SEQUENCE:0",
             "#EXT-X-PLAYLIST-TYPE:VOD", "#EXT-X-INDEPENDENT-SEGMENTS"]
    only_video = bool(run) and is_video_only(run[0])
    for entry in run:
        if only_video:
            uri = f"{media_base}/{entry.media_id}/video"
            init_map = f'#EXT-X-MAP:URI="{media_base}/{entry.media_id}/video/init"'
        else:
            uri = f"{media_base}/{entry.media_id}"
            init_map = f'#EXT-X-MAP:URI="{uri}",BYTERANGE="{entry.layout.init}@0"'
        lines += ["#EXT-X-DISCONTINUITY",
                  init_map,
                  f"#EXT-X-PROGRAM-DATE-TIME:{iso_ms(entry.start)}",
                  f"#EXTINF:{entry.seconds:.3f},"]
        if not only_video:
            lines.append(f"#EXT-X-BYTERANGE:{entry.layout.size - entry.layout.init}@{entry.layout.init}")
        lines.append(uri)
    if len(groups) > 1:
        lines.append(f"#EXT-X-PICKET-NEXT:{iso_ms(groups[1][0].start)}")
    lines.append("#EXT-X-ENDLIST")
    return "\n".join(lines) + "\n"


GAP_MIN = timedelta(seconds=2)


def gaps_between(entries: list[Entry]) -> list[dict]:
    """Wall-clock holes between consecutive segments. Playlist time has no hole (each segment
    follows the previous one), so a player maps wall time through the per-segment start times,
    never by adding up durations."""
    return [{"start_utc": format_utc(a.end), "end_utc": format_utc(b.start)}
            for a, b in zip(entries, entries[1:]) if b.start - a.end >= GAP_MIN]


def json_playlist(camera: str, start: datetime, end: datetime, entries: list[Entry]) -> dict:
    """The `Playlist` object of the hub contract, plus `gaps` (a hub extension, see the README)."""
    return {"gaps": gaps_between(entries), "camera_id": camera, "from_utc": format_utc(start), "to_utc": format_utc(end), "container": "fmp4",
            "entries": [{"media_id": e.media_id, "start_utc": format_utc(e.start), "end_utc": format_utc(e.end),
                         "byte_length": e.layout.size, "init_byte_length": e.layout.init} for e in entries],
            "next_cursor": None}
