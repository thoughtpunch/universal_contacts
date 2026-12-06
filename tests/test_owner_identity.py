"""Unit tests for owner identity stamping in PeopleEngine."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from universal_contacts.engine import PeopleEngine
from universal_contacts.schemas.evidence import IdentitySignal
from universal_contacts.testing.factories import make_identifier, make_identity_signal

NOW = datetime(2024, 1, 15, 12, 0, 0, tzinfo=UTC)


def make_engine() -> PeopleEngine:
    engine = PeopleEngine(db_path=":memory:", now=NOW)
    engine.initialize()
    return engine


def make_signal(email: str, is_self: bool = False, source: str = "test") -> IdentitySignal:
    return make_identity_signal(
        [make_identifier(email, source=source, observed_at=NOW)],
        is_self=is_self,
        source=source,
        co_occurrence_context=f"test signal for {email}",
        observed_at=NOW,
    )


@pytest.mark.unit
def test_assert_identities_stamps_owner_on_is_self() -> None:
    """assert_identities() with is_self=True stamps the resolved canonical as owner."""
    engine = make_engine()
    assert engine.get_owner_id() is None  # no owner yet

    [canonical] = engine.assert_identities([make_signal("alice@example.com", is_self=True)])

    owner = engine.get_owner_id()
    assert owner is not None
    assert owner == canonical


@pytest.mark.unit
def test_assert_identities_does_not_stamp_owner_for_non_self() -> None:
    """is_self=False signals never affect the owner."""
    engine = make_engine()
    engine.assert_identities([make_signal("other@example.com", is_self=False)])
    assert engine.get_owner_id() is None


@pytest.mark.unit
def test_assert_identities_owner_stamp_is_idempotent() -> None:
    """Repeated is_self=True signals for the same person don't change anything."""
    engine = make_engine()
    engine.assert_identities([make_signal("alice@example.com", is_self=True)])
    owner_first = engine.get_owner_id()

    engine.assert_identities([make_signal("alice@example.com", is_self=True)])
    owner_second = engine.get_owner_id()

    assert owner_first == owner_second


@pytest.mark.unit
def test_set_owner_atomically_clears_prior() -> None:
    """set_owner() clears any prior is_owner=1 and sets the new one in one transaction."""
    engine = make_engine()
    [alice] = engine.assert_identities([make_signal("alice@example.com", is_self=True)])
    [bob] = engine.assert_identities([make_signal("bob@example.com", is_self=False)])

    assert engine.get_owner_id() == alice

    engine.set_owner(bob)

    assert engine.get_owner_id() == bob
    # Verify at most one owner in DB
    conn = engine._conn_or_raise()
    count = conn.execute("SELECT COUNT(*) FROM persons WHERE is_owner = 1").fetchone()[0]
    assert count == 1


@pytest.mark.unit
def test_get_owner_id_returns_none_when_not_set() -> None:
    engine = make_engine()
    assert engine.get_owner_id() is None


@pytest.mark.unit
def test_initialize_twice_is_idempotent() -> None:
    """Calling initialize() on an already-initialized engine does not error."""
    engine = make_engine()
    engine.assert_identities([make_signal("alice@example.com", is_self=True)])
    owner_before = engine.get_owner_id()

    # Second initialize (simulates restart on same DB)
    engine.initialize()
    owner_after = engine.get_owner_id()

    assert owner_before == owner_after


@pytest.mark.unit
def test_migration_adds_is_owner_to_existing_db(tmp_path: pytest.fixture) -> None:
    """The is_owner migration runs cleanly on a pre-existing persons table."""
    import sqlite3

    db_file = str(tmp_path / "people.db")

    # Simulate a pre-migration DB — create persons without is_owner
    conn = sqlite3.connect(db_file)
    conn.execute("""
        CREATE TABLE persons (
            id TEXT PRIMARY KEY,
            preferred_name TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
    """)
    conn.execute(
        "INSERT INTO persons VALUES (?, ?, ?, ?)",
        ("test-uuid-0000-0000-000000000001", "Alice", NOW.isoformat(), NOW.isoformat()),
    )
    conn.commit()
    conn.close()

    # Running initialize() should migrate without error
    engine = PeopleEngine(db_path=db_file, now=NOW)
    engine.initialize()

    # is_owner column should now exist and default to 0
    conn2 = engine._conn_or_raise()
    row = conn2.execute("SELECT is_owner FROM persons LIMIT 1").fetchone()
    assert row[0] == 0


# ── Owner confirmation (explicit-owner-self-identification) ──────────────────────


@pytest.mark.unit
def test_confirm_owner_stamps_user_confirmed_exactly_one() -> None:
    """confirm_owner(candidate) stamps exactly one user_confirmed owner."""
    from universal_contacts.schemas.owner_profile import OwnerCandidate

    engine = make_engine()
    assert engine.has_confirmed_owner() is False

    owner = engine.confirm_owner(
        OwnerCandidate(email="alice@example.com", source="test", confidence=1.0), NOW
    )

    assert engine.has_confirmed_owner() is True
    assert engine.get_confirmed_owner() == owner
    assert engine.get_owner_source() == "user_confirmed"
    conn = engine._conn_or_raise()
    count = conn.execute("SELECT COUNT(*) FROM persons WHERE is_owner = 1").fetchone()[0]
    assert count == 1


@pytest.mark.unit
def test_confirm_owner_idempotent_and_deterministic() -> None:
    """Confirming the same email twice → same owner, still exactly one."""
    from universal_contacts.schemas.owner_profile import OwnerCandidate

    engine = make_engine()
    cand = OwnerCandidate(email="alice@example.com", source="test", confidence=1.0)
    owner1 = engine.confirm_owner(cand, NOW)
    owner2 = engine.confirm_owner(cand, NOW)

    assert owner1 == owner2
    conn = engine._conn_or_raise()
    assert conn.execute("SELECT COUNT(*) FROM persons WHERE is_owner = 1").fetchone()[0] == 1


@pytest.mark.unit
def test_confirm_owner_clears_prior_inferred_owner() -> None:
    """Confirming a different identity than a prior inferred owner replaces it (no two owners)."""
    from universal_contacts.schemas.owner_profile import OwnerCandidate

    engine = make_engine()
    # An inferred owner (e.g. a provider self-stamp) exists first.
    [inferred] = engine.assert_identities([make_signal("guess@example.com", is_self=True)])
    assert engine.get_owner_id() == inferred
    assert engine.has_confirmed_owner() is False  # inferred is not confirmed

    confirmed = engine.confirm_owner(
        OwnerCandidate(email="real@example.com", source="test", confidence=1.0), NOW
    )

    assert confirmed != inferred
    assert engine.get_confirmed_owner() == confirmed
    conn = engine._conn_or_raise()
    assert conn.execute("SELECT COUNT(*) FROM persons WHERE is_owner = 1").fetchone()[0] == 1


@pytest.mark.unit
def test_clear_owner_preserves_identifiers_and_reconfirm_relinks() -> None:
    """Onboarding "start over" keeps merged identifiers so a re-confirm re-links the same person.

    Reset-to-baseline preservation (mega-owner-onboarding-activation §1.4.3): ``clear_owner``
    un-stamps the owner (activation returns to ``needs_owner``) but deletes NOTHING — every
    identifier row survives, and confirming the same email again re-links the SAME canonical id
    (no split, no lost identity data).
    """
    from universal_contacts.schemas.owner_profile import OwnerCandidate

    engine = make_engine()
    owner = engine.confirm_owner(
        OwnerCandidate(email="alice@example.com", source="test", confidence=1.0), NOW
    )
    conn = engine._conn_or_raise()
    ids_before = conn.execute(
        "SELECT identifier_type, normalized_value FROM identifiers WHERE canonical_id = ? "
        "ORDER BY seq",
        (str(owner),),
    ).fetchall()
    assert ids_before  # the confirmed owner has at least the confirmed email identifier

    engine.clear_owner()

    assert engine.has_confirmed_owner() is False
    assert engine.get_owner_id() is None
    ids_after = conn.execute(
        "SELECT identifier_type, normalized_value FROM identifiers WHERE canonical_id = ? "
        "ORDER BY seq",
        (str(owner),),
    ).fetchall()
    assert ids_after == ids_before  # merged identifiers survive the reset untouched

    reconfirmed = engine.confirm_owner(
        OwnerCandidate(email="alice@example.com", source="test", confidence=1.0), NOW
    )
    assert reconfirmed == owner  # re-confirm re-links the SAME canonical person


@pytest.mark.unit
def test_require_confirmed_owner_raises_until_confirmed() -> None:
    """require_confirmed_owner() raises OwnerNotConfirmedError until a confirmed owner exists."""
    from universal_contacts.schemas.errors import OwnerNotConfirmedError
    from universal_contacts.schemas.owner_profile import OwnerCandidate

    engine = make_engine()
    # Inferred-only owner does NOT satisfy the gate.
    engine.assert_identities([make_signal("guess@example.com", is_self=True)])
    with pytest.raises(OwnerNotConfirmedError) as exc_info:
        engine.require_confirmed_owner()
    assert exc_info.value.details.get("fix_commands")

    owner = engine.confirm_owner(
        OwnerCandidate(email="real@example.com", source="test", confidence=1.0), NOW
    )
    assert engine.require_confirmed_owner() == owner


@pytest.mark.unit
def test_migration_inferred_owner_becomes_inferred_legacy(tmp_path: pytest.fixture) -> None:
    """A pre-existing inferred is_owner=1 row migrates to inferred_legacy (NOT confirmed)."""
    import sqlite3

    db_file = str(tmp_path / "people.db")
    conn = sqlite3.connect(db_file)
    conn.execute("""
        CREATE TABLE persons (
            id TEXT PRIMARY KEY,
            preferred_name TEXT NOT NULL,
            is_owner INTEGER DEFAULT 0,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
    """)
    conn.execute(
        "INSERT INTO persons (id, preferred_name, is_owner, created_at, updated_at) "
        "VALUES (?, ?, 1, ?, ?)",
        ("legacy-uuid-0000-0000-000000000001", "Legacy Owner", NOW.isoformat(), NOW.isoformat()),
    )
    conn.commit()
    conn.close()

    engine = PeopleEngine(db_path=db_file, now=NOW)
    engine.initialize()

    # The legacy inferred owner is NOT trusted by the gate.
    assert engine.get_owner_source() == "inferred_legacy"
    assert engine.has_confirmed_owner() is False
    from universal_contacts.schemas.errors import OwnerNotConfirmedError

    with pytest.raises(OwnerNotConfirmedError):
        engine.require_confirmed_owner()
