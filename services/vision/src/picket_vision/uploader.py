"""Delivery of spooled media to the storage node.

``Uploader`` is the interface the spool drains through. ``HttpsUploader`` speaks the storage
OpenAPI over mutual TLS with the standard library only:

* ``PUT /v1/segments/{id}`` for fallback segments (continuous footage recorded while storage
  was unreachable),
* ``PUT /v1/clips/{id}`` for kept clips,
* ``POST /v1/activity`` for activity windows, so storage can apply the recording mode.

Both are idempotent for the same id and checksum (200 with the prior outcome, 201 on first
publication), so a retry after a lost answer is safe. 409, 400 and 413 are permanent for the
item (``UploadRejected``), except a 400 with code ``unknown_camera``, which is transient; everything else, including an unreachable node, 401 and 5xx, is a
transient ``UploadError`` and the spool keeps the item. A spool file that is no longer on disk
raises ``SpoolFileMissing`` before any request is sent; the spool drops that item.
"""

from __future__ import annotations

import http.client
import json
import ssl
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Protocol
from urllib.parse import quote, urlencode, urlsplit

CHUNK = 1024 * 1024


class UploadError(RuntimeError):
    """Delivery failed for now. The item stays in the spool."""


class UploadRejected(UploadError):
    """Storage refused this item for good (400, 409 or 413). Retrying cannot help."""


class SpoolFileMissing(UploadError):
    """The spooled media is no longer on disk. Storage was not asked about the item, and the link
    is not the cause, so the spool drops the record and moves on."""


@dataclass(frozen=True)
class Receipt:
    media_id: str
    sha256: str
    byte_length: int
    camera_id: str
    already_present: bool = False


@dataclass(frozen=True)
class ActivityReceipt:
    report_id: str
    applied: int
    ignored: int


class Uploader(Protocol):
    def put_segment(self, path: Path, metadata: dict) -> Receipt:
        """Upload a fallback segment. ``metadata``: segment_id, camera_id, start_utc, end_utc,
        profile, init_byte_length, sha256, byte_length."""

    def put_clip(self, path: Path, metadata: dict) -> Receipt:
        """Upload a kept clip. ``metadata``: clip-metadata fields (clip_id, camera_id, producer_id,
        start_utc, end_utc, source.profile, sha256, byte_length, ...)."""

    def post_activity(self, report_id: str, camera_id: str, windows: list[dict]) -> ActivityReceipt:
        """Report activity windows (contract ActivityWindow objects). Idempotent by window id and
        revision. ``UploadRejected`` when storage refuses the report for good."""

    def ping(self) -> bool:
        """True when storage answers. Used to judge reachability while nothing is queued."""


class FakeUploader:
    """In-memory storage for tests. ``online`` and ``fail_next`` simulate outages; the same id
    with another checksum is a conflict, the same id and checksum answers again without storing."""

    def __init__(self) -> None:
        self.online = True
        self.fail_next = 0
        self.lose_answer_next = 0   # stores the item, then fails as if the answer got lost
        self.reject_ids: set[str] = set()
        self.store: dict[str, tuple[str, int, str]] = {}   # id -> (sha256, bytes, kind)
        self.calls: list[str] = []
        self.activity: dict[str, dict] = {}        # window_id -> window with the highest revision
        self.activity_reports: list[str] = []
        self.lock = threading.Lock()

    def _put(self, kind: str, media_id: str, path: Path, metadata: dict) -> Receipt:
        with self.lock:
            self.calls.append(media_id)
            if not path.exists():
                raise SpoolFileMissing("the spooled file is not on disk")
            if not self.online:
                raise UploadError("storage unreachable")
            if self.fail_next > 0:
                self.fail_next -= 1
                raise UploadError("storage answered 503")
            if media_id in self.reject_ids:
                raise UploadRejected("storage answered 409")
            data = path.read_bytes()
            import hashlib
            digest = hashlib.sha256(data).hexdigest()
            if digest != metadata["sha256"] or len(data) != metadata["byte_length"]:
                raise UploadRejected("storage answered 400")
            previous = self.store.get(media_id)
            if previous is not None and previous[0] != digest:
                raise UploadRejected("storage answered 409")
            self.store.setdefault(media_id, (digest, len(data), kind))
            if self.lose_answer_next > 0:
                self.lose_answer_next -= 1
                raise UploadError("answer lost")
            return Receipt(media_id, digest, len(data), metadata["camera_id"], already_present=previous is not None)

    def put_segment(self, path: Path, metadata: dict) -> Receipt:
        return self._put("segment", metadata["segment_id"], path, metadata)

    def put_clip(self, path: Path, metadata: dict) -> Receipt:
        return self._put("clip", metadata["clip_id"], path, metadata)

    def post_activity(self, report_id: str, camera_id: str, windows: list[dict]) -> ActivityReceipt:
        with self.lock:
            if not self.online:
                raise UploadError("storage unreachable")
            if self.fail_next > 0:
                self.fail_next -= 1
                raise UploadError("storage answered 503")
            self.activity_reports.append(report_id)
            applied = ignored = 0
            for window in windows:
                known = self.activity.get(window["window_id"])
                if known is not None and known["revision"] >= window["revision"]:
                    ignored += 1
                else:
                    self.activity[window["window_id"]] = dict(window, camera_id=camera_id)
                    applied += 1
            return ActivityReceipt(report_id, applied, ignored)

    def ping(self) -> bool:
        return self.online


STORAGE_URI_PREFIX = "urn:picket:node:storage:"


def expected_uri(node_id: str) -> str:
    return STORAGE_URI_PREFIX + node_id


def identity_matches(peer: dict, node_id: str) -> bool:
    """The storage certificate must carry the URI name ``urn:picket:node:storage:<node_id>``,
    compared exactly (ADR-0005, issued by ``pki``). A substring or subject-only match is not enough."""
    wanted = expected_uri(node_id)
    return any(kind == "URI" and value == wanted for kind, value in peer.get("subjectAltName", ()))


# A 400 whose code says the item is fine and storage is not ready for it yet. Storage answers
# unknown_camera while a camera is being added to the two nodes one after the other.
TRANSIENT_CODES = frozenset({"unknown_camera"})


def _error_code(raw: bytes) -> str:
    try:
        code = json.loads(raw).get("code", "")
    except (ValueError, AttributeError):
        return ""
    return code if isinstance(code, str) else ""


class HttpsUploader:
    def __init__(
        self,
        base_url: str,
        storage_node_id: str,
        *,
        certificate: Path | None = None,
        key: Path | None = None,
        ca: Path | None = None,
        timeout: float = 60.0,
        connection_factory: Callable[[str, int, float], http.client.HTTPConnection] | None = None,
    ) -> None:
        parts = urlsplit(base_url)
        if parts.scheme != "https" or not parts.hostname or parts.path not in ("", "/"):
            raise ValueError("the storage URL must be https://host:port")
        self.host = parts.hostname
        self.port = parts.port or 443
        self.storage_node_id = storage_node_id
        self.timeout = timeout
        self._factory = connection_factory
        self._context: ssl.SSLContext | None = None
        if connection_factory is None:
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            context.minimum_version = ssl.TLSVersion.TLSv1_2
            context.check_hostname = False   # the node is addressed by IP; identity is checked below
            context.verify_mode = ssl.CERT_REQUIRED
            if ca is not None:
                context.load_verify_locations(cafile=str(ca))
            if certificate is not None:
                context.load_cert_chain(str(certificate), str(key) if key else None)
            self._context = context

    def _connect(self) -> http.client.HTTPConnection:
        if self._factory is not None:
            return self._factory(self.host, self.port, self.timeout)
        return http.client.HTTPSConnection(self.host, self.port, timeout=self.timeout, context=self._context)

    def _check_peer(self, conn: http.client.HTTPConnection) -> None:
        sock = getattr(conn, "sock", None)
        if isinstance(sock, ssl.SSLSocket):
            peer = sock.getpeercert()
            if not peer or not identity_matches(peer, self.storage_node_id):
                raise UploadError("the storage certificate does not carry the expected storage node name")

    def _request(self, method: str, target: str, headers: dict[str, str], body: Path | bytes | None) -> tuple[int, bytes]:
        # The file is opened before the connection exists: a file that vanished since the caller
        # checked it is reported without a connection or a request. An open handle stays readable
        # if the file is removed later, so the send below cannot see the spool item disappear.
        stream = None
        if isinstance(body, Path):
            try:
                stream = body.open("rb")
            except FileNotFoundError:
                raise SpoolFileMissing("the spooled file is not on disk") from None
        conn = self._connect()
        try:
            conn.putrequest(method, target)
            for name, value in headers.items():
                conn.putheader(name, value)
            conn.endheaders()
            self._check_peer(conn)
            if isinstance(body, bytes):
                conn.send(body)
            elif stream is not None:
                while chunk := stream.read(CHUNK):
                    conn.send(chunk)
            response = conn.getresponse()
            return response.status, response.read(1 << 16)
        except UploadError:
            raise
        except (OSError, http.client.HTTPException, ssl.SSLError) as exc:
            raise UploadError(f"storage unreachable ({type(exc).__name__})") from None
        finally:
            if stream is not None:
                stream.close()
            conn.close()

    def ping(self) -> bool:
        try:
            status, _ = self._request("GET", "/v1/health", {}, None)
        except UploadError:
            return False
        return status == 200

    def _put(self, route: str, media_id: str, query: dict[str, str], path: Path, metadata: dict) -> Receipt:
        try:
            size = path.stat().st_size
        except FileNotFoundError:
            raise SpoolFileMissing("the spooled file is not on disk") from None
        if size != metadata["byte_length"]:
            raise UploadRejected("the spooled file does not match its metadata")
        headers = {"Content-Type": "video/mp4",
                   "Content-Length": str(size), "Content-SHA256": metadata["sha256"]}
        target = f"/v1/{route}/{quote(media_id, safe='')}?{urlencode(query)}"
        status, raw = self._request("PUT", target, headers, path)
        if status in (200, 201):
            try:
                answer = json.loads(raw)
                receipt = Receipt(answer["media_id"], answer["sha256"], int(answer["byte_length"]),
                                  answer["camera_id"], already_present=status == 200)
            except (ValueError, KeyError, TypeError):
                raise UploadError("storage sent an unreadable receipt") from None
            return receipt
        if status == 400 and _error_code(raw) in TRANSIENT_CODES:
            raise UploadError(f"storage answered 400 {_error_code(raw)}")
        if status in (400, 409, 413):
            raise UploadRejected(f"storage answered {status}")
        raise UploadError(f"storage answered {status}")

    def post_activity(self, report_id: str, camera_id: str, windows: list[dict]) -> ActivityReceipt:
        body = json.dumps({"report_id": report_id, "camera_id": camera_id, "windows": windows},
                          separators=(",", ":")).encode()
        status, raw = self._request("POST", "/v1/activity",
                                    {"Content-Type": "application/json", "Content-Length": str(len(body))}, body)
        if status == 200:
            try:
                answer = json.loads(raw)
                return ActivityReceipt(answer["report_id"], int(answer["applied"]), int(answer["ignored"]))
            except (ValueError, KeyError, TypeError):
                raise UploadError("storage sent an unreadable activity receipt") from None
        if status == 404 or (status == 400 and _error_code(raw) in TRANSIENT_CODES):
            raise UploadError(f"storage answered {status}: camera not known yet")
        if status == 400:
            raise UploadRejected("storage answered 400")
        raise UploadError(f"storage answered {status}")

    def put_segment(self, path: Path, metadata: dict) -> Receipt:
        query = {"camera": metadata["camera_id"], "start_utc": metadata["start_utc"], "end_utc": metadata["end_utc"],
                 "profile": metadata.get("profile", "main"), "init_byte_length": str(metadata["init_byte_length"])}
        return self._put("segments", metadata["segment_id"], query, path, metadata)

    def put_clip(self, path: Path, metadata: dict) -> Receipt:
        query = {"camera": metadata["camera_id"], "producer_id": metadata["producer_id"],
                 "start_utc": metadata["start_utc"], "end_utc": metadata["end_utc"],
                 "profile": metadata.get("source", {}).get("profile", "main")}
        return self._put("clips", metadata["clip_id"], query, path, metadata)
