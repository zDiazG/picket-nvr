"""A stand-in storage node over real mutual TLS.

It serves the node routes the hub uses (`/v1/health`, `/v1/coverage`, `/v1/media/{id}`) from
fragmented MP4 files made by FFmpeg. It demands a client certificate that chains to the CA and
carries a hub URI, answers 403 otherwise, and records what it saw.
"""

from __future__ import annotations

import json
import re
import ssl
import subprocess
import threading
import time
import uuid
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

BASE = datetime(2026, 11, 14, 10, 0, 0, tzinfo=timezone.utc)


def fmt(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


class StubStorage:
    def __init__(self, certificate: Path, key: Path, ca: Path, files: dict[str, Path],
                 intervals: list[dict], camera: str = "cam01", page_size: int = 1, role: str = "storage") -> None:
        self.files, self.intervals, self.camera, self.page_size, self.role = files, intervals, camera, page_size, role
        self.requests: list[dict] = []
        # Camera writes: (method, path) -> (status, body). Received bodies are kept in `writes`.
        self.answers: dict[tuple[str, str], tuple[int, dict]] = {}
        self.writes: list[dict] = []
        self.write_request_ids: list[str | None] = []   # X-Request-Id of each entry in `writes`, same order
        # Other GET routes: path -> (status, body), for example the node's camera list or PTZ presets.
        self.get_answers: dict[str, tuple[int, dict]] = {}
        self.connections: list[ssl.SSLSocket] = []
        self.clients: list[list[str]] = []
        self.instance_id = "0b1f6e52-3d4a-4c1e-9a77-5d2c1f0e8a11"
        self.ready, self.health_status = True, 200
        self.free_bytes, self.reserve_bytes, self.open_alerts = 400 * 10**9, 50 * 10**9, 0
        self.recorder_state = "recording"
        # GET /v1/cameras/{id}/live: None serves a synthetic H.264 stream made by FFmpeg until the
        # client leaves; (status, code) answers that error instead.
        self.live_error: tuple[int, str] | None = None
        self.live_errors: dict[str, tuple[int, str]] = {}
        self.live_requests: list[str] = []
        self.live_profiles: list[str] = []
        # (method, path) -> seconds to wait before answering a write; a client that gives up first sees no answer.
        self.delays: dict[tuple[str, str], float] = {}
        self.live_closed = 0
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(str(certificate), str(key))
        context.load_verify_locations(str(ca))
        context.verify_mode = ssl.CERT_REQUIRED
        stub = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):
                pass

            def send_json(self, status: int, body: dict) -> None:
                data = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def write(self, method: str) -> None:
                uris = [v for k, v in self.connection.getpeercert().get("subjectAltName", ()) if k == "URI"]
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"null")
                path = urlsplit(self.path).path
                stub.writes.append({"method": method, "path": path, "body": body})
                stub.write_request_ids.append(self.headers.get("X-Request-Id"))
                time.sleep(stub.delays.get((method, path), 0.0))
                if not any(u.startswith("urn:picket:node:hub:") for u in uris):
                    return self.send_json(403, {"code": "forbidden", "message": "role", "request_id": "x"})
                status, answer = stub.answers.get((method, path), (404, {"code": "not_found", "message": "no",
                                                                          "request_id": "x"}))
                self.send_json(status, answer)

            def do_POST(self) -> None:
                self.write("POST")

            def do_PATCH(self) -> None:
                self.write("PATCH")

            def do_PUT(self) -> None:
                self.write("PUT")

            def do_DELETE(self) -> None:
                self.write("DELETE")

            def do_GET(self) -> None:
                uris = [v for k, v in self.connection.getpeercert().get("subjectAltName", ()) if k == "URI"]
                stub.clients.append(uris)
                parts = urlsplit(self.path)
                query = {k: v[0] for k, v in parse_qs(parts.query).items()}
                stub.requests.append({"path": parts.path, "query": query, "range": self.headers.get("Range")})
                if not any(u.startswith("urn:picket:node:hub:") for u in uris):
                    return self.send_json(403, {"code": "forbidden", "message": "role", "request_id": "x"})
                if parts.path == "/v1/health":
                    if stub.health_status != 200:
                        return self.send_json(stub.health_status, {"code": "node_error", "message": "x",
                                                                   "request_id": "x"})
                    return self.send_json(200, stub.health())
                if parts.path == "/v1/coverage":
                    return self.coverage(query)
                live = re.fullmatch(r"/v1/cameras/([a-z0-9-]+)/live", parts.path)
                if live:
                    return self.live(live.group(1), parse_qs(parts.query).get("profile", ["hd"])[0])
                match = re.fullmatch(r"/v1/media/([0-9a-f-]{36})", parts.path)
                if match:
                    return self.media(match.group(1))
                if parts.path in stub.get_answers:
                    return self.send_json(*stub.get_answers[parts.path])
                self.send_json(404, {"code": "not_found", "message": "no", "request_id": "x"})

            def live(self, camera: str, profile: str) -> None:
                stub.live_requests.append(camera)
                stub.live_profiles.append(profile)
                error = stub.live_errors.get(profile, stub.live_error)
                if error is not None:
                    status, code = error
                    return self.send_json(status, {"code": code, "message": "no", "request_id": "x"})
                process = subprocess.Popen(
                    ["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-re", "-f", "lavfi", "-i",
                     "testsrc=size=320x240:rate=10", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                     "-g", "10", "-f", "mp4", "-movflags", "frag_keyframe+empty_moov+default_base_moof", "pipe:1"],
                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
                self.send_response(200)
                self.send_header("Content-Type", "video/mp4")
                self.send_header("Connection", "close")
                self.end_headers()
                self.close_connection = True
                try:
                    while chunk := process.stdout.read1(65536):
                        self.wfile.write(chunk)
                except OSError:
                    pass
                finally:
                    process.kill()
                    process.wait()
                    process.stdout.close()
                    stub.live_closed += 1

            def coverage(self, query: dict) -> None:
                if query.get("camera") != stub.camera:
                    return self.send_json(404, {"code": "not_found", "message": "no", "request_id": "x"})
                low = datetime.strptime(query["from"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
                high = datetime.strptime(query["to"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
                items = []
                for item in stub.intervals:   # clipped to the window, like the real node
                    start, end = max(item["start"], low), min(item["end"], high)
                    if end > start:
                        body = {"start_utc": fmt(start), "end_utc": fmt(end), "state": item["state"]}
                        if "media_ids" in item:
                            body["media_ids"] = item["media_ids"]
                        if "segments" in item:   # passed through as the node answers it
                            body["segments"] = item["segments"]
                        items.append(body)
                offset = int(query.get("cursor") or 0)
                page = items[offset:offset + stub.page_size]
                more = offset + stub.page_size < len(items)
                self.send_json(200, {"camera_id": stub.camera, "intervals": page,
                                     "next_cursor": str(offset + stub.page_size) if more else None})

            def media(self, media_id: str) -> None:
                path = stub.files.get(media_id)
                if path is None:
                    return self.send_json(404, {"code": "not_found", "message": "no", "request_id": "x"})
                data = path.read_bytes()
                wanted = self.headers.get("Range")
                status, headers, body = 200, {}, data
                if wanted:
                    first, _, last = wanted.removeprefix("bytes=").partition("-")
                    start = int(first)
                    end = min(int(last), len(data) - 1) if last else len(data) - 1
                    if start >= len(data):
                        return self.send_json(416, {"code": "range_not_satisfiable", "message": "no",
                                                    "request_id": "x"})
                    status, body = 206, data[start:end + 1]
                    headers["Content-Range"] = f"bytes {start}-{end}/{len(data)}"
                self.send_response(status)
                self.send_header("Content-Type", "video/mp4")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Accept-Ranges", "bytes")
                for name, value in headers.items():
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(body)

        class Server(ThreadingHTTPServer):
            daemon_threads = True

            def handle_error(self, request, client_address) -> None:   # failed handshakes are expected
                pass

            def get_request(self):
                sock, address = self.socket.accept()
                sock.settimeout(10)
                wrapped = context.wrap_socket(sock, server_side=True)
                stub.connections.append(wrapped)
                return wrapped, address

        self.server = Server(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def health(self) -> dict:
        if self.role == "vision":
            return {"role": "vision", "instance_id": self.instance_id, "version": "0.1.0", "ready": self.ready,
                    "cameras": [{"camera_id": self.camera, "capture": "capturing", "recording": "spooling",
                                 "detection": "off", "last_frame_utc": fmt(BASE),
                                 "fallback": {"enabled": True, "sessions": 1, "profile": "sub",
                                              "audio_state": "with_audio",
                                              "state": "recording"}}],
                    "spool": {"used_bytes": 1024, "max_bytes": 100000, "storage_reachable": False,
                              "fallback_active": True}, "open_alerts": self.open_alerts}
        return {"role": "storage", "instance_id": self.instance_id, "version": "0.1.0", "ready": self.ready,
                "recorders": [{"camera_id": self.camera, "state": self.recorder_state, "last_segment_utc": fmt(BASE)}],
                "reserve": {"free_bytes": self.free_bytes, "reserve_bytes": self.reserve_bytes},
                "open_alerts": self.open_alerts}

    def stop(self) -> None:
        """Close the listening socket and every open connection, so the next request fails."""
        self.server.shutdown()
        self.server.server_close()
        for connection in self.connections:
            try:
                connection.shutdown(2)
            except OSError:
                pass
            connection.close()

    @property
    def url(self) -> str:
        return f"https://127.0.0.1:{self.server.server_address[1]}"

    def __enter__(self) -> "StubStorage":
        self.thread.start()
        return self

    def __exit__(self, *exc) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(5)


def new_media_id() -> str:
    return str(uuid.uuid4())
