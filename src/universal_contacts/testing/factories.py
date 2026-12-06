"""Shared domain-object factories for tests.

The canonical home for the nested Tier-1 model builders that every package used to hand-roll
(`make_identifier` / `make_signal` / `_make_event` / `_commitment` / `_make_ps`). Each builder
returns a real canonical Tier-1 model and is fully override-friendly: defaults are PII-clean
placeholders, and every field a test might assert is an explicit keyword override so the factory
never hides the field under test.

Usage:
    from universal_contacts.testing.factories import make_identity_signal, make_event, ALICE
"""

from __future__ import annotations

from datetime import UTC, datetime

from universal_contacts.schemas.evidence import IdentitySignal
from universal_contacts.schemas.identity import (
    IdentifierType,
    IdentityName,
    PersonSummary,
    RawIdentifier,
)
from universal_contacts.schemas.ids import CanonicalID

# ── Shared constants ───────────────────────────────────────────────────────
# A single canonical test timestamp, aligned with the shared `now` fixture, and PII-clean
# sample identities. Re-declaring `NOW`/identity literals per test is exactly the duplication
# this module exists to retire.

FROZEN_NOW = datetime(2026, 5, 11, 9, 0, 0, tzinfo=UTC)
ALICE = "alice@example.com"


# ── Identity builders ──────────────────────────────────────────────────────


def make_identifier(
    value: str = ALICE,
    *,
    identifier_type: IdentifierType = IdentifierType.email,
    source: str = "test",
    observed_at: datetime = FROZEN_NOW,
) -> RawIdentifier:
    """A canonical ``RawIdentifier`` (defaults to an email for Alice)."""
    return RawIdentifier(
        identifier_type=identifier_type,
        value=value,
        source=source,
        observed_at=observed_at,
    )


def make_identity_signal(
    identifiers: list[RawIdentifier] | None = None,
    *,
    is_self: bool = False,
    source: str = "test",
    co_occurrence_context: str = "test signal",
    display_name: IdentityName | None = None,
    observed_at: datetime = FROZEN_NOW,
) -> IdentitySignal:
    """A canonical ``IdentitySignal`` over ``identifiers`` (defaults to a single Alice email)."""
    return IdentitySignal(
        identifiers=identifiers if identifiers is not None else [make_identifier()],
        is_self=is_self,
        co_occurrence_context=co_occurrence_context,
        display_name=display_name,
        source=source,
        observed_at=observed_at,
    )


def make_person_summary(
    *,
    canonical_id: CanonicalID | None = None,
    preferred_name: str = "Alice",
    email: str = ALICE,
    identifiers: list[RawIdentifier] | None = None,
    observed_at: datetime = FROZEN_NOW,
) -> PersonSummary:
    """A canonical ``PersonSummary`` (defaults to Alice with a single email identifier)."""
    return PersonSummary(
        canonical_id=canonical_id if canonical_id is not None else CanonicalID.new(),
        preferred_name=preferred_name,
        identifiers=identifiers
        if identifiers is not None
        else [make_identifier(email, source="test", observed_at=observed_at)],
    )
