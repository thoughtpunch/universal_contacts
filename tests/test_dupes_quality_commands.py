"""Unit tests for universal-contacts dupes and universal-contacts quality commands."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest
from click.testing import CliRunner

from universal_contacts.cli import cli
from universal_contacts.engine import PeopleEngine

NOW = datetime(2024, 1, 15, 12, 0, 0, tzinfo=UTC)
NOW_ISO = NOW.isoformat()


def _fresh_db(tmp_path) -> str:
    db_path = str(tmp_path / "people.db")
    engine = PeopleEngine(db_path=db_path, now=NOW)
    engine.initialize()
    return db_path


def _get_conn(db_path: str):
    engine = PeopleEngine(db_path=db_path, now=NOW)
    engine.initialize()
    return engine._conn_or_raise()


def _p(conn, cid, name):
    conn.execute(
        "INSERT INTO persons (id, preferred_name, created_at, updated_at) VALUES (?, ?, ?, ?)",
        (cid, name, NOW_ISO, NOW_ISO),
    )


def _i(conn, cid, id_type, value, source="test"):
    conn.execute(
        """INSERT OR IGNORE INTO identifiers
           (canonical_id, identifier_type, value, normalized_value, source, observed_at)
           VALUES (?, ?, ?, ?, ?, ?)""",
        (cid, id_type, value, value.lower(), source, NOW_ISO),
    )


# ── dupes command ─────────────────────────────────────────────────────────────


@pytest.mark.unit
def test_dupes_email_collision_high_confidence(tmp_path):
    db = _fresh_db(tmp_path)
    conn = _get_conn(db)
    _p(conn, "aaa", "Alice")
    _p(conn, "bbb", "Alicia")
    _i(conn, "aaa", "email", "alice@example.com")
    _i(conn, "bbb", "calendar_email", "alice@example.com")
    conn.commit()

    result = CliRunner().invoke(cli, ["dupes", "--json", "--db", db])
    assert result.exit_code == 0
    data = json.loads(result.output)
    assert any(g["facet"] == "email_collision" and g["confidence"] == "HIGH" for g in data)


@pytest.mark.unit
def test_dupes_exact_name_medium_confidence(tmp_path):
    db = _fresh_db(tmp_path)
    conn = _get_conn(db)
    _p(conn, "aaa", "Alice Liddell")
    _p(conn, "bbb", "Alice Liddell")
    _i(conn, "aaa", "email", "alice@work.com")
    _i(conn, "bbb", "calendar_email", "alice@personal.com")
    conn.commit()

    result = CliRunner().invoke(cli, ["dupes", "--json", "--db", db])
    assert result.exit_code == 0
    data = json.loads(result.output)
    assert any(g["facet"] == "exact_name" and g["confidence"] == "MEDIUM" for g in data)


@pytest.mark.unit
def test_dupes_no_dupes_returns_empty(tmp_path):
    db = _fresh_db(tmp_path)
    conn = _get_conn(db)
    _p(conn, "aaa", "Alice")
    _p(conn, "bbb", "Bob")
    _i(conn, "aaa", "email", "alice@a.com")
    _i(conn, "bbb", "email", "bob@b.com")
    conn.commit()

    result = CliRunner().invoke(cli, ["dupes", "--json", "--db", db])
    assert result.exit_code == 0
    assert json.loads(result.output) == []


@pytest.mark.unit
def test_dupes_name_similarity_requires_fuzzy_flag(tmp_path):
    db = _fresh_db(tmp_path)
    conn = _get_conn(db)
    _p(conn, "aaa", "Jon Smith")
    _p(conn, "bbb", "John Smith")
    _i(conn, "aaa", "email", "jon@a.com")
    _i(conn, "bbb", "email", "john@b.com")
    conn.commit()

    result_no_fuzzy = CliRunner().invoke(cli, ["dupes", "--json", "--db", db])
    data_no_fuzzy = json.loads(result_no_fuzzy.output)
    assert not any(g["facet"] == "name_similarity" for g in data_no_fuzzy)

    result_fuzzy = CliRunner().invoke(cli, ["dupes", "--fuzzy", "--json", "--db", db])
    data_fuzzy = json.loads(result_fuzzy.output)
    assert any(g["facet"] == "name_similarity" and g["confidence"] == "LOW" for g in data_fuzzy)


# ── quality command ───────────────────────────────────────────────────────────


@pytest.mark.unit
def test_quality_all_four_types(tmp_path):
    db = _fresh_db(tmp_path)
    conn = _get_conn(db)
    _p(conn, "junk", "8")
    _i(conn, "junk", "email", "junk@x.com")

    _p(conn, "noemail", "Phone Only")
    _i(conn, "noemail", "phone_e164", "+14155551234")

    _p(conn, "thin", "Thin Record")
    _i(conn, "thin", "email", "thin@x.com")

    _p(conn, "emailname", "alice@example.com")
    _i(conn, "emailname", "email", "alice@example.com")
    _i(conn, "emailname", "calendar_email", "alice@calendar.com")

    conn.commit()

    result = CliRunner().invoke(cli, ["quality", "--json", "--db", db])
    assert result.exit_code == 0
    data = json.loads(result.output)
    types = {i["issue_type"] for i in data}
    assert "junk_name" in types
    assert "no_email" in types
    assert "single_identifier" in types
    assert "email_as_name" in types


@pytest.mark.unit
def test_quality_type_filter(tmp_path):
    db = _fresh_db(tmp_path)
    conn = _get_conn(db)
    _p(conn, "junk", "8")
    _i(conn, "junk", "email", "x@x.com")
    _p(conn, "noemail", "Phone Only")
    _i(conn, "noemail", "phone_e164", "+14155551234")
    conn.commit()

    result = CliRunner().invoke(cli, ["quality", "--type", "junk_name", "--json", "--db", db])
    assert result.exit_code == 0
    data = json.loads(result.output)
    assert all(i["issue_type"] == "junk_name" for i in data)
    assert len(data) >= 1


@pytest.mark.unit
def test_quality_clean_graph_empty(tmp_path):
    db = _fresh_db(tmp_path)
    conn = _get_conn(db)
    _p(conn, "aaa", "Alice Liddell")
    _i(conn, "aaa", "email", "alice@example.com")
    _i(conn, "aaa", "calendar_email", "alice@work.com")
    conn.commit()

    result = CliRunner().invoke(cli, ["quality", "--json", "--db", db])
    assert result.exit_code == 0
    assert json.loads(result.output) == []
