"""Unit tests for universal-contacts corrections: audit table, correct_person, merge, split."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime

import pytest

from universal_contacts import storage
from universal_contacts.engine import PeopleEngine
from universal_contacts.errors import MergeError, PersonNotFoundError
from universal_contacts.schemas.ids import CanonicalID

NOW = datetime(2024, 1, 15, 12, 0, 0, tzinfo=UTC)


def make_engine() -> PeopleEngine:
    engine = PeopleEngine(db_path=":memory:", now=NOW)
    engine.initialize()
    return engine


def seed_person(engine: PeopleEngine, name: str, email: str) -> str:
    """Insert a person via direct storage insert. Returns canonical_id string.

    Uses direct storage insertion rather than assert_identities to avoid
    the automatic soft-merge that fires for similarly-named persons.
    """
    import uuid as _uuid

    person_id = str(_uuid.uuid4())
    conn = engine._conn_or_raise()
    now_str = NOW.isoformat()
    with conn:
        storage.create_person(conn, person_id, name, now_str)
        storage.insert_identifier(conn, person_id, "email", email, email.lower(), "test", now_str)
    return person_id


# ── Section 3: Corrections audit table ────────────────────────────────────────


@pytest.mark.unit
def test_corrections_table_created_idempotent() -> None:
    """Migration idempotency: run create_tables twice, table exists exactly once."""
    conn = sqlite3.connect(":memory:")
    conn.execute("PRAGMA foreign_keys = ON")
    storage.create_tables(conn)
    # Second call must not raise
    storage.create_tables(conn)
    row = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='corrections'",
    ).fetchone()
    assert row is not None, "corrections table missing after two migrations"


@pytest.mark.unit
def test_write_and_read_correction() -> None:
    """write_correction returns a UUID; read_corrections returns the written row."""
    conn = sqlite3.connect(":memory:")
    storage.create_tables(conn)
    conn.commit()

    cid = "aaaaaaaa-0000-0000-0000-000000000000"
    correction_id = storage.write_correction(
        conn,
        correction_type="identity",
        entity_canonical_id=cid,
        reason="owner said so",
        source="chat",
        now="2024-01-15T12:00:00+00:00",
        field="preferred_name",
        old_value="Alice",
        new_value="Alicia",
    )
    conn.commit()

    assert len(correction_id) == 36  # UUID4 string length

    rows = storage.read_corrections(conn, entity_canonical_id=cid)
    assert len(rows) == 1
    row = rows[0]
    assert row["correction_id"] == correction_id
    assert row["correction_type"] == "identity"
    assert row["entity_canonical_id"] == cid
    assert row["field"] == "preferred_name"
    assert row["old_value"] == "Alice"
    assert row["new_value"] == "Alicia"
    assert row["reason"] == "owner said so"
    assert row["source"] == "chat"
    assert row["corrected_by"] == "owner"


@pytest.mark.unit
def test_corrections_table_append_only() -> None:
    """No delete_correction or update_correction method exists on PeopleDB or storage module."""
    import universal_contacts.storage as st

    assert not hasattr(st, "delete_correction"), "delete_correction must not exist in storage"
    assert not hasattr(st, "update_correction"), "update_correction must not exist in storage"


@pytest.mark.unit
def test_read_corrections_filter_by_entity_id() -> None:
    """read_corrections(entity_canonical_id=X) returns only rows for X."""
    conn = sqlite3.connect(":memory:")
    storage.create_tables(conn)
    conn.commit()

    now = "2024-01-15T12:00:00+00:00"
    cid_a = "aaaaaaaa-0000-0000-0000-000000000001"
    cid_b = "aaaaaaaa-0000-0000-0000-000000000002"

    storage.write_correction(
        conn,
        "identity",
        cid_a,
        "reason a",
        "chat",
        now,
        field="preferred_name",
        new_value="Alice",
    )
    storage.write_correction(
        conn,
        "identity",
        cid_b,
        "reason b",
        "chat",
        now,
        field="preferred_name",
        new_value="Bob",
    )
    conn.commit()

    rows_a = storage.read_corrections(conn, entity_canonical_id=cid_a)
    assert len(rows_a) == 1
    assert rows_a[0]["entity_canonical_id"] == cid_a

    rows_b = storage.read_corrections(conn, entity_canonical_id=cid_b)
    assert len(rows_b) == 1
    assert rows_b[0]["entity_canonical_id"] == cid_b


# ── Section 1: Engine correction methods ──────────────────────────────────────


@pytest.mark.unit
def test_correct_person_preferred_name() -> None:
    """correct_person updates preferred_name and writes an audit row."""
    engine = make_engine()
    person_id = seed_person(engine, "Alice Example", "alice@example.com")

    correction_id = engine.correct_person(
        person_id=person_id,
        field="preferred_name",
        value="Alicia Example",
        reason="Owner corrected name",
        source="chat",
    )

    assert len(correction_id) == 36

    # Verify name changed
    import uuid as _uuid

    cid = CanonicalID(value=_uuid.UUID(person_id))
    ps = engine.get_person(cid)
    assert ps is not None
    assert ps.preferred_name == "Alicia Example"

    # Verify audit row
    rows = engine.read_corrections(entity_canonical_id=person_id)
    assert len(rows) == 1
    assert rows[0]["correction_type"] == "identity"
    assert rows[0]["field"] == "preferred_name"
    assert rows[0]["new_value"] == "Alicia Example"


@pytest.mark.unit
def test_correct_person_not_found_raises() -> None:
    """correct_person raises PersonNotFoundError for unknown person_id."""
    engine = make_engine()
    with pytest.raises(PersonNotFoundError):
        engine.correct_person(
            person_id="00000000-0000-0000-0000-000000000000",
            field="preferred_name",
            value="Ghost",
            reason="test",
            source="chat",
        )


@pytest.mark.unit
def test_note_person_writes_audit_row() -> None:
    """note_person writes a correction row of type 'note'."""
    engine = make_engine()
    person_id = seed_person(engine, "Bob Example", "bob@example.com")

    correction_id = engine.note_person(
        person_id=person_id,
        text="Great presenter, very punctual.",
        source="chat",
    )
    assert len(correction_id) == 36

    rows = engine.read_corrections(entity_canonical_id=person_id, correction_type="note")
    assert len(rows) == 1
    assert rows[0]["reason"] == "Great presenter, very punctual."


# ── Section 2: Merge / split ──────────────────────────────────────────────────


@pytest.mark.unit
def test_merge_persons_basic() -> None:
    """merge_persons: B is soft-deleted, B's identifiers transfer to A, audit row written."""
    engine = make_engine()
    id_a = seed_person(engine, "Alice Example", "alice@example.com")
    id_b = seed_person(engine, "Alice B Example", "alice.b@example.com")

    correction_id = engine.merge_persons(
        person_id_a=id_a,
        person_id_b=id_b,
        reason="Duplicate record",
        source="admin",
    )
    assert len(correction_id) == 36

    # B should be soft-deleted (is_active=0)
    conn = engine._conn_or_raise()
    row = conn.execute(
        "SELECT is_active, merged_into_canonical_id FROM persons WHERE id = ?", (id_b,)
    ).fetchone()
    assert row is not None
    assert row[0] == 0, "B should be inactive after merge"
    assert row[1] == id_a, "B should point to A after merge"

    # B's email should now belong to A
    canonical_for_b_email = conn.execute(
        "SELECT canonical_id FROM identifiers WHERE value = 'alice.b@example.com'",
    ).fetchone()
    assert canonical_for_b_email is not None
    assert canonical_for_b_email[0] == id_a

    # Audit log
    rows = engine.read_corrections(entity_canonical_id=id_a, correction_type="merge")
    assert len(rows) == 1
    assert rows[0]["entity_b_canonical_id"] == id_b


@pytest.mark.unit
def test_merge_self_raises_merge_error() -> None:
    """merge_persons(A, A) raises MergeError."""
    engine = make_engine()
    person_id = seed_person(engine, "Alice Example", "alice@example.com")
    with pytest.raises(MergeError):
        engine.merge_persons(
            person_id_a=person_id,
            person_id_b=person_id,
            reason="test",
            source="test",
        )


@pytest.mark.unit
def test_merge_unknown_person_raises() -> None:
    """merge_persons raises PersonNotFoundError when person B does not exist."""
    engine = make_engine()
    id_a = seed_person(engine, "Alice Example", "alice@example.com")
    with pytest.raises(PersonNotFoundError):
        engine.merge_persons(
            person_id_a=id_a,
            person_id_b="00000000-0000-0000-0000-000000000099",
            reason="test",
            source="test",
        )


@pytest.mark.unit
def test_split_person_basic() -> None:
    """split_person: new canonical C is created with specified identifiers; A retains the rest."""
    engine = make_engine()
    id_a = seed_person(engine, "Alice Example", "alice@example.com")

    # Add a second identifier to person A
    conn = engine._conn_or_raise()
    with conn:
        conn.execute(
            "INSERT INTO identifiers"
            " (canonical_id, identifier_type, value, normalized_value, source, observed_at)"
            " VALUES (?, 'email', 'alice2@example.com', 'alice2@example.com',"
            " 'test', '2024-01-15')",
            (id_a,),
        )
    # Get identifier IDs
    rows = conn.execute("SELECT seq FROM identifiers WHERE canonical_id = ?", (id_a,)).fetchall()
    identifier_ids = [str(r[0]) for r in rows]
    assert len(identifier_ids) >= 2

    # Split: move one identifier to a new canonical
    id_to_move = identifier_ids[0]
    new_id, moved = engine.merge_persons_split_person(
        canonical_id=id_a,
        identifiers_to_move=[id_to_move],
        reason="Different people, same old merged record",
        source="admin",
    )

    assert new_id != id_a
    assert moved == 1  # rowcount-verified: exactly one identifier re-pointed

    # New canonical should have the moved identifier
    new_idents = conn.execute(
        "SELECT seq FROM identifiers WHERE canonical_id = ?", (new_id,)
    ).fetchall()
    assert any(str(r[0]) == id_to_move for r in new_idents)

    # Audit log for A
    audit_rows = engine.read_corrections(entity_canonical_id=id_a, correction_type="split")
    assert len(audit_rows) == 1
    assert audit_rows[0]["new_value"] == new_id

    # Rowcount-verified: a split with an identifier id that does NOT belong to A moves nothing.
    _new_id2, moved_none = engine.merge_persons_split_person(
        canonical_id=id_a,
        identifiers_to_move=["999999"],  # a seq that is not on A
        reason="wrong ids",
        source="admin",
    )
    assert moved_none == 0  # caller must treat this as SPLIT_MOVED_NOTHING, never success


@pytest.mark.unit
def test_is_active_migration() -> None:
    """Persons table has is_active, merged_into_canonical_id, merged_at columns after migration."""
    engine = make_engine()
    conn = engine._conn_or_raise()
    cols = {row[1] for row in conn.execute("PRAGMA table_info(persons)").fetchall()}
    assert "is_active" in cols
    assert "merged_into_canonical_id" in cols
    assert "merged_at" in cols
