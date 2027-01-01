"""The media index: a SQLite cache of published segments, rebuilt from sidecars.

The index is derived. Deleting it loses no media, and a rebuild from the sidecars
of a verified root reproduces the same rows. A rebuild never deletes anything.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable

from . import fmp4, media, recovery
from .timeutil import format_utc, parse_utc

SCHEMA_VERSION = 4
AUDIO_STATES = ("none", "complete", "incomplete")
AUDIO_MEASURE_PER_REQUEST = 32   # older rows measured by a coverage request; the rest wait for later requests
INTEGRITY_STATES = ("verified", "missing", "corrupt")
DEFAULT_GAP_TOLERANCE = timedelta(seconds=2)
DEFAULT_SCRUB_RATE = 32 * 1024 * 1024   # bytes per second: 400 GB takes about 3.5 hours, off the hot path


@dataclass(frozen=True)
class Interval:
    start: datetime
    end: datetime

    @property
    def seconds(self) -> float:
        return (self.end - self.start).total_seconds()

SCHEMA = """
CREATE TABLE IF NOT EXISTS segments (
    segment_id   TEXT PRIMARY KEY,
    camera_id    TEXT NOT NULL,
    kind         TEXT NOT NULL,
    relative_path TEXT NOT NULL UNIQUE,
    start_utc    TEXT NOT NULL,
    end_utc      TEXT NOT NULL,
    duration_ms  INTEGER NOT NULL,
    byte_length  INTEGER NOT NULL,
    sha256       TEXT NOT NULL,
    integrity    TEXT NOT NULL DEFAULT 'verified',
    origin       TEXT,
    source_node  TEXT,
    audio_state  TEXT
);
CREATE INDEX IF NOT EXISTS segments_camera_start ON segments (camera_id, start_utc);
"""


class Index:
    def __init__(self, path: Path) -> None:
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        # One connection shared by the recorder threads and the maintenance loop. Callers that
        # run a multi-statement operation (retention) hold `lock` for its duration.
        self.lock = threading.RLock()
        # Called as observer(action, media_id, camera_id, kind) after a row is added or removed,
        # so a change journal can follow publication and retention (state.py).
        self.observer: Callable[[str, str, str, str], None] | None = None
        self.db = sqlite3.connect(path, check_same_thread=False)
        self._migrate()

    def _migrate(self) -> None:
        """Create the schema, or bring an older index up to date (integrity column in
        version 2, origin and source node in version 3, audio state in version 4; rows of an
        older index have no audio state until a coverage request measures them).

        The index is derived data: a failed migration is answered by rebuilding."""
        version = self.db.execute("PRAGMA user_version").fetchone()[0]
        if version >= SCHEMA_VERSION:
            return
        has_table = self.db.execute("SELECT 1 FROM sqlite_master WHERE name='segments'").fetchone()
        if has_table:
            columns = {row[1] for row in self.db.execute("PRAGMA table_info(segments)")}
            if "integrity" not in columns:
                self.db.execute("ALTER TABLE segments ADD COLUMN integrity TEXT NOT NULL DEFAULT 'verified'")
            for column in ("origin", "source_node"):
                if column not in columns:
                    self.db.execute(f"ALTER TABLE segments ADD COLUMN {column} TEXT")
            if "audio_state" not in columns:
                self.db.execute("ALTER TABLE segments ADD COLUMN audio_state TEXT")
        else:
            self.db.executescript(SCHEMA)
        self.db.executescript("CREATE INDEX IF NOT EXISTS segments_camera_start ON segments (camera_id, start_utc);")
        self.db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        self.db.commit()

    def close(self) -> None:
        self.db.close()

    def rebuild(self, root: Path, expected_instance: str, *, deep: bool = True,
                profile_of: Callable[[str], str] | None = None) -> int:
        """Replace every row with the valid pairs under root. Returns the row count.

        deep=False checks sidecar and file size only; run scrub() afterwards for the digests."""
        report = recovery.reconcile(root, expected_instance, deep=deep, profile_of=profile_of)
        rows = []
        for media_path in report.valid:
            data = json.loads(media_path.with_suffix(".json").read_text(encoding="utf-8"))
            rows.append((
                data["segment_id"], data["camera_id"], data["kind"], data["relative_path"],
                data["start_utc"], data["end_utc"], data["duration_ms"], data["byte_length"], data["sha256"],
                data["source"].get("origin"), data["source"]["node_id"], audio_state_of(data),
            ))
        with self.db:
            self.db.execute("DELETE FROM segments")
            self.db.executemany(
                "INSERT INTO segments (segment_id, camera_id, kind, relative_path, start_utc, end_utc, "
                "duration_ms, byte_length, sha256, origin, source_node, audio_state) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", rows)
        return len(rows)

    def snapshot(self) -> list[tuple]:
        """Every row, sorted, for comparing two rebuilds."""
        with self.lock:
            return list(self.db.execute(
                "SELECT segment_id, camera_id, kind, relative_path, start_utc, end_utc, duration_ms, byte_length, sha256 "
                "FROM segments ORDER BY segment_id"))

    def continuous_oldest_first(self, camera_id: str | None = None) -> list[tuple[str, str, int]]:
        """(segment_id, relative_path, byte_length) for continuous segments, oldest first."""
        if camera_id is None:
            query = "SELECT segment_id, relative_path, byte_length FROM segments WHERE kind='continuous' ORDER BY start_utc"
            with self.lock:
                return list(self.db.execute(query))
        query = ("SELECT segment_id, relative_path, byte_length FROM segments "
                 "WHERE kind='continuous' AND camera_id=? ORDER BY start_utc")
        with self.lock:
            return list(self.db.execute(query, (camera_id,)))

    def clips_oldest_first(self) -> list[tuple[str, str, int, str]]:
        """(segment_id, relative_path, byte_length, start_utc) for every clip, oldest first."""
        with self.lock:
            return list(self.db.execute("SELECT segment_id, relative_path, byte_length, start_utc FROM segments "
                                        "WHERE kind='clip' ORDER BY start_utc, segment_id"))

    def segments_of(self, camera_id: str) -> list[tuple[str, str, str, str, str]]:
        """Visible continuous spans, with primary media taking precedence over fallback overlap.

        A fallback row can yield multiple visible spans when primary media divides its interval.
        Its files and index row remain intact for retention and recovery.
        """
        with self.lock:
            rows = list(self.db.execute(
                "SELECT segment_id, relative_path, start_utc, end_utc, integrity, origin "
                "FROM segments WHERE camera_id=? AND kind='continuous' ORDER BY start_utc, segment_id",
                (camera_id,)))
        primary = [(parse_utc(start), parse_utc(end)) for _sid, _path, start, end, integrity, origin in rows
                   if origin != "fallback" and integrity == "verified"]
        result = []
        for sid, path, start_text, end_text, integrity, origin in rows:
            start, end = parse_utc(start_text), parse_utc(end_text)
            spans = [(start, end)]
            if origin == "fallback" and integrity == "verified":
                for p_start, p_end in primary:
                    spans = [(left, right) for a, b in spans
                             for left, right in ((a, min(b, p_start)), (max(a, p_end), b)) if left < right]
            result.extend((sid, path, format_utc(left), format_utc(right), integrity) for left, right in spans)
        return sorted(result, key=lambda row: (row[2], row[0]))

    def clips_window(self, camera_id: str, start_text: str | None, end_text: str | None,
                     after: tuple[str, str] | None, limit: int) -> list[tuple[str, str, str, str]]:
        """(segment_id, relative_path, start_utc, end_utc) of published clips that overlap the window,
        ordered by start and then segment ID. ``after`` is the (start_utc, segment_id) of the last row
        already returned. Timestamps compare as text: every stored stamp is UTC in one format."""
        clauses, args = ["kind='clip'", "camera_id=?"], [camera_id]
        if start_text is not None:
            clauses.append("end_utc > ?")
            args.append(start_text)
        if end_text is not None:
            clauses.append("start_utc < ?")
            args.append(end_text)
        if after is not None:
            clauses.append("(start_utc > ? OR (start_utc = ? AND segment_id > ?))")
            args += [after[0], after[0], after[1]]
        args.append(limit)
        query = ("SELECT segment_id, relative_path, start_utc, end_utc FROM segments WHERE "
                 + " AND ".join(clauses) + " ORDER BY start_utc, segment_id LIMIT ?")
        with self.lock:
            return list(self.db.execute(query, args))

    def coverage(self, camera_id: str, since: datetime | None = None, until: datetime | None = None,
                 tolerance: timedelta = DEFAULT_GAP_TOLERANCE) -> tuple[list[Interval], list[Interval]]:
        """Playable intervals and the gaps between them for one camera.

        Only segments whose integrity is 'verified' count as playable. Segments that touch
        or overlap, or sit within `tolerance`, merge into one interval. A gap is reported
        between two intervals only; time before the first or after the last is not a gap,
        because the index cannot say whether the camera was meant to record then."""
        spans: list[Interval] = []
        for _id, _path, start_text, end_text, integrity in self.segments_of(camera_id):
            if integrity != "verified":
                continue
            span = Interval(parse_utc(start_text), parse_utc(end_text))
            if until is not None and span.start >= until:
                continue
            if since is not None and span.end <= since:
                continue
            spans.append(span)
        spans.sort(key=lambda item: item.start)
        merged: list[Interval] = []
        for span in spans:
            if merged and span.start - merged[-1].end <= tolerance:
                if span.end > merged[-1].end:
                    merged[-1] = Interval(merged[-1].start, span.end)
            else:
                merged.append(span)
        gaps = [Interval(a.end, b.start) for a, b in zip(merged, merged[1:])]
        return merged, gaps

    def check_files(self, root: Path, deep: bool = False) -> dict[str, int]:
        """Compare each indexed segment with its file and set its integrity state.

        A missing file becomes 'missing'; a size difference, or with deep=True a digest
        difference, becomes 'corrupt'. A segment that checks out is 'verified' again.
        Nothing is deleted or moved: the state only keeps damaged media out of coverage."""
        counts = {state: 0 for state in INTEGRITY_STATES}
        rows = list(self.db.execute("SELECT segment_id, relative_path, byte_length, sha256 FROM segments"))
        with self.db:
            for segment_id, relative, size, digest in rows:
                path = root / relative
                if not path.is_file():
                    state = "missing"
                elif path.stat().st_size != size:
                    state = "corrupt"
                elif deep and media.sha256_and_size(path)[0] != digest:
                    state = "corrupt"
                else:
                    state = "verified"
                counts[state] += 1
                self.db.execute("UPDATE segments SET integrity=? WHERE segment_id=?", (state, segment_id))
        return counts

    def scrub(self, root: Path, stop: threading.Event, bytes_per_second: int = DEFAULT_SCRUB_RATE,
              progress: dict | None = None) -> dict[str, int]:
        """Verify every indexed file against its SHA-256 at a bounded read rate.

        A file that is gone or whose digest differs gets integrity 'missing' or 'corrupt', which
        keeps it out of coverage. Nothing is moved or deleted, and a file that checks out is
        left as it is. Hashing happens outside the lock; each state change takes it. `progress`,
        when given, is updated as the pass advances. Stops early when `stop` is set."""
        counts = {"checked": 0, "corrupt": 0, "missing": 0, "bytes": 0, "total": 0, "done": 0}
        with self.lock:
            rows = list(self.db.execute("SELECT segment_id, relative_path, byte_length, sha256 FROM segments"))
        counts["total"] = len(rows)
        if progress is not None:
            progress.update(counts)
        for segment_id, relative, size, digest in rows:
            if stop.is_set():
                return counts
            state = "verified"
            try:
                actual, read = self._hash_throttled(root / relative, stop, bytes_per_second)
                counts["bytes"] += read
                if actual is None:   # stopped midway
                    return counts
                if read != size or actual != digest:
                    state = "corrupt"
            except FileNotFoundError:
                state = "missing"
            except OSError:
                state = "corrupt"
            counts["checked"] += 1
            if state != "verified":
                with self.lock, self.db:
                    # A segment that retention removed meanwhile is neither missing nor corrupt.
                    if self.db.execute("SELECT 1 FROM segments WHERE segment_id=?", (segment_id,)).fetchone():
                        self.db.execute("UPDATE segments SET integrity=? WHERE segment_id=?", (state, segment_id))
                        counts[state] += 1
            if progress is not None:
                progress.update(counts)
        counts["done"] = 1
        if progress is not None:
            progress.update(counts)
        return counts

    @staticmethod
    def _hash_throttled(path: Path, stop: threading.Event, bytes_per_second: int,
                        chunk: int = 1 << 20) -> tuple[str | None, int]:
        digest = hashlib.sha256()
        read = 0
        started = time.monotonic()
        with path.open("rb") as stream:
            while True:
                block = stream.read(chunk)
                if not block:
                    return digest.hexdigest(), read
                digest.update(block)
                read += len(block)
                ahead = read / bytes_per_second - (time.monotonic() - started)
                if ahead > 0 and stop.wait(ahead):
                    return None, read

    def add_sidecar(self, sidecar: dict) -> None:
        """Record one just-published segment without reading the whole root again."""
        source = sidecar.get("source", {})
        with self.lock, self.db:
            self.db.execute(
                "INSERT OR REPLACE INTO segments (segment_id, camera_id, kind, relative_path, start_utc, end_utc, "
                "duration_ms, byte_length, sha256, integrity, origin, source_node, audio_state) "
                "VALUES (?,?,?,?,?,?,?,?,?,'verified',?,?,?)",
                (sidecar["segment_id"], sidecar["camera_id"], sidecar["kind"], sidecar["relative_path"],
                 sidecar["start_utc"], sidecar["end_utc"], sidecar["duration_ms"], sidecar["byte_length"],
                 sidecar["sha256"], source.get("origin"), source.get("node_id"), audio_state_of(sidecar)))
        if self.observer is not None:
            self.observer("published", media_id_of(sidecar["relative_path"]), sidecar["camera_id"], sidecar["kind"])

    def media_entry(self, media_id: str) -> tuple[str, int, str, str] | None:
        """(relative_path, byte_length, sha256, integrity) of one published item, or None when the
        ID is unknown or retention removed it. The ID is the one callers get from the listings,
        `media_id_of`: for a continuous segment that is also its segment ID, but a clip's file is
        named after the producer's clip ID while its row has a segment ID of its own."""
        columns = "relative_path, byte_length, sha256, integrity"
        with self.lock:
            row = self.db.execute(f"SELECT {columns} FROM segments WHERE segment_id=?", (media_id,)).fetchone()
            if row is None:   # a clip: the file name carries the ID
                row = self.db.execute(f"SELECT {columns} FROM segments WHERE kind='clip' AND relative_path LIKE ? ESCAPE '\\'",
                                      (f"%/{_like_escape(media_id)}.mp4",)).fetchone()
        return tuple(row) if row else None

    def forget(self, segment_id: str) -> None:
        with self.lock:
            row = self.db.execute("SELECT relative_path, camera_id, kind FROM segments WHERE segment_id=?",
                                  (segment_id,)).fetchone()
            with self.db:
                self.db.execute("DELETE FROM segments WHERE segment_id=?", (segment_id,))
        if row is not None and self.observer is not None:
            self.observer("deleted", media_id_of(row[0]), row[1], row[2])

    def media_rows(self) -> list[tuple[str, str, str]]:
        """(media_id, camera_id, kind) for every row, for reconciling the change journal."""
        with self.lock:
            rows = list(self.db.execute("SELECT relative_path, camera_id, kind FROM segments"))
        return [(media_id_of(path), camera, kind) for path, camera, kind in rows]

    def coverage_detail(self, camera_id: str, since: datetime, until: datetime,
                        tolerance: timedelta = DEFAULT_GAP_TOLERANCE, max_media_ids: int = 500) -> list[dict]:
        """Recorded, gap and uncertain intervals for [since, until), clipped to the window.

        Verified segments merge into one recorded interval when they touch within `tolerance`
        and come from the same origin and node; a recorded interval lists at most
        `max_media_ids` media IDs and a longer run continues in the next interval. A segment
        whose integrity is not verified is an `uncertain` interval of its own, never a gap.
        A gap lies between two known segments only; the nearest segment on each side of the
        window counts, so a gap that crosses the window edge is still reported."""
        low, high = format_utc(since), format_utc(until)
        with self.lock:
            details = list(self.db.execute(
                "SELECT segment_id, relative_path, start_utc, end_utc, integrity, origin, source_node, duration_ms, "
                "audio_state FROM segments WHERE camera_id=? AND kind='continuous' ORDER BY start_utc, segment_id",
                (camera_id,)))
        visible: dict[str, list[tuple[str, str, str]]] = {}
        for sid, _path, start, end, integrity in self.segments_of(camera_id):
            visible.setdefault(sid, []).append((start, end, integrity))
        effective = []
        for row in details:
            sid, path, start, end, integrity, origin, node, duration_ms, audio_state = row
            for visible_start, visible_end, visible_integrity in visible.get(sid, []):
                effective.append((sid, path, visible_start, visible_end, visible_integrity, origin, node,
                                  duration_ms, audio_state))
        rows = [row for row in effective if row[3] > low and row[2] < high]
        before_rows = [row for row in effective if row[3] <= low]
        after_rows = [row for row in effective if row[2] >= high]
        before = max(before_rows, key=lambda row: row[3]) if before_rows else None
        after = min(after_rows, key=lambda row: row[2]) if after_rows else None
        everything = ([before] if before else []) + rows + ([after] if after else [])
        # The neighbours on either side only decide whether two runs touch; they are not in the window,
        # so they never add a media ID or a segment to the answer.
        parsed = [(media_id_of(row[1]), parse_utc(row[2]), parse_utc(row[3]), row[4], row[5] or "recorder", row[6],
                   row[7], row[8]) for row in everything]

        items: list[dict] = []
        run: dict | None = None
        run_key = None
        for media_id, start, end, integrity, origin, node, duration_ms, audio_state in parsed:
            if integrity != "verified":
                items.append({"start": start, "end": end, "state": "uncertain", "media_ids": [media_id]})
                continue
            key = (origin, node if origin != "recorder" else None)
            inside = start < until and end > since
            segment = {"media_id": media_id, "start": start, "duration_ms": duration_ms, "audio_state": audio_state}
            if run is not None and key == run_key and start - run["end"] <= tolerance \
                    and len(run["media_ids"]) < max_media_ids:
                run["end"] = max(run["end"], end)
                if inside:
                    run["media_ids"].append(media_id)
                    run["segments"].append(segment)
            else:
                run = {"start": start, "end": end, "state": "recorded", "media_ids": [], "segments": []}
                if inside:
                    run["media_ids"].append(media_id)
                    run["segments"].append(segment)
                if origin == "fallback":
                    run["origin"] = "fallback"
                    run["source_node_id"] = node
                run_key = key
                items.append(run)
        # A run that only reaches the window through a neighbour holds no media in it: it is not listed.
        items = [item for item in items if item["state"] != "recorded" or item["media_ids"]]
        reach = None
        for _media_id, start, end, *_ in parsed:
            if reach is not None and start - reach > tolerance:
                items.append({"start": reach, "end": start, "state": "gap"})
            reach = end if reach is None else max(reach, end)

        clipped: list[dict] = []
        for item in items:
            start, end = max(item["start"], since), min(item["end"], until)
            if end <= start:
                continue
            clipped.append({**item, "start": start, "end": end})
        order = {"recorded": 0, "uncertain": 1, "gap": 2}
        clipped.sort(key=lambda item: (item["start"], item["end"], order[item["state"]]))
        return clipped


    def measure_missing(self, camera_id: str, since: datetime, until: datetime, root: Path,
                        budget: int = AUDIO_MEASURE_PER_REQUEST) -> int:
        """Measure the audio state of up to `budget` verified segments of the window that predate
        the audio state column. A segment whose file cannot be read is recorded as incomplete: a
        video-only answer is always playable, an unmeasured audio track is not. Returns the count."""
        low, high = format_utc(since), format_utc(until)
        with self.lock:
            pending = list(self.db.execute(
                "SELECT segment_id, relative_path FROM segments WHERE camera_id=? AND kind='continuous' "
                "AND integrity='verified' AND audio_state IS NULL AND end_utc > ? AND start_utc < ? "
                "ORDER BY start_utc LIMIT ?", (camera_id, low, high, budget)))
        if not pending:
            return 0
        found = []
        for segment_id, relative in pending:   # file reads happen outside the lock
            try:
                state = audio_state_of({"audio_complete": fmp4.audio_complete(fmp4.scan(root / relative))})
            except (media.MediaError, OSError):
                state = "incomplete"
            found.append((state, segment_id))
        with self.lock, self.db:
            self.db.executemany("UPDATE segments SET audio_state=? WHERE segment_id=?", found)
        return len(found)


def audio_state_of(sidecar: dict) -> str | None:
    """The audio state of a row from its sidecar: None when the sidecar predates the field (not
    measured), "none" for no audio track, "complete" or "incomplete" otherwise."""
    if "audio_complete" not in sidecar:
        return None
    value = sidecar["audio_complete"]
    if value is None:
        return "none"
    return "complete" if value else "incomplete"


def _like_escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def media_id_of(relative_path: str) -> str:
    """The ID callers use for an item: the file name without its suffix. For a continuous
    segment that is the segment ID, for a clip the producer's clip ID."""
    return relative_path.rsplit("/", 1)[-1].removesuffix(".mp4")
