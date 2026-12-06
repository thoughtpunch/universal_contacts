"""Multi-identity owner confirmation stays ONE owner carrying all identifiers (RZI-003).

Regression for onboarding-first-run-flow §1b: a person routinely has several emails/accounts and all
are the owner. `confirm_owner_identities` composes exactly these engine primitives —
Regression for onboarding-first-run-flow §1b: a person routinely has several emails/
accounts and all are the owner. `confirm_owner_identities` composes exactly these engine
primitives —
(a detected person) for each additional — and the result MUST be one owner person carrying every
chosen identifier, never several owners.
"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from pathlib import Path

import pytest

from universal_contacts.engine import PeopleEngine
from universal_contacts.schemas.owner_profile import OwnerCandidate

NOW = datetime(2026, 7, 4, 12, 0, tzinfo=UTC)


def _owner_state(db: Path, owner_id: str) -> tuple[int, set[str]]:
    with sqlite3.connect(str(db)) as conn:
        owners = conn.execute(
            "SELECT COUNT(*) FROM persons WHERE is_owner = 1 AND is_active = 1"
        ).fetchone()[0]
        emails = {
            r[0]
            for r in conn.execute(
                "SELECT value FROM identifiers WHERE canonical_id = ? "
                "AND identifier_type = 'email'",
                (owner_id,),
            ).fetchall()
        }
    return int(owners), emails


@pytest.mark.unit
def test_email_only_multi_identity_confirm_is_one_owner(tmp_path: Path) -> None:
    db = tmp_path / "people.db"
    engine = PeopleEngine(db_path=str(db), now=NOW)
    engine.initialize()
    # First identity establishes the owner canonical…
    owner = engine.confirm_owner(
        OwnerCandidate(email="a@example.com", source="admin_confirm", confidence=1.0), NOW
    )
    # …each additional email attaches to that same owner (the add_identifier arm).
    for extra in ("b@example.org", "c@example.net"):
        engine.add_identifier(
            str(owner), "email", extra, reason="owner alias", source="user_confirmed"
        )

    owners, emails = _owner_state(db, str(owner))
    assert owners == 1  # RZI-003: exactly one owner, never several
    assert emails == {"a@example.com", "b@example.org", "c@example.net"}


@pytest.mark.unit
def test_merging_a_detected_person_into_the_owner_keeps_one_owner(tmp_path: Path) -> None:
    db = tmp_path / "people.db"
    engine = PeopleEngine(db_path=str(db), now=NOW)
    engine.initialize()
    owner = engine.confirm_owner(
        OwnerCandidate(email="me@example.com", source="admin_confirm", confidence=1.0), NOW
    )
    # A second detected person (a distinct canonical) that is also the owner…
    other = engine.confirm_owner(
        OwnerCandidate(email="also-me@example.org", source="admin_confirm", confidence=1.0), NOW
    )
    assert str(other) != str(owner)  # confirm created a distinct person (and moved ownership)
    # …merged into the (re-established) owner → its identifiers transfer, one owner remains.
    engine.confirm_owner(
        OwnerCandidate(email="me@example.com", source="admin_confirm", confidence=1.0), NOW
    )
    engine.merge_persons(
        str(owner), str(other), reason="owner multi-identity confirm", source="user_confirmed"
    )

    owners, emails = _owner_state(db, str(owner))
    assert owners == 1
    assert {"me@example.com", "also-me@example.org"} <= emails
