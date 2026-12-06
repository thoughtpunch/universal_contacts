"""Unit tests for diagnostic storage queries — find_email_collisions, find_phone_collisions,
find_exact_name_dupes, get_quality_issues.
"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime

import pytest

from universal_contacts import storage
from universal_contacts.engine import PeopleEngine
from universal_contacts.storage import (
    find_email_collisions,
    find_exact_name_dupes,
    find_phone_collisions,
    get_quality_issues,
)

NOW = datetime(2024, 1, 15, 12, 0, 0, tzinfo=UTC)
NOW_ISO = NOW.isoformat()


def _fresh_db() -> tuple[PeopleEngine, sqlite3.Connection]:
    engine = PeopleEngine(db_path=":memory:", now=NOW)
    engine.initialize()
    conn = engine._conn_or_raise()
    return engine, conn


def _insert_person(conn: sqlite3.Connection, cid: str, name: str) -> None:
    conn.execute(
        "INSERT INTO persons (id, preferred_name, created_at, updated_at) VALUES (?, ?, ?, ?)",
        (cid, name, NOW_ISO, NOW_ISO),
    )


def _insert_identifier(
    conn: sqlite3.Connection,
    cid: str,
    id_type: str,
    value: str,
    source: str = "test",
) -> None:
    # The REAL guarded writer: re-observing a currently-held (type, value) records nothing,
    # exactly as ingest behaves (interval ownership replaced the eternal UNIQUE dedup).
    storage.insert_identifier(conn, cid, id_type, value, value.lower(), source, NOW_ISO)


def _insert_identifier_raw(
    conn: sqlite3.Connection, cid: str, id_type: str, value: str, source: str = "test"
) -> None:
    """Construct a LEGACY split-record state directly (pre-family-grain data).

    The live writer now dedups on the email FAMILY, so a cross-family split can no longer be
    CREATED through it — but pre-existing stores can still hold one, and the diagnostics must
    keep detecting it. A corruption-detection fixture legitimately builds the corrupt rows raw.
    """
    conn.execute(
        """INSERT INTO identifiers
           (canonical_id, identifier_type, value, normalized_value, source, observed_at)
           VALUES (?, ?, ?, ?, ?, ?)""",
        (cid, id_type, value, value.lower(), source, NOW_ISO),
    )


# ── find_email_collisions ─────────────────────────────────────────────────────


@pytest.mark.unit
def test_email_collision_detected():
    # Same normalized value across different identifier types (email vs calendar_email)
    # bypasses the UNIQUE(identifier_type, normalized_value) constraint.
    _, conn = _fresh_db()
    _insert_person(conn, "aaa", "Alice")
    _insert_person(conn, "bbb", "Alicia")
    _insert_identifier_raw(conn, "aaa", "email", "alice@example.com")
    _insert_identifier_raw(conn, "bbb", "calendar_email", "alice@example.com")

    results = find_email_collisions(conn)
    assert len(results) == 1
    assert results[0]["value"] == "alice@example.com"
    assert set(results[0]["canonical_ids"]) == {"aaa", "bbb"}


@pytest.mark.unit
def test_email_collision_empty_graph():
    _, conn = _fresh_db()
    assert find_email_collisions(conn) == []


@pytest.mark.unit
def test_email_collision_no_false_positive():
    _, conn = _fresh_db()
    _insert_person(conn, "aaa", "Alice")
    _insert_person(conn, "bbb", "Bob")
    _insert_identifier(conn, "aaa", "email", "alice@example.com")
    _insert_identifier(conn, "bbb", "email", "bob@example.com")
    assert find_email_collisions(conn) == []


# ── find_phone_collisions ─────────────────────────────────────────────────────


@pytest.mark.unit
def test_phone_collision_empty_under_normal_ingest():
    # UNIQUE(identifier_type, normalized_value) prevents duplicate phone_e164 under
    # different canonical IDs via normal ingest — the second INSERT OR IGNORE is dropped.
    # find_phone_collisions guards against direct DB manipulation bypassing this.
    _, conn = _fresh_db()
    _insert_person(conn, "aaa", "Alice")
    _insert_person(conn, "bbb", "Alicia")
    _insert_identifier(conn, "aaa", "phone_e164", "+14155551234")
    _insert_identifier(conn, "bbb", "phone_e164", "+14155551234")  # silently ignored by UNIQUE

    # Only one canonical_id ends up with the phone — no collision reportable
    results = find_phone_collisions(conn)
    assert results == []


@pytest.mark.unit
def test_phone_collision_empty_graph():
    _, conn = _fresh_db()
    assert find_phone_collisions(conn) == []


# ── find_exact_name_dupes ─────────────────────────────────────────────────────


@pytest.mark.unit
def test_exact_name_dupe_detected():
    _, conn = _fresh_db()
    _insert_person(conn, "aaa", "Alice Liddell")
    _insert_person(conn, "bbb", "Alice Liddell")
    _insert_identifier(conn, "aaa", "email", "alice@work.com")
    _insert_identifier(conn, "bbb", "email", "alice@personal.com")

    results = find_exact_name_dupes(conn)
    assert len(results) == 1
    assert "alice liddell" in results[0]["preferred_name"]
    assert set(results[0]["canonical_ids"]) == {"aaa", "bbb"}


@pytest.mark.unit
def test_exact_name_dupe_case_insensitive():
    _, conn = _fresh_db()
    _insert_person(conn, "aaa", "Alice Smith")
    _insert_person(conn, "bbb", "alice smith")
    _insert_identifier(conn, "aaa", "email", "a@x.com")
    _insert_identifier(conn, "bbb", "email", "b@x.com")

    results = find_exact_name_dupes(conn)
    assert len(results) == 1


@pytest.mark.unit
def test_exact_name_dupe_empty_graph():
    _, conn = _fresh_db()
    assert find_exact_name_dupes(conn) == []


# ── get_quality_issues ────────────────────────────────────────────────────────


@pytest.mark.unit
def test_quality_junk_name_numeric():
    _, conn = _fresh_db()
    _insert_person(conn, "aaa", "8")
    _insert_identifier(conn, "aaa", "email", "x@x.com")

    issues = [i for i in get_quality_issues(conn) if i["canonical_id"] == "aaa"]
    assert any(i["issue_type"] == "junk_name" for i in issues)


@pytest.mark.unit
def test_quality_junk_name_system_id():
    _, conn = _fresh_db()
    _insert_person(conn, "aaa", "11POHLMI")
    _insert_identifier(conn, "aaa", "email", "x@x.com")

    issues = [i for i in get_quality_issues(conn) if i["canonical_id"] == "aaa"]
    assert any(i["issue_type"] == "junk_name" for i in issues)


@pytest.mark.unit
def test_quality_no_email():
    _, conn = _fresh_db()
    _insert_person(conn, "aaa", "Phone Guy")
    _insert_identifier(conn, "aaa", "phone_e164", "+14155551234")

    issues = [i for i in get_quality_issues(conn) if i["canonical_id"] == "aaa"]
    assert any(i["issue_type"] == "no_email" for i in issues)


@pytest.mark.unit
def test_quality_single_identifier():
    _, conn = _fresh_db()
    _insert_person(conn, "aaa", "Thin Record")
    _insert_identifier(conn, "aaa", "email", "thin@example.com")

    issues = [i for i in get_quality_issues(conn) if i["canonical_id"] == "aaa"]
    assert any(i["issue_type"] == "single_identifier" for i in issues)


@pytest.mark.unit
def test_quality_email_as_name():
    _, conn = _fresh_db()
    _insert_person(conn, "aaa", "alice@example.com")
    _insert_identifier(conn, "aaa", "email", "alice@example.com")

    issues = [i for i in get_quality_issues(conn) if i["canonical_id"] == "aaa"]
    assert any(i["issue_type"] == "email_as_name" for i in issues)


@pytest.mark.unit
def test_quality_clean_record_not_flagged():
    _, conn = _fresh_db()
    _insert_person(conn, "aaa", "Alice Liddell")
    _insert_identifier(conn, "aaa", "email", "alice@example.com")
    _insert_identifier(conn, "aaa", "calendar_email", "alice@work.com")

    issues = [i for i in get_quality_issues(conn) if i["canonical_id"] == "aaa"]
    assert issues == []


@pytest.mark.unit
def test_quality_empty_graph():
    _, conn = _fresh_db()
    assert get_quality_issues(conn) == []
