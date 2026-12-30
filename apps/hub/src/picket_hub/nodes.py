"""The node registry, the health poller and the routes that report on nodes (contract 0.6.0).

The hub knows one storage node, the one in its configuration. Its row in `nodes` keeps the last
answer of `GET /v1/health`, so after a restart or an outage the hub still shows what it last saw,
marked stale, and never a number as if it were current.

A poll that fails does not erase the snapshot. Three failed polls in a row make the node
`unreachable`. A node that answers with a certificate the hub does not accept, or one that
names another node, is `refused`. A node that answers with `ready: false` is `not_ready`.
"""

import asyncio
import contextlib
import json
import logging
import re
import time
from datetime import datetime, timezone
from typing import Annotated

from fastapi import APIRouter, Depends
from starlette.concurrency import run_in_threadpool

from .auth import Session, utc
from .config import Config
from .db import Database
from .storage_client import StorageClient, StorageRefused, StorageStatus, StorageUnavailable

log = logging.getLogger("picket_hub")

STALE_SECONDS = 60          # a snapshot older than this is stale (contract: one minute)
MISSED_POLLS_UNREACHABLE = 3
NIL_UUID = "00000000-0000-0000-0000-000000000000"
NIL_FINGERPRINT = "0" * 64

_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")
_TIME = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,6})?Z$")


def _count(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def clean_storage_health(data: object) -> dict | None:
    """The fields of the contract's StorageHealth, or None when the answer does not have its shape.

    The node is trusted over mutual TLS, but its answer still goes to a browser, so only known
    fields with the right types pass.
    """
    if not isinstance(data, dict) or data.get("role") != "storage":
        return None
    instance, version, ready = data.get("instance_id"), data.get("version"), data.get("ready")
    reserve, alerts, recorders = data.get("reserve"), data.get("open_alerts"), data.get("recorders")
    if not (isinstance(instance, str) and _UUID.match(instance) and isinstance(version, str) and len(version) <= 40
            and isinstance(ready, bool) and isinstance(reserve, dict) and _count(reserve.get("free_bytes"))
            and _count(reserve.get("reserve_bytes")) and _count(alerts) and isinstance(recorders, list)):
        return None
    cleaned = []
    for item in recorders:
        if not (isinstance(item, dict) and isinstance(item.get("camera_id"), str) and _ID.match(item["camera_id"])
                and item.get("state") in ("recording", "stopped", "unreachable")):
            return None
        last = item.get("last_segment_utc")
        if last is not None and not (isinstance(last, str) and _TIME.match(last)):
            return None
        cleaned.append({"camera_id": item["camera_id"], "state": item["state"], "last_segment_utc": last})
    return {"role": "storage", "instance_id": instance, "version": version, "ready": ready, "recorders": cleaned,
            "reserve": {"free_bytes": reserve["free_bytes"], "reserve_bytes": reserve["reserve_bytes"]},
            "open_alerts": alerts}


def clean_vision_health(data: object) -> dict | None:
    """Keep the public Vision health fields and reject malformed camera conditions."""
    if not isinstance(data, dict) or data.get("role") != "vision":
        return None
    instance, version, ready = data.get("instance_id"), data.get("version"), data.get("ready")
    cameras, spool, alerts = data.get("cameras"), data.get("spool"), data.get("open_alerts")
    if not (isinstance(instance, str) and _UUID.match(instance) and isinstance(version, str) and len(version) <= 40
            and isinstance(ready, bool) and isinstance(cameras, list) and isinstance(spool, dict)
            and _count(spool.get("used_bytes")) and _count(spool.get("max_bytes")) and spool["max_bytes"] > 0
            and isinstance(spool.get("storage_reachable"), bool) and isinstance(spool.get("fallback_active"), bool)
            and _count(alerts)):
        return None
    cleaned = []
    for item in cameras:
        if not (isinstance(item, dict) and isinstance(item.get("camera_id"), str) and _ID.match(item["camera_id"])
                and item.get("capture") in ("capturing", "stalled", "unreachable", "stopped")
                and item.get("recording") in ("recording", "caching", "spooling", "stopped")
                and item.get("detection") in ("running", "off", "unavailable", "degraded")):
            return None
        last = item.get("last_frame_utc")
        if last is not None and not (isinstance(last, str) and _TIME.match(last)):
            return None
        result = {"camera_id": item["camera_id"], "capture": item["capture"], "recording": item["recording"],
                  "detection": item["detection"], "last_frame_utc": last}
        fallback = item.get("fallback")
        if fallback is not None:
            if not (isinstance(fallback, dict) and isinstance(fallback.get("enabled"), bool)
                    and fallback.get("sessions") in (0, 1) and not isinstance(fallback.get("sessions"), bool)
                    and fallback.get("state") in ("disabled", "waiting", "recording", "draining", "refused")):
                return None
            result["fallback"] = {"enabled": fallback["enabled"], "sessions": fallback["sessions"],
                                  "state": fallback["state"]}
            profile = fallback.get("profile")
            if profile is not None:
                if profile not in ("main", "sub"):
                    return None
                result["fallback"]["profile"] = profile
            audio_state = fallback.get("audio_state")
            if audio_state is not None:
                if audio_state not in ("waiting", "with_audio", "video_only", "retrying"):
                    return None
                result["fallback"]["audio_state"] = audio_state
            retry = fallback.get("retry_after_seconds")
            if retry is not None:
                if not _count(retry):
                    return None
                result["fallback"]["retry_after_seconds"] = retry
        cleaned.append(result)
    clean_spool = {key: spool[key] for key in ("used_bytes", "max_bytes", "storage_reachable", "fallback_active")}
    if spool.get("oldest_utc") is not None:
        if not isinstance(spool["oldest_utc"], str) or not _TIME.match(spool["oldest_utc"]):
            return None
        clean_spool["oldest_utc"] = spool["oldest_utc"]
    return {"role": "vision", "instance_id": instance, "version": version, "ready": ready, "cameras": cleaned,
            "spool": clean_spool, "open_alerts": alerts}


def camera_state(recorder: dict | None, *, reachable: bool, as_of: str | None, stale: bool,
                 offline_since: str | None = None) -> dict:
    """The contract's CameraState from the recorder entry of a storage snapshot."""
    rec = recorder["state"] if recorder else None
    return {"capture": {"recording": "capturing", "unreachable": "unreachable", "stopped": "stopped"}.get(rec, "unknown"),
            "recording": {"recording": "recording", "unreachable": "stopped", "stopped": "stopped"}.get(rec, "unknown"),
            "detection": "unknown", "node_reachable": reachable,
            "offline_since_utc": offline_since, "last_segment_utc": recorder.get("last_segment_utc") if recorder else None,
            "as_of_utc": as_of, "stale": stale}


def _seconds(text: str) -> float:
    return datetime.strptime(text.split(".")[0].rstrip("Z"), "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc).timestamp()


class NodeMonitor:
    """Polls the configured storage node and keeps its last known state in SQLite."""

    def __init__(self, db: Database, config: Config, client: StorageClient, vision_client=None, now=time.time) -> None:
        self.db, self.config, self.client, self.now = db, config, client, now
        self.clients = {config.storage.node_id: (client, "storage")}
        if config.vision is not None and vision_client is not None:
            self.clients[config.vision.node_id] = (vision_client, "vision")
        self.node_id = config.storage.node_id
        self._lock = asyncio.Lock()
        self._attempted = False
        self._task: asyncio.Task | None = None
        with self.db.connect() as conn:
            conn.execute("INSERT OR IGNORE INTO nodes(node_id, role, endpoint, state, enrolled_utc) "
                         "VALUES (?, 'storage', ?, 'unreachable', ?)",
                         (self.node_id, config.storage.base_url, utc(self.now())))
            conn.execute("UPDATE nodes SET endpoint=? WHERE node_id=?", (config.storage.base_url, self.node_id))
            if config.vision is not None and vision_client is not None:
                conn.execute("INSERT OR IGNORE INTO nodes(node_id, role, endpoint, state, enrolled_utc) "
                             "VALUES (?, 'vision', ?, 'unreachable', ?)",
                             (config.vision.node_id, config.vision.base_url, utc(self.now())))
                conn.execute("UPDATE nodes SET endpoint=? WHERE node_id=?",
                             (config.vision.base_url, config.vision.node_id))

    # -- polling -----------------------------------------------------------------------------
    def start(self) -> None:
        self._task = asyncio.create_task(self._run(), name="node-monitor")

    async def close(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task

    async def _run(self) -> None:
        while True:
            try:
                await self.poll()
            except Exception:   # a poll must never end the loop
                log.exception("node poll failed")
            await asyncio.sleep(self.config.nodes.poll_seconds)

    async def ensure(self) -> None:
        """Poll once if no poll has finished yet, so the first answer after start is not blank."""
        if not self._attempted:
            await self.poll()

    async def poll(self) -> None:
        async with self._lock:
            await asyncio.gather(*(self._poll_one(node_id, client, role)
                                   for node_id, (client, role) in self.clients.items()))
            self._attempted = True

    async def _poll_one(self, node_id: str, client: StorageClient, role: str) -> None:
        try:
            data, fingerprint = await client.health_with_fingerprint()
            snapshot = clean_storage_health(data) if role == "storage" else clean_vision_health(data)
            if snapshot is None:
                raise StorageUnavailable(f"the {role} node sent an answer without the health shape")
        except StorageRefused as exc:
            log.warning("%s node %s refused: %s", role, node_id, exc)
            await run_in_threadpool(self._miss, "refused", node_id)
        except (StorageUnavailable, StorageStatus) as exc:
            log.info("%s node %s did not answer: %s", role, node_id, exc)
            await run_in_threadpool(self._miss, None, node_id)
        else:
            await run_in_threadpool(self._hit, snapshot, fingerprint, node_id)

    def _hit(self, snapshot: dict, fingerprint: str | None, node_id: str | None = None) -> None:
        node_id = node_id or self.node_id
        stamp = utc(self.now())
        with self.db.connect() as conn:
            conn.execute("UPDATE nodes SET state=?, missed_polls=0, last_contact_utc=?, observed_utc=?, snapshot=?, "
                         "instance_id=?, version=?, fingerprint=COALESCE(?, fingerprint) WHERE node_id=?",
                         ("reachable" if snapshot["ready"] else "not_ready", stamp, stamp,
                          json.dumps(snapshot, separators=(",", ":")), snapshot["instance_id"], snapshot["version"],
                          fingerprint, node_id))

    def _miss(self, forced: str | None, node_id: str | None = None) -> None:
        node_id = node_id or self.node_id
        with self.db.connect() as conn:
            row = conn.execute("SELECT state, missed_polls FROM nodes WHERE node_id=?", (node_id,)).fetchone()
            missed = row["missed_polls"] + 1
            if forced:
                state = forced
            elif missed >= MISSED_POLLS_UNREACHABLE or row["state"] not in ("reachable", "not_ready"):
                state = "unreachable"
            else:
                state = row["state"]
            conn.execute("UPDATE nodes SET state=?, missed_polls=? WHERE node_id=?", (state, missed, node_id))

    # -- reads -------------------------------------------------------------------------------
    def row(self, node_id: str | None = None) -> dict:
        with self.db.connect() as conn:
            row = conn.execute("SELECT * FROM nodes WHERE node_id=?", (node_id or self.node_id,)).fetchone()
        return dict(row)

    def is_stale(self, row: dict) -> bool:
        return row["observed_utc"] is None or self.now() - _seconds(row["observed_utc"]) > STALE_SECONDS

    @staticmethod
    def snapshot_of(row: dict) -> dict | None:
        return json.loads(row["snapshot"]) if row["snapshot"] else None

    def node_body(self, row: dict) -> dict:
        return {"node_id": row["node_id"], "role": row["role"], "instance_id": row["instance_id"] or NIL_UUID,
                "endpoint": row["endpoint"], "certificate_fingerprint": row["fingerprint"] or NIL_FINGERPRINT,
                "enabled": True, "state": row["state"], "version": row["version"],
                "last_contact_utc": row["last_contact_utc"], "missed_polls": row["missed_polls"],
                "enrolled_utc": row["enrolled_utc"]}

    def health_body(self, row: dict) -> dict:
        return {"node_id": row["node_id"], "role": row["role"], "observed_utc": row["observed_utc"],
                "stale": self.is_stale(row), "snapshot": self.snapshot_of(row)}

    def camera_states(self, row: dict, camera_ids: list[str]) -> dict[str, dict]:
        """CameraState per camera from the snapshot, old data marked stale and the node not reachable."""
        snapshot, stale = self.snapshot_of(row), self.is_stale(row)
        reachable = row["state"] in ("reachable", "not_ready") and not stale
        recorders = {r["camera_id"]: r for r in (snapshot or {}).get("recorders", [])}
        return {cid: camera_state(recorders.get(cid), reachable=reachable, as_of=row["observed_utc"], stale=stale,
                                  offline_since=None if reachable else row["last_contact_utc"])
                for cid in camera_ids}

    def overview(self, row: dict, cameras: list[tuple[str, str]], include_nodes: bool) -> dict:
        states = self.camera_states(row, [cid for cid, _ in cameras])
        nodes = []
        if include_nodes:
            with self.db.connect() as conn:
                rows = conn.execute("SELECT * FROM nodes WHERE node_id IN ({}) ORDER BY role, node_id".format(
                    ",".join("?" for _ in self.clients)), tuple(self.clients)).fetchall()
            for node in rows:
                item = dict(node)
                item_snapshot = self.snapshot_of(item)
                nodes.append({"node_id": item["node_id"], "role": item["role"], "state": item["state"],
                              "last_contact_utc": item["last_contact_utc"], "stale": self.is_stale(item),
                              "open_alerts": item_snapshot["open_alerts"] if item_snapshot else 0,
                              "reserve": item_snapshot.get("reserve") if item_snapshot else None})
        return {"generated_utc": utc(self.now()), "nodes": nodes,
                "cameras": [{"camera_id": cid, "name": name, "state": states[cid]} for cid, name in cameras]}


def node_routes(api: APIRouter, *, hub_ref, ApiError, SessionDep) -> None:
    def require_admin(session: SessionDep) -> Session:
        if not session.user.is_admin:
            raise ApiError(403, "forbidden", "this needs the admin role")
        return session

    Admin = Annotated[Session, Depends(require_admin)]

    async def current(node_id: str | None = None) -> tuple[NodeMonitor, dict]:
        monitor = hub_ref().nodes
        if node_id is not None and node_id not in monitor.clients:
            raise ApiError(404, "not_found", "no such node")
        await monitor.ensure()
        return monitor, await run_in_threadpool(monitor.row, node_id)

    @api.get("/nodes")
    async def list_nodes(_admin: Admin):
        monitor, row = await current()
        with monitor.db.connect() as conn:
            rows = [dict(row) for row in conn.execute(
                "SELECT * FROM nodes WHERE node_id IN ({}) ORDER BY role, node_id".format(
                    ",".join("?" for _ in monitor.clients)), tuple(monitor.clients)).fetchall()]
        return {"nodes": [monitor.node_body(item) for item in rows]}

    @api.get("/nodes/{node_id}")
    async def get_node(node_id: str, _admin: Admin):
        monitor, row = await current(node_id)
        return monitor.node_body(row)

    @api.get("/nodes/{node_id}/health")
    async def get_node_health(node_id: str, _admin: Admin):
        monitor, row = await current(node_id)
        return monitor.health_body(row)

    @api.get("/health/overview")
    async def health_overview(admin: Admin):
        hub = hub_ref()
        monitor, row = await current()
        cameras = [(c.id, c.name) for c in hub.config.cameras]
        return monitor.overview(row, cameras, include_nodes=admin.user.is_admin)
