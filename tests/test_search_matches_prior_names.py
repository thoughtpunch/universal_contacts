"""``PeopleEngine.search`` finds a person by a PRIOR/observed name, not just the current one.

Regression for the defect the UI-003 behavioral scenario caught ("Alex searches using any of
those values … the same result is returned"): a corrected or superseded name is stored as an
observed ``name_variants`` row and is rendered on the person's own profile, but neither search
path looked there — the FTS index covers ``preferred_name`` + identifier values, and the LIKE
fallback joins ``identifiers`` only. Searching the name Alex last knew someone by returned
nothing while that exact string sat on their profile (a stranded signal, RZI-034).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from universal_contacts import storage
from universal_contacts.engine import PeopleEngine
from universal_contacts.schemas.identity import IdentifierType, IdentityName
from universal_contacts.testing.factories import make_identifier, make_identity_signal

pytestmark = pytest.mark.unit

NOW = datetime(2026, 8, 26, 12, 0, 0, tzinfo=UTC)

# Deliberately name-free: an address that echoes either name would let the FTS index match the
# "prior name" through ``identifier_values`` and hide the defect this test exists to pin.
WORK = "contact-7@example.com"
OLD_NAME = "Sally Ann Prentice"
NEW_NAME = "Sally Ridgeway"


def _engine() -> PeopleEngine:
    engine = PeopleEngine(db_path=":memory:", now=NOW)
    engine.initialize()
    return engine


def _assert_named(engine: PeopleEngine, name: str, *, nth: int = 0) -> str:
    """One provider observation of ``name`` on ``WORK`` (distinct instants = distinct sightings)."""
    seen = NOW + timedelta(hours=nth)
    signal = make_identity_signal(
        [
            make_identifier(
                WORK,
                identifier_type=IdentifierType.email,
                source="apple_calendar",
                observed_at=seen,
            )
        ],
        source="apple_calendar",
        co_occurrence_context=f"search fixture {nth}",
        display_name=IdentityName(value=name, source="apple_calendar", confidence=0.9),
        observed_at=seen,
    )
    [canonical] = engine.assert_identities([signal])
    return str(canonical.value)


def _observe_new_name(engine: PeopleEngine) -> None:
    for nth in range(1, 4):
        _assert_named(engine, NEW_NAME, nth=nth)


@pytest.mark.unit
def test_search_finds_person_by_a_superseded_observed_name() -> None:
    engine = _engine()
    canonical = _assert_named(engine, OLD_NAME)
    # The later, better-corroborated name wins the profile (deterministic accretion: three
    # corroborating observations beat one); the earlier one is retained as an observed variant —
    # exactly what the People profile renders under its name-variants list.
    _observe_new_name(engine)

    conn = engine._conn_or_raise()
    person = storage.get_person(conn, canonical)
    assert person is not None and person["preferred_name"] == NEW_NAME, person
    variants = {row["variant"] for row in storage.get_name_variants(conn, canonical)}
    assert OLD_NAME in variants, variants

    assert [str(s.canonical_id.value) for s in engine.search(NEW_NAME)] == [canonical]
    assert [str(s.canonical_id.value) for s in engine.search(WORK)] == [canonical]
    # The claim under test: the OLD name resolves to the SAME person, not to nothing.
    assert [str(s.canonical_id.value) for s in engine.search(OLD_NAME)] == [canonical]
    assert [str(s.canonical_id.value) for s in engine.search("Prentice")] == [canonical]


@pytest.mark.unit
def test_variant_search_never_duplicates_or_reorders_primary_matches() -> None:
    engine = _engine()
    canonical = _assert_named(engine, OLD_NAME)
    _observe_new_name(engine)

    # A person matched BOTH by preferred_name and by a variant appears exactly once.
    hits = engine.search("Sally")
    assert [str(s.canonical_id.value) for s in hits] == [canonical]

    # The limit is respected even when variants would extend the tail.
    assert engine.search("Sally", limit=1) == hits[:1]


@pytest.mark.unit
def test_forgotten_person_stays_suppressed_when_matched_only_by_a_variant() -> None:
    """RZI-022: the forget choke-point still wins over the new variant match path."""
    engine = _engine()
    canonical = _assert_named(engine, OLD_NAME)
    _observe_new_name(engine)
    conn = engine._conn_or_raise()
    storage.set_person_forgotten(
        conn,
        canonical,
        forgotten_at=NOW.isoformat(),
        reason="behavioral regression",
        scope="all",
        now=NOW.isoformat(),
    )
    conn.commit()

    assert engine.search(OLD_NAME) == []
    assert engine.search(NEW_NAME) == []
