"""Serving one indexed segment with HTTP Range support.

The route takes a segment ID and nothing else from the request. The path comes from the
index row, is joined to the media root and resolved, and must stay inside the root. The
segment must be a continuous segment whose integrity state is `verified`, and the file must
be a regular file whose size equals the indexed byte length; it is opened without following
a final symlink and measured through the open descriptor, so a swap after the check cannot
change what is served.
"""

from __future__ import annotations

import os
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

from ..ids import valid_uuid
from ..index import Index
from .http import Response

CHUNK = 64 * 1024


@dataclass(frozen=True)
class SegmentRef:
    segment_id: str
    camera_id: str
    relative_path: str
    byte_length: int
    sha256: str
    start_utc: str
    end_utc: str


def parse_range(header: str | None, size: int) -> tuple[int, int] | None | str:
    """(first, last) inclusive for one satisfiable range, None to ignore the header (absent,
    malformed or several ranges: the whole file is sent), or "unsatisfiable"."""
    if not header or not header.startswith("bytes=") or "," in header:
        return None
    spec = header[6:].strip()
    first, dash, last = spec.partition("-")
    if not dash or not (first.isascii() and last.isascii()) or not (first.isdigit() or first == "") \
            or not (last.isdigit() or last == "") or (first == "" and last == ""):
        return None
    if first == "":                      # suffix: the last N bytes
        count = int(last)
        if count == 0 or size == 0:
            return "unsatisfiable"
        return max(0, size - count), size - 1
    start = int(first)
    end = int(last) if last else size - 1
    if start >= size or (last and end < start):
        return "unsatisfiable"
    return start, min(end, size - 1)


class SegmentStore:
    def __init__(self, index: Index, root: Path) -> None:
        self.index = index
        self.root = Path(root)

    def lookup(self, segment_id: str) -> SegmentRef | None:
        if not valid_uuid(segment_id):
            return None
        with self.index.lock:
            row = self.index.db.execute(
                "SELECT segment_id, camera_id, relative_path, byte_length, sha256, start_utc, end_utc "
                "FROM segments WHERE segment_id=? AND kind='continuous' AND integrity='verified'",
                (segment_id,)).fetchone()
        return SegmentRef(*row) if row else None

    def _open(self, ref: SegmentRef) -> tuple[int, int] | None:
        """(descriptor, size) for a confined, regular, size-matching file, else None."""
        relative = Path(ref.relative_path)
        if relative.is_absolute() or ".." in relative.parts or not relative.parts:
            return None
        try:
            root = self.root.resolve(strict=True)
            candidate = (root / relative).resolve(strict=True)
            candidate.relative_to(root)
            fd = os.open(candidate, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
        except (OSError, ValueError):
            return None
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_size != ref.byte_length:
                os.close(fd)
                return None
        except OSError:
            os.close(fd)
            return None
        return fd, info.st_size

    def serve(self, ref: SegmentRef, range_header: str | None, head: bool = False) -> Response:
        opened = self._open(ref)
        if opened is None:
            return Response(404, [("Content-Type", "text/plain; charset=utf-8")], b"Not found")
        fd, size = opened
        window = parse_range(range_header, size)
        headers = [("Content-Type", "video/mp4"), ("Accept-Ranges", "bytes"),
                   ("ETag", f'"{ref.sha256[:32]}"'), ("Cache-Control", "private, max-age=3600"),
                   ("Content-Disposition", "inline")]
        if window == "unsatisfiable":
            os.close(fd)
            return Response(416, headers + [("Content-Range", f"bytes */{size}")], b"")
        if window is None:
            first, last, status = 0, size - 1, 200
        else:
            first, last = window
            status = 206
            headers.append(("Content-Range", f"bytes {first}-{last}/{size}"))
        length = last - first + 1 if size else 0
        headers.append(("Content-Length", str(length)))
        if head:
            os.close(fd)
            return Response(status, headers, b"")
        handle = os.fdopen(fd, "rb")
        response = Response(status, headers, b"", on_close=handle.close)
        response.body = self._chunks(handle, first, length)
        return response

    @staticmethod
    def _chunks(handle, first: int, length: int) -> Iterator[bytes]:
        try:
            handle.seek(first)
            remaining = length
            while remaining > 0:
                data = handle.read(min(CHUNK, remaining))
                if not data:
                    break
                remaining -= len(data)
                yield data
        finally:
            handle.close()
