"""Time helpers. All timestamps in NetSight are timezone-aware UTC."""

from __future__ import annotations

from datetime import UTC, datetime


def utcnow() -> datetime:
    """Current time as an aware UTC datetime."""
    return datetime.now(tz=UTC)


def to_utc(value: datetime) -> datetime:
    """Convert an aware datetime to UTC; reject naive datetimes."""
    if value.tzinfo is None or value.tzinfo.utcoffset(value) is None:
        msg = "naive datetime is not allowed; use timezone-aware values"
        raise ValueError(msg)
    return value.astimezone(UTC)


def from_epoch(seconds: float) -> datetime:
    """Aware UTC datetime from Unix epoch seconds."""
    return datetime.fromtimestamp(seconds, tz=UTC)
