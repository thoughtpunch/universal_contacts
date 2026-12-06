"""Canonical timestamp formatting for the schema-vocabulary contract.

Every contract-owned timestamp column is stored as UTC ISO-8601 text with an explicit
offset and fixed microsecond precision. Fixed-width, offset-normalized strings make
``ORDER BY``, ``<``/``>``, and cross-DB equality joins work as plain string operations.

A timezone-naive datetime is rejected (never silently interpreted as local time).
"""

from __future__ import annotations

from datetime import UTC, datetime

from universal_contacts.schemas.errors import TimestampError

__all__ = ["iso_utc"]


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
