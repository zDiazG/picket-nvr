"""The revocation list of a trust store: certificate serials the CA has withdrawn.

``pki revoke`` writes ``revoked.json`` and ``pki install`` places it beside the CA
certificate, so the list for ``listen.client_ca`` is ``<directory of client_ca>/revoked.json``.
The file is ``{"schema": 1, "revoked": [{"serial": <int>, ...}, ...]}``.

The list is read again whenever its modification time, size or inode changes, so a new list
takes effect on the next handshake or request without a restart. No file means nothing is revoked. A
file that exists but cannot be read or parsed refuses every peer of that trust store until it
is fixed: an unreadable list must not quietly accept a key the operator meant to revoke.
"""

from __future__ import annotations

import json
import logging
import os
import threading
from pathlib import Path

LOG = logging.getLogger("picket_storage.revocation")

FILE_NAME = "revoked.json"
SCHEMA = 1


class RevocationList:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()
        self._stamp: tuple[int, int, int] | None = None
        self._serials: frozenset[int] = frozenset()
        self._error: str | None = None

    @classmethod
    def beside(cls, ca_certificate: Path) -> "RevocationList":
        return cls(ca_certificate.parent / FILE_NAME)

    def refusal(self, certificate: dict | None) -> str | None:
        """Why a verified peer certificate must be refused, or None when it may pass.

        ``certificate`` is what ``getpeercert()`` returns; None (no client certificate) passes."""
        if not certificate:
            return None
        with self._lock:
            self._refresh()
            if self._error is not None:
                return f"the revocation list cannot be used ({self._error})"
            serials = self._serials
        try:
            serial = int(certificate["serialNumber"], 16)
        except (KeyError, TypeError, ValueError):
            return "the certificate has no readable serial number"
        if serial in serials:
            return f"certificate serial {serial} is revoked"
        return None

    def _refresh(self) -> None:
        try:
            info = os.stat(self.path)
        except FileNotFoundError:
            if self._stamp is not None or self._error is not None:
                LOG.warning("revocation list %s removed; no certificate is revoked", self.path)
            self._stamp, self._serials, self._error = None, frozenset(), None
            return
        except OSError as exc:
            self._fail(None, f"stat failed: {exc.strerror or type(exc).__name__}")
            return
        stamp = (info.st_mtime_ns, info.st_size, info.st_ino)
        if stamp == self._stamp:
            return
        try:
            serials = parse(self.path.read_bytes())
        except OSError as exc:
            self._fail(stamp, f"read failed: {exc.strerror or type(exc).__name__}")
            return
        except ValueError as exc:
            self._fail(stamp, str(exc))
            return
        self._stamp, self._serials, self._error = stamp, serials, None
        LOG.info("revocation list %s loaded: %d serial(s)", self.path, len(serials))

    def _fail(self, stamp: tuple[int, int, int] | None, reason: str) -> None:
        if self._error != reason or self._stamp != stamp:
            LOG.error("revocation list %s refused, every peer is refused until it is fixed: %s", self.path, reason)
        self._stamp, self._serials, self._error = stamp, frozenset(), reason


def parse(raw: bytes) -> frozenset[int]:
    """The revoked serials in a ``revoked.json`` body. Raises ValueError on any malformed part."""
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise ValueError("not valid JSON") from None
    if not isinstance(data, dict) or not isinstance(data.get("revoked"), list):
        raise ValueError("no revoked list")
    if data.get("schema", SCHEMA) != SCHEMA:
        raise ValueError(f"unknown schema {data.get('schema')!r}")
    serials = set()
    for entry in data["revoked"]:
        serial = entry.get("serial") if isinstance(entry, dict) else None
        if not isinstance(serial, int) or isinstance(serial, bool) or serial < 0:
            raise ValueError("an entry has no valid serial")
        serials.add(serial)
    return frozenset(serials)
