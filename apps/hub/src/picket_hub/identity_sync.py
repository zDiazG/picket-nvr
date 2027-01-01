"""Periodic, signed Hub account snapshots for storage-node emergency sign-in."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import os
import stat
import time
from pathlib import Path

LOG = logging.getLogger(__name__)
SYNC_SECONDS = 300
VALIDITY_SECONDS = 24 * 60 * 60
KEY_NAME = "hub-identity-hmac"


def _key() -> bytes:
    directory = os.environ.get("CREDENTIALS_DIRECTORY")
    if not directory:
        raise OSError("systemd service credentials are not configured")
    path = Path(directory) / KEY_NAME
    info = path.lstat()
    # systemd gives a credential to a non-root service as mode 0440 with an ACL for that user, so the
    # group may read it. Other users must not.
    if not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) & 0o007:
        raise OSError("identity signing credential is readable by other users")
    value = path.read_bytes().rstrip(b"\n")
    if len(value) < 32 or len(value) > 128:
        raise OSError("identity signing credential has an invalid length")
    return value


def configured() -> bool:
    """Check startup credentials once. systemd credentials require a restart to change."""
    try:
        _key()
        return True
    except OSError:
        return False


def _generation(hub) -> int:
    with hub.db.connect() as db:
        row = db.execute("SELECT value FROM settings WHERE key='emergency_identity_generation'").fetchone()
        stored = int(row["value"]) if row else 0
        value = max(time.time_ns(), stored + 1)
        db.execute("INSERT INTO settings(key,value) VALUES ('emergency_identity_generation',?) "
                   "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (str(value),))
    return value


def build_snapshot(hub, key: bytes, now: int | None = None) -> dict:
    now = int(time.time()) if now is None else now
    snapshot = {
        "schema": 1,
        "generation": _generation(hub),
        "issued_at": now,
        "expires_at": now + VALIDITY_SECONDS,
        "accounts": hub.accounts.emergency_identity_records({camera.id for camera in hub.cameras()}),
    }
    canonical = json.dumps(snapshot, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    snapshot["signature"] = hmac.new(key, canonical, hashlib.sha256).hexdigest()
    return snapshot


async def run(hub) -> None:
    while True:
        try:
            await hub.storage.write_json("PUT", "/v1/emergency-identities", build_snapshot(hub, _key()), ok=(200,))
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # an unavailable node must not interrupt Hub service
            LOG.warning("emergency identity snapshot sync failed: %s", type(exc).__name__)
        await asyncio.sleep(SYNC_SECONDS)
