#!/usr/bin/env python3
"""Coverage drill: how much of one camera's time window the media index can play back.

The index is opened read-only. Only verified continuous segments of the camera count;
a segment whose integrity is 'missing' or 'corrupt' leaves a gap. Segments that touch,
overlap or sit within the index gap tolerance (2 s) merge into one covered span, as
the index's own coverage does.

Unlike the index's coverage answer, uncovered time at either edge of the window counts
as a gap too. A drill asks whether the camera recorded the whole window, so a missing
start or end is a finding.

Exit codes: 0 covered share at or above --min-share, 1 below it, 2 refused (missing
index, bad arguments).

  python3 tools/drills/coverage.py --index PATH --camera cam01 [--end 2026-11-24T10:00:00Z]
      [--hours 72] [--gap-seconds 5] [--min-share 0.99] [--json FILE]
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "services" / "storage" / "src"))

from picket_storage.index import DEFAULT_GAP_TOLERANCE  # noqa: E402
from picket_storage.timeutil import format_utc, parse_utc  # noqa: E402

EXIT_PASS, EXIT_BELOW, EXIT_REFUSED = 0, 1, 2


class DrillRefused(RuntimeError):
    """The index cannot be read or the arguments are invalid. Exit code 2."""


@dataclass(frozen=True)
class Span:
    start: datetime
    end: datetime

    @property
    def seconds(self) -> float:
        return (self.end - self.start).total_seconds()


@dataclass(frozen=True)
class Report:
    camera: str
    window: Span
    covered_seconds: float
    segments: int
    gaps: tuple[Span, ...]
    gap_seconds: float
    min_share: float

    @property
    def share(self) -> float:
        return self.covered_seconds / self.window.seconds

    @property
    def passed(self) -> bool:
        return self.share >= self.min_share

    @property
    def listed(self) -> tuple[Span, ...]:
        return tuple(gap for gap in self.gaps if gap.seconds > self.gap_seconds)

    @property
    def largest(self) -> Span | None:
        return max(self.gaps, key=lambda gap: gap.seconds) if self.gaps else None


def read_spans(index: Path, camera: str, since: datetime, until: datetime) -> list[tuple[datetime, datetime]]:
    """Verified continuous segments of one camera that overlap [since, until), read-only.

    The filter matches Index.coverage_detail: kind 'continuous', integrity 'verified'."""
    if not index.is_file():
        raise DrillRefused(f"index not found: {index}")
    uri = index.resolve().as_uri() + "?mode=ro"
    try:
        with closing(sqlite3.connect(uri, uri=True, timeout=30)) as db:
            rows = db.execute(
                "SELECT start_utc, end_utc FROM segments WHERE camera_id=? AND kind='continuous' "
                "AND integrity='verified' AND end_utc > ? AND start_utc < ?",
                (camera, format_utc(since), format_utc(until))).fetchall()
    except sqlite3.Error as exc:
        raise DrillRefused(f"index cannot be read: {exc}") from exc
    return [(parse_utc(start), parse_utc(end)) for start, end in rows]


def compute(spans: list[tuple[datetime, datetime]], camera: str, window: Span,
            gap_seconds: float, min_share: float) -> Report:
    clipped = []
    for start, end in spans:
        low, high = max(start, window.start), min(end, window.end)
        if high > low:
            clipped.append((low, high))
    clipped.sort()

    merged: list[list[datetime]] = []
    for low, high in clipped:
        if merged and low - merged[-1][1] <= DEFAULT_GAP_TOLERANCE:
            merged[-1][1] = max(merged[-1][1], high)
        else:
            merged.append([low, high])

    gaps: list[Span] = []
    cursor = window.start
    for low, high in merged:
        if low > cursor:
            gaps.append(Span(cursor, low))
        cursor = max(cursor, high)
    if window.end > cursor:
        gaps.append(Span(cursor, window.end))

    covered = sum(Span(low, high).seconds for low, high in merged)
    return Report(camera=camera, window=window, covered_seconds=covered, segments=len(spans),
                  gaps=tuple(gaps), gap_seconds=gap_seconds, min_share=min_share)


def render(report: Report) -> str:
    lines = [
        f"camera    {report.camera}",
        f"window    {format_utc(report.window.start)} to {format_utc(report.window.end)} ({report.window.seconds:.0f} s)",
        f"segments  {report.segments} verified, overlapping the window",
        f"covered   {report.covered_seconds:.3f} s ({report.share * 100:.4f} %)",
        f"gaps      {len(report.listed)} longer than {report.gap_seconds:g} s",
    ]
    for gap in report.listed:
        lines.append(f"  {format_utc(gap.start)} to {format_utc(gap.end)} ({gap.seconds:.3f} s)")
    largest = report.largest
    if largest is None:
        lines.append("largest   none")
    else:
        lines.append(f"largest   {largest.seconds:.3f} s from {format_utc(largest.start)} to {format_utc(largest.end)}")
    verdict = "PASS" if report.passed else "FAIL"
    lines.append(f"result    {verdict}: covered share {report.share:.4f}, minimum {report.min_share:g}")
    return "\n".join(lines)


def to_json(report: Report) -> dict:
    def span(item: Span) -> dict:
        return {"start_utc": format_utc(item.start), "end_utc": format_utc(item.end), "seconds": round(item.seconds, 3)}

    largest = report.largest
    return {
        "camera": report.camera,
        "window": {"start_utc": format_utc(report.window.start), "end_utc": format_utc(report.window.end),
                   "seconds": round(report.window.seconds, 3)},
        "covered_seconds": round(report.covered_seconds, 3),
        "covered_share": round(report.share, 6),
        "min_share": report.min_share,
        "gap_threshold_seconds": report.gap_seconds,
        "segments": report.segments,
        "gaps": [span(item) for item in report.listed],
        "largest_gap": span(largest) if largest is not None else None,
        "passed": report.passed,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python3 tools/drills/coverage.py",
                                     description="Report covered time and gaps for one camera in a window.")
    parser.add_argument("--index", type=Path, required=True, help="path to the storage index database")
    parser.add_argument("--camera", required=True, help="camera ID as stored in the index")
    parser.add_argument("--end", help="window end, ISO 8601 with a zone (default: now, UTC)")
    parser.add_argument("--hours", type=float, default=72.0, help="window length in hours (default 72)")
    parser.add_argument("--gap-seconds", type=float, default=5.0, help="list gaps longer than this (default 5)")
    parser.add_argument("--min-share", type=float, default=0.99, help="minimum covered share (default 0.99)")
    parser.add_argument("--json", type=Path, dest="json_path", metavar="FILE", help="also write the report as JSON")
    args = parser.parse_args(argv)
    try:
        if args.hours <= 0:
            raise DrillRefused("--hours must be positive")
        if args.gap_seconds < 0:
            raise DrillRefused("--gap-seconds must not be negative")
        if not 0 <= args.min_share <= 1:
            raise DrillRefused("--min-share must be between 0 and 1")
        try:
            until = parse_utc(args.end) if args.end else datetime.now(timezone.utc)
        except ValueError as exc:
            raise DrillRefused(f"--end is not a timestamp with a zone: {exc}") from exc
        window = Span(until - timedelta(hours=args.hours), until)
        spans = read_spans(args.index, args.camera, window.start, window.end)
        report = compute(spans, args.camera, window, args.gap_seconds, args.min_share)
        print(render(report))
        if args.json_path is not None:
            args.json_path.write_text(json.dumps(to_json(report), indent=2) + "\n", encoding="utf-8")
    except (DrillRefused, OSError) as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return EXIT_REFUSED
    return EXIT_PASS if report.passed else EXIT_BELOW


if __name__ == "__main__":
    sys.exit(main())
