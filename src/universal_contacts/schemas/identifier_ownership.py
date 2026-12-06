"""Time-sliced identifier ownership — ONE vocabulary home (time-sliced-identifier-ownership).

An identifier's mapping to a canonical person carries a half-open validity interval
``[valid_from, valid_until)``: closed on the left, open on the right, an absent right bound
meaning "still held". Half-open intervals cannot produce the boundary-instant ambiguity of
closed-closed ones — the transfer instant belongs to exactly one holder, the successor.

Interval arithmetic lives here and only here (RZI-014): the people store's non-overlap
triggers, the as-of lookup predicate, and every test compute overlap/containment through
these definitions, so the schema constraint and the resolver can never drift apart.

Bounds are ISO-8601 UTC strings (``+00:00``), which order lexicographically — the same
convention every timestamp column in the repo already uses.
"""

from __future__ import annotations

from datetime import UTC, datetime

from pydantic import BaseModel, ConfigDict, Field, model_validator

#: The left bound meaning "held since before anything we know" — what an unqualified mapping
#: always meant. Every pre-interval row migrates to this bound so no attribution changes.
OWNERSHIP_EPOCH = "0001-01-01T00:00:00+00:00"


def iso_instant(value: datetime) -> str:
    """The one spelling of an interval bound: ISO-8601, UTC, ``+00:00`` offset."""
    return value.astimezone(UTC).isoformat()


class OwnershipInterval(BaseModel):
    """One holder's validity interval for one identifier value: ``[valid_from, valid_until)``."""

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    canonical_id: str = Field(description="The holder over this interval.")
    valid_from: str = Field(description="Inclusive ISO-UTC left bound (OWNERSHIP_EPOCH = ever).")
    valid_until: str | None = Field(
        default=None, description="Exclusive ISO-UTC right bound; None = still held."
    )

    @model_validator(mode="after")
    def _bounds_ordered(self) -> OwnershipInterval:
        if self.valid_until is not None and self.valid_until <= self.valid_from:
            from universal_contacts.schemas.errors import ResolutionError

            raise ResolutionError(
                "An ownership interval must be non-empty: valid_until must exceed valid_from.",
                details={
                    "step": "ownership_interval",
                    "valid_from": self.valid_from,
                    "valid_until": self.valid_until,
                    "user_action": "Record the boundary with an end after its start.",
                },
            )
        return self

    def contains(self, instant: str) -> bool:
        """Half-open containment: ``valid_from <= instant < valid_until`` (open end = ∞)."""
        if instant < self.valid_from:
            return False
        return self.valid_until is None or instant < self.valid_until

    def overlaps(self, other: OwnershipInterval) -> bool:
        return intervals_overlap(
            self.valid_from, self.valid_until, other.valid_from, other.valid_until
        )


def intervals_overlap(a_from: str, a_until: str | None, b_from: str, b_until: str | None) -> bool:
    """Do two half-open intervals share any instant? (The succession-vs-dispute boundary.)

    ``[a, b)`` and ``[b, c)`` do NOT overlap — a clean handover at one instant is a
    succession; any shared instant is a concurrent claim (the quarantine case).
    """
    return (a_until is None or b_from < a_until) and (b_until is None or a_from < b_until)


__all__ = [
    "OWNERSHIP_EPOCH",
    "OwnershipInterval",
    "intervals_overlap",
    "iso_instant",
]
