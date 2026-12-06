"""Timestamp-column-naming-contract conformance for the PeopleEngine schema.

Validates that every table PeopleEngine creates carries the contract-owned
``created_at``/``updated_at`` columns (and ``ingested_at`` on the INGESTED_RAW
``identifiers`` table), that the live schema self-check is clean, and that the
primary write paths actually stamp the new columns.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from universal_contacts.engine import PeopleEngine
from universal_contacts.schemas.evidence import IdentitySignal
from universal_contacts.schemas.identity import IdentifierType, RawIdentifier
from universal_contacts.storage import _PEOPLE_DB, PeopleDB

NOW = datetime(2026, 6, 20, 12, 0, 0, tzinfo=UTC)


def _engine() -> PeopleEngine:
    engine = PeopleEngine(db_path=":memory:", now=NOW)
    engine.initialize()
    return engine


@pytest.mark.unit
def test_assert_table_categories_clean_on_live_schema() -> None:
    """assert_table_categories() must return [] against the freshly migrated schema."""
    engine = _engine()
    conn = engine._conn_or_raise()
    problems = _PEOPLE_DB.assert_table_categories(conn)
    assert problems == [], problems


@pytest.mark.unit
def test_every_table_has_universal_columns() -> None:
    """created_at/updated_at on every declared table; ingested_at on INGESTED_RAW."""
    engine = _engine()
    conn = engine._conn_or_raise()
    from universal_contacts.schemas.db import TableCategory

    for table, category in PeopleDB.TABLE_CATEGORIES.items():
        if category is TableCategory.STRUCTURAL_EXCEPTION:
            continue
        cols = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
        assert "created_at" in cols, f"{table} missing created_at"
        assert "updated_at" in cols, f"{table} missing updated_at"
        if category is TableCategory.INGESTED_RAW:
            assert "ingested_at" in cols, f"{table} missing ingested_at"
        else:
            assert "ingested_at" not in cols, f"{table} must not carry ingested_at"


@pytest.mark.unit
def test_migration_idempotent_keeps_schema_clean() -> None:
    """Re-running initialize() (create_tables) must not break the contract self-check."""
    engine = PeopleEngine(db_path=":memory:", now=NOW)
    engine.initialize()
    engine.initialize()  # second migrate must not raise
    conn = engine._conn_or_raise()
    assert _PEOPLE_DB.assert_table_categories(conn) == []


@pytest.mark.unit
def test_identifier_write_stamps_audit_columns() -> None:
    """Ingesting an identity signal stamps created_at/updated_at/ingested_at on identifiers."""
    engine = _engine()
    signal = IdentitySignal(
        identifiers=[
            RawIdentifier(
                identifier_type=IdentifierType.email,
                value="alice@example.com",
                source="apple_contacts",
                observed_at=NOW,
            ),
        ],
        co_occurrence_context="alice example",
        source="apple_contacts",
        observed_at=NOW,
    )
    engine.assert_identities([signal])
    conn = engine._conn_or_raise()
    row = conn.execute(
        "SELECT created_at, updated_at, ingested_at FROM identifiers "
        "WHERE identifier_type = 'email'"
    ).fetchone()
    assert row is not None
    created_at, updated_at, ingested_at = row[0], row[1], row[2]
    assert created_at, "created_at must be stamped"
    assert updated_at, "updated_at must be stamped"
    assert ingested_at, "ingested_at must be stamped"
