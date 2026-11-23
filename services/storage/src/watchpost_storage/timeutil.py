"""Timestamps in sidecars and the index: parsing and formatting in one place."""

from __future__ import annotations

from datetime import datetime, timezone


def parse_utc(text: str) -> datetime:
    """Parse an ISO 8601 timestamp with a zone ('Z' or an offset) into an aware UTC datetime.

    A stamp without a zone is refused: the media root never stores local time."""
    value = datetime.fromisoformat(text.replace("Z", "+00:00"))
    if value.tzinfo is None:
        raise ValueError(f"timestamp has no zone: {text!r}")
    return value.astimezone(timezone.utc)


def format_utc(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.") + f"{moment.microsecond // 1000:03d}Z"
