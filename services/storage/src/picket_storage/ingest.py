"""Clip ingest (``PUT /v1/clips/{id}``) and fallback segment ingest (``PUT /v1/segments/{id}``).

Both follow the storage design, "Uploads and events": the producer keeps ID, checksum and
payload until it sees a success status; the node stages and verifies the upload, publishes it
through the same path as the recorder (probe, hash, rename, sidecar), then records the receipt
before it answers. Per ID:

  same ID, same content, published     200 with the prior receipt, nothing is written again
  same ID, other checksum or camera    409 ``checksum_conflict``, checked before the body is read
  same ID while another upload runs    503 ``busy`` with Retry-After
  new ID                               201 with the receipt

A receipt row exists from the start (``publishing``) so that a crash after the sidecar and
before the receipt completes is reconciled by the producer's retry: the sidecar on disk, with
the same checksum, completes the receipt without reading the body again.

A body that does not match its checksum is deleted. Media that matches its checksum but fails
verification (no video, not fragmented, wrong initialization length, duration far from the
declared window) is quarantined by the publish step and refused with 400 ``invalid_media``;
the receipt is dropped so a corrected upload under the same ID is a new upload.

The staging file lives in ``.staging/_ingest``, outside every per-camera staging directory the
recorders reconcile.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
from datetime import timedelta
from pathlib import Path

from . import media, retention
from .ids import valid_uuid
from .node_routes import NodeContext, camera_of, timestamp
from .publish import MediaConflict, publish_segment, relative_path_for
from .server import ApiError, Request, Response, Router

MAX_BODY_BYTES = 2 * 1024**3
MAX_DURATION = timedelta(hours=24)
MAX_DURATION_SKEW_S = 2.0
SHA256 = re.compile(r"^[0-9a-f]{64}$")
UUID_V7 = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
CLIP_PARAMETERS = {"camera", "producer_id", "start_utc", "end_utc", "profile"}
SEGMENT_PARAMETERS = {"camera", "profile", "init_byte_length", "start_utc", "end_utc"}


def staging_dir(root: Path) -> Path:
    return root / ".staging" / "_ingest"


def _receipt_body(kind: str, sidecar: dict) -> dict:
    body = {
        "media_id": sidecar["clip_id"] if kind == "clip" else sidecar["segment_id"],
        "camera_id": sidecar["camera_id"],
        "sha256": sidecar["sha256"],
        "byte_length": sidecar["byte_length"],
        "published_utc": sidecar["created_utc"],
    }
    if kind == "segment":
        body["kind"] = "continuous"
        body["origin"] = "fallback"
    return body


def _declared(request: Request, kind: str) -> dict:
    """Validate everything the request declares, before any state changes."""
    unknown = set(request.query) - (CLIP_PARAMETERS if kind == "clip" else SEGMENT_PARAMETERS)
    if unknown:
        raise ApiError(400, "bad_request", f"unknown query parameter: {sorted(unknown)[0]}")
    media_id = request.params["id"]
    if kind == "clip" and not valid_uuid(media_id):
        raise ApiError(400, "invalid_identifier", "the clip ID must be a UUID")
    if kind == "segment" and not UUID_V7.match(media_id):
        raise ApiError(400, "invalid_identifier", "the segment ID must be a UUIDv7")
    context: NodeContext = request.context
    try:
        camera = camera_of(context, request.query.get("camera"))
    except ApiError as exc:
        if exc.status == 404:
            raise ApiError(400, "unknown_camera", "this node does not record that camera") from exc
        raise
    start = timestamp(request.query.get("start_utc"), "start_utc")
    end = timestamp(request.query.get("end_utc"), "end_utc")
    if end <= start or end - start > MAX_DURATION:
        raise ApiError(400, "invalid_window", "end_utc must be after start_utc by at most 24 hours")
    digest = (request.header("Content-SHA256") or "")
    if not SHA256.match(digest):
        raise ApiError(400, "invalid_checksum", "Content-SHA256 must be 64 lowercase hex digits")
    if request.content_length < 1:
        raise ApiError(400, "bad_request", "an upload has at least one byte")
    declared = {"media_id": media_id, "camera": camera, "start": start, "end": end, "sha256": digest,
                "length": request.content_length}
    if kind == "clip":
        producer = request.query.get("producer_id", "")
        if not valid_uuid(producer):
            raise ApiError(400, "invalid_identifier", "producer_id must be a UUID")
        declared["producer_id"] = producer
        profile = request.query.get("profile", "main")
        if profile not in ("main", "sub"):
            raise ApiError(400, "invalid_profile", "profile must be main or sub")
        declared["profile"] = profile
    else:
        profile = request.query.get("profile")
        if profile not in ("secondary", "main", "sub"):
            raise ApiError(400, "invalid_profile", "profile must be main, sub or secondary")
        init = request.query.get("init_byte_length", "")
        if not init.isdigit() or len(init) > 12:
            raise ApiError(400, "bad_request", "init_byte_length must be a non-negative integer")
        declared["profile"] = "sub" if profile == "secondary" else profile
        declared["init_bytes"] = int(init)
    return declared


def _reconcile_stale(context: NodeContext, kind: str, receipt) -> dict | None:
    """A ``publishing`` row from an earlier run: complete it from the sidecar when the item
    was published with the same checksum, otherwise tell the caller to upload again."""
    sidecar_path = (context.root / receipt.relative_path).with_suffix(".json")
    media_path = context.root / receipt.relative_path
    if not sidecar_path.is_file() or not media_path.is_file():
        return None
    try:
        sidecar = json.loads(sidecar_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if sidecar.get("sha256") != receipt.sha256 or sidecar.get("byte_length") != receipt.byte_length:
        return None
    context.index.add_sidecar(sidecar)
    body = _receipt_body(kind, sidecar)
    context.state.complete(receipt.media_id, body)
    return body


def _stage(request: Request, context: NodeContext, declared: dict) -> Path:
    """Write the body to a private staging file, hashing as it goes. The file is removed on
    any failure, so a refused or interrupted upload leaves nothing behind."""
    free = retention.free_bytes(context.root)
    if free < declared["length"] + context.config.reserve_bytes:
        raise ApiError(503, "storage_reserve", "not enough free space above the reserve",
                       {"Retry-After": "300"})
    folder = staging_dir(context.root)
    folder.mkdir(parents=True, exist_ok=True, mode=0o750)
    staged = folder / f"{declared['media_id']}.{secrets.token_hex(4)}.part"
    digest = hashlib.sha256()
    try:
        with staged.open("wb") as stream:
            for chunk in request.body.chunks():
                digest.update(chunk)
                stream.write(chunk)
            stream.flush()
            os.fsync(stream.fileno())
        if digest.hexdigest() != declared["sha256"]:
            raise ApiError(400, "checksum_mismatch", "the body does not match Content-SHA256")
    except BaseException:
        staged.unlink(missing_ok=True)
        raise
    return staged


def _ingest(request: Request, kind: str) -> Response:
    context: NodeContext = request.context
    declared = _declared(request, kind)
    media_id = declared["media_id"]
    camera = declared["camera"].id
    relative = relative_path_for("clip" if kind == "clip" else "continuous", camera, declared["start"], media_id)
    begun = context.state.begin(
        media_id=media_id, kind=kind, camera_id=camera, sha256=declared["sha256"],
        byte_length=declared["length"], relative_path=relative, source_node=request.peer.node_id)
    if begun.outcome == "conflict":
        raise ApiError(409, "checksum_conflict", "this ID exists with different content")
    if begun.outcome == "published":
        return Response(200, begun.receipt.response)
    if begun.outcome == "busy":
        raise ApiError(503, "busy", "this ID is being uploaded", {"Retry-After": "5"})
    if begun.outcome == "stale":
        prior = _reconcile_stale(context, kind, begun.receipt)
        if prior is not None:
            return Response(200, prior)

    try:
        staged = _stage(request, context, declared)
        try:
            options = dict(
                root=context.root, staged=staged, camera_id=camera, instance_id=context.config.instance_id,
                node_id=request.peer.node_id, start_utc=declared["start"], end_utc=declared["end"],
                max_window_skew_s=MAX_DURATION_SKEW_S)
            if kind == "clip":
                options.update(kind="clip", clip_id=media_id, producer_id=declared["producer_id"],
                               profile=declared["profile"])
            else:
                options.update(segment_id=media_id, origin="fallback", profile=declared["profile"],
                               expected_init_bytes=declared["init_bytes"])
            sidecar = publish_segment(**options)
        except MediaConflict as exc:
            raise ApiError(409, "media_exists", "a recording with this identifier already exists") from exc
        except media.MediaError as exc:
            raise ApiError(400, "invalid_media", "the media could not be verified and was quarantined") from exc
        context.index.add_sidecar(sidecar)
        body = _receipt_body(kind, sidecar)
        context.state.complete(media_id, body)
    except BaseException as error:
        # Only a receipt that never reached published is dropped; a crash after the sidecar
        # leaves the row for the producer's retry to reconcile.
        if isinstance(error, (ApiError, media.MediaError)) or isinstance(error, OSError):
            context.state.abandon(media_id)
        else:
            context.state.release(media_id)
        raise
    return Response(201, body)


def put_clip(request: Request) -> Response:
    return _ingest(request, "clip")


def put_segment(request: Request) -> Response:
    return _ingest(request, "segment")


def register_ingest_routes(router: Router) -> None:
    router.add("PUT", "/v1/clips/{id}", put_clip, roles=("vision",), max_body=MAX_BODY_BYTES)
    router.add("PUT", "/v1/segments/{id}", put_segment, roles=("vision",), max_body=MAX_BODY_BYTES)
