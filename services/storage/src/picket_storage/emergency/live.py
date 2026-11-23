"""Live view that adds no camera session.

Two sources, both fed by what the storage node already has:

* `latest_segment`: the newest verified segment from the index. The page plays segments
  one after the other, so the picture is about one segment length behind. This is the
  fallback ADR-0008 names and needs nothing but the media root. It works with the
  restreamer down.
* `RestreamerProxy`: a same-origin pass-through of the loopback restreamer's MP4 stream.
  The restreamer is already the only reader of the camera, so another browser reader adds a
  local reader, not a camera session. Only one upstream path template is allowed and the
  stream name comes from the node's own camera table, never from the request. The proxy is
  off unless the node configures a restreamer HTTP address, which must be loopback.
  go2rtc's HTTP API is switched off in the generated configuration today, so enabling this
  needs a configuration change in `restreamer.py` first.
"""

from __future__ import annotations

import http.client
import ipaddress
import threading
from typing import Iterator, Mapping
from urllib.parse import quote

from ..index import Index
from .http import Response

ALLOWED_UPSTREAM_PATH = "/api/stream.mp4"
MAX_PROXY_STREAMS = 4
PROXY_CONNECT_TIMEOUT = 5.0
PROXY_READ_TIMEOUT = 15.0
CHUNK = 16 * 1024


def latest_segment(index: Index, camera_id: str, after_segment_id: str | None = None) -> dict | None:
    """The newest verified continuous segment, or the first one that starts after another."""
    with index.lock:
        if after_segment_id:
            prior = index.db.execute("SELECT start_utc FROM segments WHERE segment_id=? AND camera_id=?",
                                     (after_segment_id, camera_id)).fetchone()
            if prior is None:
                after_segment_id = None
            else:
                row = index.db.execute(
                    "SELECT segment_id, start_utc, end_utc FROM segments WHERE camera_id=? AND kind='continuous' "
                    "AND integrity='verified' AND start_utc > ? ORDER BY start_utc LIMIT 1",
                    (camera_id, prior[0])).fetchone()
                return _row(row)
        row = index.db.execute(
            "SELECT segment_id, start_utc, end_utc FROM segments WHERE camera_id=? AND kind='continuous' "
            "AND integrity='verified' ORDER BY start_utc DESC LIMIT 1", (camera_id,)).fetchone()
    return _row(row)


def _row(row) -> dict | None:
    return {"segment_id": row[0], "start_utc": row[1], "end_utc": row[2]} if row else None


class RestreamerProxy:
    def __init__(self, address: str, streams: Mapping[str, str]) -> None:
        host, _, port = address.rpartition(":")
        try:
            loopback = ipaddress.ip_address(host.strip("[]")).is_loopback
        except ValueError:
            loopback = host == "localhost"
        if not loopback or not port.isdigit():
            raise ValueError("the restreamer address must be a loopback host:port")
        self.host, self.port = host.strip("[]"), int(port)
        self.streams = dict(streams)            # camera ID -> restreamer stream name
        self._slots = threading.BoundedSemaphore(MAX_PROXY_STREAMS)

    def serve(self, camera_id: str) -> Response:
        name = self.streams.get(camera_id)
        if name is None:
            return Response(404, [("Content-Type", "text/plain; charset=utf-8")], b"Not found")
        if not self._slots.acquire(blocking=False):
            return Response(503, [("Content-Type", "text/plain; charset=utf-8"), ("Retry-After", "5")],
                            b"Too many live streams")
        connection = http.client.HTTPConnection(self.host, self.port, timeout=PROXY_CONNECT_TIMEOUT)
        released = []

        def close() -> None:
            connection.close()
            if not released:
                released.append(True)
                self._slots.release()

        try:
            connection.request("GET", f"{ALLOWED_UPSTREAM_PATH}?src={quote(name, safe='')}",
                               headers={"Accept": "video/mp4"})
            upstream = connection.getresponse()
            if upstream.status != 200:
                close()
                return Response(502, [("Content-Type", "text/plain; charset=utf-8")], b"Live view is not available")
            if connection.sock is not None:
                connection.sock.settimeout(PROXY_READ_TIMEOUT)
        except (OSError, http.client.HTTPException):
            close()
            return Response(502, [("Content-Type", "text/plain; charset=utf-8")], b"Live view is not available")

        def chunks() -> Iterator[bytes]:
            try:
                while True:
                    data = upstream.read(CHUNK)
                    if not data:
                        return
                    yield data
            except (OSError, http.client.HTTPException):
                return
            finally:
                close()

        return Response(200, [("Content-Type", "video/mp4"), ("Cache-Control", "no-store")], chunks(), on_close=close)
