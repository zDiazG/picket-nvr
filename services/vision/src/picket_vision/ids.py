"""Identifiers for media and cameras. Segment and clip IDs are UUIDv7: a 48-bit
millisecond clock followed by random bits, so a directory listing is already in time order."""

from __future__ import annotations

import os
import re
import time
import uuid

_CAMERA_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")
_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


def uuid7(now_ms: int | None = None) -> str:
    """A UUIDv7 string. Works on every supported Python, not only 3.14."""
    millis = int(time.time() * 1000) if now_ms is None else now_ms
    rand = int.from_bytes(os.urandom(10), "big")
    value = (millis & ((1 << 48) - 1)) << 80
    value |= 0x7 << 76                      # version 7
    value |= (rand >> 62 & 0xFFF) << 64     # rand_a
    value |= 0b10 << 62                     # RFC 4122 variant
    value |= rand & ((1 << 62) - 1)         # rand_b
    return str(uuid.UUID(int=value))


def valid_camera_id(value: str) -> bool:
    """Camera IDs cannot contain a path separator; they become directory names."""
    return isinstance(value, str) and bool(_CAMERA_ID.match(value))


def valid_uuid(value: str) -> bool:
    return isinstance(value, str) and bool(_UUID.match(value))
