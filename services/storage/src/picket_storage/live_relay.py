"""``GET /v1/cameras/{camera}/live``: the restreamer's stream for one camera, for the hub (ADR-0029).

The hub runs on another host and holds no camera credential. It reads live video from this
node over the same mutual-TLS listener as everything else, and FFmpeg on the hub turns the
stream into HLS. The node does the least it can:

  * it opens one reader on the restreamer's control API (a Unix socket, see restreamer.py) and
    copies the selected profile's bytes through; readers share go2rtc's source, so each viewer does
    not open another camera session;
  * the restreamer produces the fragmented MP4 (``/api/stream.mp4``), so the node starts no
    FFmpeg and does not transcode or parse video; both live profiles use AAC audio from main;
  * at most ``restream.live_relays`` streams run at once, each a thread and a few buffers.

The hub role only; any other role gets 403. The body has no Content-Length and ends when the
connection closes. A stream that gives no byte within ``FIRST_BYTE_SECONDS`` is 503.
"""

from __future__ import annotations

import http.client
import threading
from urllib.parse import quote

from .node_routes import NodeContext, camera_of
from .restreamer import UnixHTTPConnection, live_stream_name
from .server import ApiError, Request, Response, Router

FIRST_BYTE_SECONDS = 20.0
IDLE_SECONDS = 20.0         # no byte for this long ends a running relay
CHUNK_BYTES = 64 * 1024


def _unavailable(code: str, message: str) -> ApiError:
    return ApiError(503, code, message, {"Retry-After": "5"})


class _Relay:
    """One open upstream reader and the slot it holds. ``close`` is safe to call twice."""

    def __init__(self, connection: UnixHTTPConnection, slots: threading.BoundedSemaphore) -> None:
        self.connection = connection
        self.slots = slots
        self._closed = False
        self._lock = threading.Lock()

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
        try:
            self.connection.close()
        finally:
            self.slots.release()


def read_live(request: Request) -> Response:
    context: NodeContext = request.context
    if request.peer is None or request.peer.role != "hub":
        raise ApiError(403, "forbidden", "only the hub may read live video")
    camera = camera_of(context, request.params["camera"])
    profile = request.query.get("profile", "hd")
    if profile not in ("sd", "hd"):
        raise ApiError(400, "invalid_profile", "profile must be sd or hd")
    service = context.service
    restreamer = getattr(service, "restreamer", None)
    socket_path = getattr(restreamer, "api_socket", None)
    if context.config.live_relays == 0 or socket_path is None or getattr(service, "live_slots", None) is None:
        reason = ("this node does not relay live video" if context.config.live_relays == 0 or restreamer is None
                  else "the restreamer control socket is not available; its path may be too long")
        raise _unavailable("live_disabled", reason)
    slots: threading.BoundedSemaphore = service.live_slots
    if not slots.acquire(blocking=False):
        raise _unavailable("live_busy", "every live relay slot is in use")
    connection = UnixHTTPConnection(socket_path, timeout=FIRST_BYTE_SECONDS)
    relay = _Relay(connection, slots)
    try:
        source = live_stream_name(camera, profile)
        connection.request("GET", f"/api/stream.mp4?src={quote(source, safe='')}")
        upstream = connection.getresponse()
        if upstream.status != 200:
            raise _unavailable("live_unavailable", "the camera's stream is not available")
        first = upstream.read1(CHUNK_BYTES)
        if not first:
            raise _unavailable("live_unavailable", "the camera's stream gave no data")
        connection.sock.settimeout(IDLE_SECONDS)
    except ApiError:
        relay.close()
        raise
    except (OSError, http.client.HTTPException):
        relay.close()
        raise _unavailable("live_unavailable", "the camera's stream is not available") from None
    except BaseException:
        relay.close()
        raise

    def body():
        yield first
        while True:
            try:
                chunk = upstream.read1(CHUNK_BYTES)
            except (OSError, http.client.HTTPException):
                return   # the stream ended or stalled; the hub's FFmpeg sees the end of its input
            if not chunk:
                return
            yield chunk

    return Response(200, content_type="video/mp4", headers={"Cache-Control": "no-store"}, stream=body(),
                    on_close=relay.close)


def register_live_routes(router: Router) -> None:
    # Both roles reach the handler so that the wrong one gets 403, not the router's 401.
    router.add("GET", "/v1/cameras/{camera}/live", read_live, roles=("hub", "vision"))
