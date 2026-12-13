"""Playlist timing from a coverage answer: the node's per-segment times, and the equal-division fallback.

The storage client is a fake that returns one fixed coverage answer. The layout cache is seeded,
so no media file or TLS connection is needed; byte ranges are not under test here."""

import asyncio
import re

from picket_hub.archive import Archive, Layout, hls_playlist, parse_utc

CAMERA = "cam01"
A, B, C, D = (f"0190a000-0000-7000-8000-00000000000{letter}" for letter in "abcd")


class FakeStorage:
    def __init__(self, intervals: list[dict]) -> None:
        self.intervals = intervals

    async def coverage(self, camera: str, start: str, end: str, cursor: str | None = None) -> dict:
        return {"camera_id": camera, "intervals": self.intervals, "next_cursor": None}


def archive_for(intervals: list[dict], ids: list[str]) -> Archive:
    archive = Archive(FakeStorage(intervals), nominal_segment_seconds=300)
    for media_id in ids:
        archive._layouts[media_id] = Layout(init=100, size=1000, init_bytes=b"", audio_tracks=frozenset())   # seeded: no prefix read needed
    return archive


def timed_answer() -> list[dict]:
    """Segments of 300 s, 300 s and 1 s, as the node reports them with per-segment timing."""
    return [{
        "start_utc": "2026-11-14T10:00:00.000Z", "end_utc": "2026-11-14T10:10:01.000Z", "state": "recorded",
        "media_ids": [A, B, C],
        "segments": [
            {"media_id": A, "start_utc": "2026-11-14T10:00:00.000Z", "duration_ms": 300_000},
            {"media_id": B, "start_utc": "2026-11-14T10:05:00.000Z", "duration_ms": 300_000},
            {"media_id": C, "start_utc": "2026-11-14T10:10:00.000Z", "duration_ms": 1_000},
        ],
    }]


def untimed_answer() -> list[dict]:
    """The same interval from an older node: media IDs only, no per-segment times."""
    return [{"start_utc": "2026-11-14T10:00:00.000Z", "end_utc": "2026-11-14T10:10:01.000Z", "state": "recorded",
             "media_ids": [A, B, C]}]


def playlist_lines(text: str) -> dict[str, list[str]]:
    """The EXTINF durations, the program date times and the media URIs, in playlist order."""
    out: dict[str, list[str]] = {"extinf": [], "pdt": [], "uri": []}
    for line in text.splitlines():
        if line.startswith("#EXTINF:"):
            out["extinf"].append(line[len("#EXTINF:"):].rstrip(","))
        elif line.startswith("#EXT-X-PROGRAM-DATE-TIME:"):
            out["pdt"].append(line[len("#EXT-X-PROGRAM-DATE-TIME:"):])
        elif line and not line.startswith("#"):
            out["uri"].append(line.rsplit("/", 1)[1])
    return out


def run_entries(archive: Archive, start: str, end: str):
    return asyncio.run(archive.entries(CAMERA, parse_utc(start), parse_utc(end)))


def test_per_segment_timing_sets_extinf_and_program_date_time():
    archive = archive_for(timed_answer(), [A, B, C])
    entries = run_entries(archive, "2026-11-14T10:00:00Z", "2026-11-14T10:10:30Z")
    lines = playlist_lines(hls_playlist(entries, "/api/v1/media"))
    assert lines["uri"] == [A, B, C]
    assert lines["extinf"] == ["300.000", "300.000", "1.000"]
    assert lines["pdt"] == ["2026-11-14T10:00:00.000Z", "2026-11-14T10:05:00.000Z", "2026-11-14T10:10:00.000Z"]


def test_a_short_last_segment_is_not_stretched_over_its_neighbours():
    """A request inside the 300 s segment B must not pull in a stretched estimate of C or move B."""
    archive = archive_for(timed_answer(), [A, B, C])
    entries = run_entries(archive, "2026-11-14T10:09:30Z", "2026-11-14T10:10:30Z")
    lines = playlist_lines(hls_playlist(entries, "/api/v1/media"))
    assert lines["uri"] == [B, C]
    assert lines["extinf"] == ["300.000", "1.000"]
    assert lines["pdt"] == ["2026-11-14T10:05:00.000Z", "2026-11-14T10:10:00.000Z"]


def test_an_answer_without_segments_keeps_the_equal_division():
    """Older nodes: the hub still divides the interval, so the 1 s segment is shown as 200.333 s."""
    archive = archive_for(untimed_answer(), [A, B, C])
    entries = run_entries(archive, "2026-11-14T10:00:00Z", "2026-11-14T10:10:30Z")
    lines = playlist_lines(hls_playlist(entries, "/api/v1/media"))
    assert lines["uri"] == [A, B, C]
    assert lines["extinf"] == ["200.333", "200.333", "200.333"]
    assert lines["pdt"][1] == "2026-11-14T10:03:20.333Z"


def test_timed_and_untimed_intervals_in_one_answer_are_each_read_their_own_way():
    intervals = untimed_answer()[:1] + [{
        "start_utc": "2026-11-14T10:20:00.000Z", "end_utc": "2026-11-14T10:25:00.000Z", "state": "recorded",
        "media_ids": [D],
        "segments": [{"media_id": D, "start_utc": "2026-11-14T10:20:00.000Z", "duration_ms": 300_000}],
    }]
    archive = archive_for(intervals, [A, B, C, D])
    entries = run_entries(archive, "2026-11-14T10:00:00Z", "2026-11-14T10:30:00Z")
    lines = playlist_lines(hls_playlist(entries, "/api/v1/media"))
    assert lines["extinf"][-1] == "300.000"
    assert lines["pdt"][-1] == "2026-11-14T10:20:00.000Z"
