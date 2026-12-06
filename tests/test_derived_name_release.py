"""A DERIVED placeholder name yields to the first real source-supplied name (RZI-018 spirit).

Regression for behavioral GOLD-021 ("existing relationship history gains the supported names"):
a calendar-first person carries no display name on the invite, so the opaque-release path
promotes the label the product INFERRED from the address ("Sally" from ``sally@…``, source
``email_local_part``). That derived label then sat behind the ``count >= 3`` accretion gate, so
a later verified Contacts card ("Sally Jones") could NEVER upgrade it — the product's own guess
outranked the owner's curated source. The accretion gate is for weak REPEATED signals; a curated
source replaces a derived-only name on first sight.
"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from pathlib import Path

import pytest

from universal_contacts.engine import PeopleEngine
from universal_contacts.schemas.evidence import IdentitySignal
from universal_contacts.schemas.identity import (
    IdentifierType,
    IdentityName,
    IdentityNameKind,
    RawIdentifier,
)

NOW = datetime(2026, 8, 26, 16, 0, tzinfo=UTC)
SALLY = "sally@studio.example"


def _signal(
    name: str | None,
    source: str,
    kind: IdentityNameKind = IdentityNameKind.display_name,
) -> IdentitySignal:
    return IdentitySignal(
        identifiers=[
            RawIdentifier(
                identifier_type=IdentifierType.calendar_email,
                value=SALLY,
                source=source,
                observed_at=NOW,
            )
        ],
        display_name=(
            IdentityName(value=name, source=source, confidence=0.9, kind=kind)
            if name is not None
            else None
        ),
        co_occurrence_context="behavioral regression",
        source=source,
        observed_at=NOW,
    )


def _preferred_name(db: Path, canonical: str) -> str:
    with sqlite3.connect(str(db)) as conn:
        row = conn.execute(
            "SELECT preferred_name FROM persons WHERE id = ?", (canonical,)
        ).fetchone()
    return str(row[0])


def _variant_sources(db: Path, canonical: str) -> dict[str, str]:
    with sqlite3.connect(str(db)) as conn:
        return {
            str(r[0]): str(r[1])
            for r in conn.execute(
                "SELECT variant, source FROM name_variants WHERE canonical_id = ?", (canonical,)
            ).fetchall()
        }


def _engine(tmp_path: Path) -> tuple[PeopleEngine, Path]:
    db = tmp_path / "people.db"
    engine = PeopleEngine(db_path=str(db), now=NOW)
    engine.initialize()
    return engine, db


@pytest.mark.unit
def test_contacts_name_replaces_a_derived_local_part_name(tmp_path: Path) -> None:
    engine, db = _engine(tmp_path)
    # The calendar-first person: the only name evidence is the derived local part.
    [canonical] = engine.assert_identities([_signal("Sally", "email_local_part")])
    assert _preferred_name(db, str(canonical)) == "Sally"

    # The Contacts card arrives ONCE — and wins.
    [again] = engine.assert_identities([_signal("Sally Jones", "apple_contacts")])

    assert str(again) == str(canonical)
    assert _preferred_name(db, str(canonical)) == "Sally Jones"
    assert _variant_sources(db, str(canonical)) == {
        "Sally": "email_local_part",
        "Sally Jones": "apple_contacts",
    }


@pytest.mark.unit
def test_a_source_supplied_name_is_not_displaced_by_a_derived_one(tmp_path: Path) -> None:
    engine, db = _engine(tmp_path)
    [canonical] = engine.assert_identities([_signal("Sally Jones", "apple_contacts")])

    engine.assert_identities([_signal("Sally", "email_local_part")])

    assert _preferred_name(db, str(canonical)) == "Sally Jones"


@pytest.mark.unit
def test_two_source_supplied_names_still_obey_the_accretion_gate(tmp_path: Path) -> None:
    """A second CURATED name does not flip the canonical on first sight — only a derived-only
    incumbent is released. Competing real names still need the count>=3 corroboration."""
    engine, db = _engine(tmp_path)
    [canonical] = engine.assert_identities([_signal("Sally Jones", "apple_contacts")])

    engine.assert_identities([_signal("Sal Jones", "apple_calendar")])

    assert _preferred_name(db, str(canonical)) == "Sally Jones"


@pytest.mark.unit
def test_a_candidate_name_does_not_release_a_derived_placeholder(tmp_path: Path) -> None:
    """A CANDIDATE is perception output, not a curated source read (RZI-005).

    Regression for the FIX-010 cross-lane defect: one unverified co-attendance guess
    ("Nina Novak" observed on an address the owner had just detached) took over a
    calendar-first person's derived name on FIRST sight, so the incremental store ended with a
    person a clean replay of the same world never produces (RZI-010). A candidate is recorded
    as provenance and must earn promotion through the ordinary accretion gate.
    """
    engine, db = _engine(tmp_path)
    [canonical] = engine.assert_identities([_signal("Sally", "email_local_part")])

    engine.assert_identities(
        [_signal("Nina Novak", "apple_calendar", kind=IdentityNameKind.candidate)]
    )

    assert _preferred_name(db, str(canonical)) == "Sally"
    # …but the observation is kept as inspectable provenance, never dropped.
    assert _variant_sources(db, str(canonical)) == {
        "Sally": "email_local_part",
        "Nina Novak": "apple_calendar",
    }


@pytest.mark.unit
def test_a_corroborated_candidate_still_earns_promotion_by_accretion(tmp_path: Path) -> None:
    """Blocking the first-sight release is not a mute: three observations still promote."""
    engine, db = _engine(tmp_path)
    [canonical] = engine.assert_identities([_signal("Sally", "email_local_part")])

    for source in ("apple_calendar", "apple_mail", "slack"):
        engine.assert_identities(
            [_signal("Sally Sampleton", source, kind=IdentityNameKind.candidate)]
        )

    assert _preferred_name(db, str(canonical)) == "Sally Sampleton"


@pytest.mark.unit
def test_a_candidate_still_upgrades_an_opaque_handle(tmp_path: Path) -> None:
    """An opaque handle is not a name at all — a candidate may still release it (RZI-018)."""
    engine, db = _engine(tmp_path)
    [canonical] = engine.assert_identities([_signal(None, "apple_calendar")])
    assert _preferred_name(db, str(canonical)) == SALLY  # the raw address stands in for a name

    engine.assert_identities(
        [_signal("Sally Sampleton", "apple_calendar", kind=IdentityNameKind.candidate)]
    )

    assert _preferred_name(db, str(canonical)) == "Sally Sampleton"


@pytest.mark.unit
def test_release_is_idempotent(tmp_path: Path) -> None:
    engine, db = _engine(tmp_path)
    [canonical] = engine.assert_identities([_signal("Sally", "email_local_part")])
    for _ in range(3):
        engine.assert_identities([_signal("Sally Jones", "apple_contacts")])

    assert _preferred_name(db, str(canonical)) == "Sally Jones"
