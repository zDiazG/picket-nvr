"""``GET /v1/media/{id}``: one published segment or clip, for the hub, with byte ranges.

The hub plays archive footage through this route, so it behaves like a small static file
server with three fixed properties:

  * the body streams from disk in chunks; a file is never read whole;
  * the ETag is the SHA-256 the sidecar recorded at publication, so it never changes for an
    item and costs no disk read;
  * the path comes from the index row of the ID, never from the request.

Range: one range of the forms ``a-b``, ``a-`` and ``-n``. A range that starts at or after the
end, or a suffix of zero, is 416 with ``Content-Range: bytes */length``. Several ranges, or a
unit other than bytes, are answered as if no Range header was sent, which RFC 9110 allows.
An ID that is unknown, was removed by retention, or whose file is gone or not verified is 404.
Another role than ``hub`` is 403.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Iterator

from .ids import valid_uuid
from .node_routes import NodeContext
from .server import ApiError, Request, Response, Router

CHUNK_BYTES = 256 * 1024
RANGE = re.compile(r"^bytes=(\d*)-(\d*)$")


def parse_range(header: str | None, length: int) -> tuple[int, int] | None:
    """The inclusive byte range to send, or None for the whole file. Raises ApiError 416."""
    if header is None:
        return None
    match = RANGE.match(header.strip())
    if match is None:
        return None
    first, last = match.groups()
    unsatisfiable = ApiError(416, "range_not_satisfiable", "the range lies outside the file",
                             {"Content-Range": f"bytes */{length}"})
    if first == "":
        if last == "" or int(last) == 0:
            raise unsatisfiable
        count = min(int(last), length)
        return length - count, length - 1
    start = int(first)
    end = length - 1 if last == "" else min(int(last), length - 1)
    if start >= length or (last != "" and int(last) < start):
        raise unsatisfiable
    return start, end


def _etag_matches(header: str | None, etag: str) -> bool:
    if not header:
        return False
    for candidate in header.split(","):
        candidate = candidate.strip()
        if candidate == "*" or candidate.removeprefix("W/") == etag:
            return True
    return False


def _stream(stream, first: int, last: int) -> Iterator[bytes]:
    stream.seek(first)
    remaining = last - first + 1
    while remaining > 0:
        block = stream.read(min(CHUNK_BYTES, remaining))
        if not block:
            return   # the file got shorter than the index says; the framing check closes the connection
        remaining -= len(block)
        yield block


def read_media(request: Request) -> Response:
    context: NodeContext = request.context
    if request.peer is None or request.peer.role != "hub":
        raise ApiError(403, "forbidden", "only the hub may read media")
    media_id = request.params["id"]
    entry = context.index.media_entry(media_id) if valid_uuid(media_id) else None
    if entry is None or entry[3] != "verified":
        raise ApiError(404, "not_found", "no such media")
    relative, size, digest, _integrity = entry
    root = context.root.resolve()
    path = (context.root / relative).resolve()
    if root not in path.parents:
        raise ApiError(404, "not_found", "no such media")
    etag = f'"{digest}"'
    base = {"ETag": etag, "Accept-Ranges": "bytes", "Cache-Control": "private, no-cache"}
    if _etag_matches(request.header("If-None-Match"), etag):
        return Response(304, None, headers=base)
    # Open first: a file that retention removes while it is sent stays readable through this handle.
    try:
        stream = path.open("rb")
    except (FileNotFoundError, NotADirectoryError):
        raise ApiError(404, "not_found", "no such media") from None
    try:
        actual = os.fstat(stream.fileno()).st_size
        if actual != size:
            raise ApiError(404, "not_found", "no such media")
        selected = parse_range(request.header("Range"), size)
    except BaseException:
        stream.close()
        raise
    first, last = selected if selected else (0, size - 1)
    headers = dict(base, **{"Content-Length": str(last - first + 1)})
    status = 200
    if selected:
        status = 206
        headers["Content-Range"] = f"bytes {first}-{last}/{size}"
    return Response(status, content_type="video/mp4", headers=headers, stream=_stream(stream, first, last),
                    on_close=stream.close)


def register_media_routes(router: Router) -> None:
    # Both roles reach the handler so that the wrong one gets 403, not the router's 401.
    router.add("GET", "/v1/media/{id}", read_media, roles=("hub", "vision"))
