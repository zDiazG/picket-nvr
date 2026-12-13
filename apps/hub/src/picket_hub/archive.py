"""Archive playback: turns storage coverage into a playlist over the stored fMP4 segments.

Storage keeps one fragmented MP4 per segment, each with its own initialization part (an empty
`moov`) followed by `moof`/`mdat` fragments. Every segment starts at a keyframe and carries its own
timestamps, so the segments are independent: the HLS playlist gives each one its own
`EXT-X-MAP` byte range and an `EXT-X-DISCONTINUITY`. The hub reads the first bytes of a segment
once to find where the initialization ends and caches the answer, because a segment never changes.
A segment whose audio track has no sample in its first fragment (the recorder's audio input stalled)
gets a rewritten initialization without that track, served at `/media/{id}/init`; see mp4.py.

Storage coverage lists the media IDs of a recorded interval in time order. Current answers also
carry `segments`, the real start and length of each of those media (see the contract's
`IntervalSegment`), and the hub uses them as they are. An answer without `segments` comes from an
older node: the hub then divides the interval by its segment count. That is exact for a run of
equal segments and off by up to a segment's length otherwise, which hls.js tolerates because the
media carries the real timestamps.
"""

from __future__ import annotations

import asyncio
import math
import struct
from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from . import mp4
from .storage_client import StorageClient, StorageStatus, StorageUnavailable

MAX_PLAYLIST_SPAN = timedelta(hours=24)
COVERAGE_PADDING = timedelta(hours=1)
PREFIX_BYTES = 64 * 1024
MAX_INIT_BYTES = 1024 * 1024
MAX_FRAGMENT_HEADER = 4 * 1024 * 1024
MAX_COVERAGE_PAGES = 40
MAX_SEGMENTS = 2000
LAYOUT_CACHE = 20_000
FETCH_CONCURRENCY = 8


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
    init: int                        # length of the stored initialization part
    size: int                        # length of the stored file
    init_bytes: bytes | None = None  # the initialization part to serve instead, when it differs from the file's


@dataclass(frozen=True)
class Entry:
    media_id: str
    start: datetime
    end: datetime
    layout: Layout

    @property
    def seconds(self) -> float:
        return (self.end - self.start).total_seconds()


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
        rewritten = await self._silent_audio_init(media_id, prefix, length, total)
        found = Layout(init=length, size=total, init_bytes=rewritten)
        self._layouts[media_id] = found
        while len(self._layouts) > LAYOUT_CACHE:
            self._layouts.popitem(last=False)
        return found

    async def _silent_audio_init(self, media_id: str, prefix: bytes, at: int, total: int) -> bytes | None:
        """The initialization part without audio tracks that the first fragment leaves empty, or None
        when the stored one is right. `at` is where the first fragment starts; the fragment is read
        only as far as its own header says."""
        try:
            if b"soun" not in mp4.tracks(prefix[:at]).values():
                return None   # no audio track: nothing to decide, so no further read
            fragment = await self._first_fragment(media_id, prefix, at, total)
            return None if fragment is None else mp4.init_without_silent_audio(prefix[:at], fragment)
        except mp4.BoxError:
            return None   # an unreadable fragment leaves the segment as stored, as before

    async def _first_fragment(self, media_id: str, prefix: bytes, at: int, total: int) -> bytes | None:
        """The first `moof` box, from offset `at` of the medium, or None when the medium ends first or
        the box is larger than MAX_FRAGMENT_HEADER. The prefix is extended by ranged reads only."""
        while True:
            header = mp4.box_header(prefix, at)
            if header is None:
                want = at + 16
            else:
                kind, size, _ = header
                if kind != b"moof" or size > MAX_FRAGMENT_HEADER:
                    return None
                if at + size <= len(prefix):
                    return prefix[at:at + size]
                want = at + size
            if want > total:
                return None
            data, total = await self.storage.media_prefix(media_id, want)
            if len(data) < want:   # the node did not return what it was asked for
                return None
            prefix = data

    async def segments(self, camera: str, start: datetime, end: datetime) -> list[tuple[str, datetime, datetime]]:
        """(media_id, start, end) of every verified segment that overlaps [start, end), in time order."""
        low, high = start - COVERAGE_PADDING, end + COVERAGE_PADDING
        found: list[tuple[str, datetime, datetime]] = []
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
                            found.append((segment["media_id"], s, e))
                    continue
                first, last = parse_utc(interval["start_utc"]), parse_utc(interval["end_utc"])
                step = (last - first) / len(ids)
                for index, media_id in enumerate(ids):
                    s, e = first + step * index, first + step * (index + 1)
                    if e > start and s < end:
                        found.append((media_id, s, e))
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
        return [Entry(m, s, e, layout) for (m, s, e), layout in zip(wanted, layouts) if layout is not None]


def hls_playlist(entries: list[Entry], media_base: str) -> str:
    """An HLS VOD playlist (protocol version 7) with one EXT-X-MAP and one byte range per segment."""
    target = max(1, math.ceil(max((e.seconds for e in entries), default=1)))
    lines = ["#EXTM3U", "#EXT-X-VERSION:7", f"#EXT-X-TARGETDURATION:{target}", "#EXT-X-MEDIA-SEQUENCE:0",
             "#EXT-X-PLAYLIST-TYPE:VOD", "#EXT-X-INDEPENDENT-SEGMENTS"]
    for entry in entries:
        uri = f"{media_base}/{entry.media_id}"
        if entry.layout.init_bytes is None:
            init_map = f'#EXT-X-MAP:URI="{uri}",BYTERANGE="{entry.layout.init}@0"'
        else:
            init_map = f'#EXT-X-MAP:URI="{uri}/init"'   # the rewritten initialization, served whole
        lines += ["#EXT-X-DISCONTINUITY",
                  init_map,
                  f"#EXT-X-PROGRAM-DATE-TIME:{entry.start.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%S.%f')[:-3]}Z",
                  f"#EXTINF:{entry.seconds:.3f},",
                  f"#EXT-X-BYTERANGE:{entry.layout.size - entry.layout.init}@{entry.layout.init}",
                  uri]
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
