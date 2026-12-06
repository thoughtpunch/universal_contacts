"""Source-provenance views for the people store (global-provenance §2.3).

The people store's identity relations are provider-grain only (a canonical identity spans
sources), so each is exposed through an indexed ``<name>_by_source`` VIEW that aliases the
provider ``source`` column to both ``provider`` and ``source_id``. These prove the uniform
``SELECT ... WHERE source_id = ?`` predicate answers, the base ``source`` column is index-backed,
and view creation is idempotent.
"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime

import pytest

from universal_contacts import storage
from universal_contacts.completeness_contracts import source_backed_relations
from universal_contacts.schemas.evidence import IdentitySignal
from universal_contacts.schemas.identity import IdentifierType, RawIdentifier

_NOW = datetime(2026, 1, 2, 9, 0, tzinfo=UTC)
_NOW_STR = _NOW.isoformat()


def _conn() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.execute("PRAGMA foreign_keys=ON")
    storage.create_tables(conn)
    return conn


def _make_person(conn: sqlite3.Connection, person_id: str) -> None:
    storage.create_person(conn, person_id, "Placeholder", _NOW_STR)


@pytest.mark.unit
def test_identifiers_are_source_queryable_via_view() -> None:
    """§2.3: an identifier row is queryable by its provider grain (source AS source_id)."""
    conn = _conn()
    _make_person(conn, "p1")
    _make_person(conn, "p2")
    storage.insert_identifier(
        conn, "p1", "email", "a@example.com", "a@example.com", "apple_contacts", _NOW_STR
    )
    storage.insert_identifier(
        conn, "p2", "email", "b@example.org", "b@example.org", "gmail", _NOW_STR
    )
    rows = [
        tuple(r)
        for r in conn.execute(
            "SELECT provider, source_id, canonical_id, value "
            "FROM identifiers_by_source WHERE source_id = ?",
            ("apple_contacts",),
        ).fetchall()
    ]
    assert rows == [("apple_contacts", "apple_contacts", "p1", "a@example.com")]


@pytest.mark.unit
def test_name_variants_are_source_queryable_via_view() -> None:
    """§2.3: a name-variant row is queryable by its provider grain."""
    conn = _conn()
    _make_person(conn, "p1")
    storage.upsert_name_variant(conn, "p1", "Alice", "imessage")
    storage.upsert_name_variant(conn, "p1", "Al", "apple_contacts")
    rows = [
        tuple(r)
        for r in conn.execute(
            "SELECT provider, source_id, variant FROM name_variants_by_source WHERE source_id = ?",
            ("imessage",),
        ).fetchall()
    ]
    assert rows == [("imessage", "imessage", "Alice")]


@pytest.mark.unit
def test_identity_candidate_findings_are_source_queryable_via_view() -> None:
    """§2.3: an identity-candidate finding is queryable by IdentitySignal.source."""
    conn = _conn()
    signal = IdentitySignal(
        identifiers=[
            RawIdentifier(
                identifier_type=IdentifierType.email,
                value="c@example.com",
                source="gmail",
                observed_at=_NOW,
            )
        ],
        co_occurrence_context="observed together on one message",
        source="gmail",
        observed_at=_NOW,
    )
    finding_id = storage.append_identity_candidate_finding(conn, signal, _NOW_STR)
    rows = [
        tuple(r)
        for r in conn.execute(
            "SELECT provider, source_id, id "
            "FROM identity_candidate_findings_by_source WHERE source_id = ?",
            ("gmail",),
        ).fetchall()
    ]
    assert rows == [("gmail", "gmail", finding_id)]


@pytest.mark.unit
def test_registered_views_exist_and_are_index_backed() -> None:
    """Every registered relation is a VIEW in the live schema and its base source col is indexed."""
    conn = _conn()
    view_names = {
        r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='view'").fetchall()
    }
    index_sql = "\n".join(
        r[0]
        for r in conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='index' AND sql IS NOT NULL"
        ).fetchall()
    )
    for rel in source_backed_relations():
        assert rel.is_view
        assert rel.relation in view_names
    # The base `source` column each view aliases to source_id is index-backed for the predicate.
    for base in ("identifiers", "name_variants", "identity_candidate_findings"):
        assert f"ON {base}(source)" in index_sql


@pytest.mark.unit
def test_source_provenance_views_are_idempotent() -> None:
    """Re-running create_tables() must not change the schema (CREATE VIEW/INDEX IF NOT EXISTS)."""
    conn = _conn()
    before = sorted(
        r[0] for r in conn.execute("SELECT sql FROM sqlite_master WHERE sql IS NOT NULL")
    )
    storage.create_tables(conn)
    after = sorted(
        r[0] for r in conn.execute("SELECT sql FROM sqlite_master WHERE sql IS NOT NULL")
    )
    assert before == after
