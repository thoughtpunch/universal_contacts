"""Canonical timestamp formatting for the schema-vocabulary contract.

Every contract-owned timestamp column is stored as UTC ISO-8601 text with an explicit
offset and fixed microsecond precision. Fixed-width, offset-normalized strings make
``ORDER BY``, ``<``/``>``, and cross-DB equality joins work as plain string operations.

A timezone-naive datetime is rejected (never silently interpreted as local time).
"""

from __future__ import annotations

from datetime import UTC, datetime

from universal_contacts.schemas.errors import TimestampError

APPLE_REFERENCE_EPOCH_UNIX = 978_307_200

__all__ = [
    "APPLE_REFERENCE_EPOCH_UNIX",
    "apple_ns_to_utc",
    "apple_seconds_to_utc",
    "iso_utc",
    "utc_to_apple_seconds",
]


def iso_utc(dt: datetime) -> str:
    """Return ``dt`` as canonical UTC ISO-8601 text with fixed microsecond precision."""
    if dt.tzinfo is None or dt.tzinfo.utcoffset(dt) is None:
        raise TimestampError(
            "Refusing to format a timezone-naive datetime as a canonical schema timestamp",
            details={
                "step": "timestamps.iso_utc",
                "user_action": "Pass a timezone-aware datetime; never a naive one.",
            },
        )
    return dt.astimezone(UTC).isoformat(timespec="microseconds")


def apple_seconds_to_utc(seconds: float) -> datetime:
    """Convert Apple Core-Data seconds since 2001-01-01T00:00:00Z to UTC."""
    return datetime.fromtimestamp(float(seconds) + APPLE_REFERENCE_EPOCH_UNIX, tz=UTC)


def apple_ns_to_utc(nanos: int) -> datetime:
    """Convert Apple nanoseconds since 2001-01-01T00:00:00Z to UTC."""
    return apple_seconds_to_utc(int(nanos) / 1_000_000_000)


def utc_to_apple_seconds(dt: datetime) -> float:
    """Convert an aware datetime to Apple Core-Data seconds since 2001-01-01 UTC."""
    if dt.tzinfo is None:
        raise TimestampError(
            "Refusing to convert a timezone-naive datetime to an Apple Core-Data timestamp",
            details={
                "step": "utc_to_apple_seconds",
                "user_action": "Pass a timezone-aware datetime; never a naive one.",
                "fix_commands": [],
            },
        )
    return dt.astimezone(UTC).timestamp() - APPLE_REFERENCE_EPOCH_UNIX
