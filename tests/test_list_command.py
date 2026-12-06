"""Unit tests for enhanced universal-contacts list command."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from click.testing import CliRunner

from universal_contacts.cli import cli
from universal_contacts.engine import PeopleEngine

NOW = datetime(2024, 1, 15, 12, 0, 0, tzinfo=UTC)
NOW_ISO = NOW.isoformat()


def _make_db(tmp_path) -> str:
    db_path = str(tmp_path / "people.db")
    engine = PeopleEngine(db_path=db_path, now=NOW)
    engine.initialize()
    conn = engine._conn_or_raise()

    def _p(cid, name):
        conn.execute(
            "INSERT INTO persons (id, preferred_name, created_at, updated_at) VALUES (?, ?, ?, ?)",
            (cid, name, NOW_ISO, NOW_ISO),
        )

    def _i(cid, id_type, value, source="test"):
        conn.execute(
            """INSERT OR IGNORE INTO identifiers
               (canonical_id, identifier_type, value, normalized_value, source, observed_at)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (cid, id_type, value, value.lower(), source, NOW_ISO),
        )

    _p("aaa", "Alice Liddell")
    _i("aaa", "email", "alice@work.com", "apple_contacts")
    _i("aaa", "calendar_email", "alice@personal.com", "apple_calendar")

    _p("bbb", "Bob Builder")
    _i("bbb", "email", "bob@acme.com", "apple_mail")

    _p("ccc", "Carol Corps")
    _i("ccc", "calendar_email", "carol@meetco.com", "apple_calendar")
    _i("ccc", "email", "carol@meetco.com", "apple_contacts")
    _i("ccc", "phone_e164", "+14155551234", "apple_contacts")

    conn.commit()
    return db_path


@pytest.mark.unit
def test_search_by_name(tmp_path):
    db = _make_db(tmp_path)
    result = CliRunner().invoke(cli, ["list", "--search", "alice", "--json", "--db", db])
    assert result.exit_code == 0
    import json

    data = json.loads(result.output)
    assert len(data) == 1
    assert data[0]["preferred_name"] == "Alice Liddell"


@pytest.mark.unit
def test_search_by_email_substring(tmp_path):
    db = _make_db(tmp_path)
    result = CliRunner().invoke(cli, ["list", "--search", "acme", "--json", "--db", db])
    assert result.exit_code == 0
    import json

    data = json.loads(result.output)
    assert len(data) == 1
    assert data[0]["preferred_name"] == "Bob Builder"


@pytest.mark.unit
def test_search_case_insensitive(tmp_path):
    db = _make_db(tmp_path)
    result = CliRunner().invoke(cli, ["list", "--search", "ALICE", "--json", "--db", db])
    assert result.exit_code == 0
    import json

    data = json.loads(result.output)
    assert len(data) == 1


@pytest.mark.unit
def test_search_no_match_returns_empty(tmp_path):
    db = _make_db(tmp_path)
    result = CliRunner().invoke(cli, ["list", "--search", "zzznomatch", "--json", "--db", db])
    assert result.exit_code == 0
    import json

    data = json.loads(result.output)
    assert data == []


@pytest.mark.unit
def test_sort_by_identifiers_descending(tmp_path):
    db = _make_db(tmp_path)
    result = CliRunner().invoke(cli, ["list", "--sort", "identifiers", "--json", "--db", db])
    assert result.exit_code == 0
    import json

    data = json.loads(result.output)
    counts = [r["identifier_count"] for r in data]
    assert counts == sorted(counts, reverse=True)


@pytest.mark.unit
def test_sort_by_email(tmp_path):
    db = _make_db(tmp_path)
    result = CliRunner().invoke(cli, ["list", "--sort", "email", "--json", "--db", db])
    assert result.exit_code == 0
    import json

    data = json.loads(result.output)
    emails = [r["emails"][0] if r["emails"] else "\xff" for r in data]
    assert emails == sorted(emails)


@pytest.mark.unit
def test_source_filter_mail(tmp_path):
    db = _make_db(tmp_path)
    result = CliRunner().invoke(cli, ["list", "--source", "mail", "--json", "--db", db])
    assert result.exit_code == 0
    import json

    data = json.loads(result.output)
    for r in data:
        assert any(s in ("apple_mail", "apple_mail_sent", "gmail") for s in r["sources"])


@pytest.mark.unit
def test_source_filter_calendar(tmp_path):
    db = _make_db(tmp_path)
    result = CliRunner().invoke(cli, ["list", "--source", "calendar", "--json", "--db", db])
    assert result.exit_code == 0
    import json

    data = json.loads(result.output)
    for r in data:
        assert any(s in ("apple_calendar", "google_calendar") for s in r["sources"])


@pytest.mark.unit
def test_sources_field_present_in_output(tmp_path):
    db = _make_db(tmp_path)
    result = CliRunner().invoke(cli, ["list", "--json", "--db", db])
    assert result.exit_code == 0
    import json

    data = json.loads(result.output)
    for r in data:
        assert "sources" in r
        assert isinstance(r["sources"], list)


@pytest.mark.unit
def test_sources_field_reflects_contributing_sources(tmp_path):
    db = _make_db(tmp_path)
    result = CliRunner().invoke(cli, ["list", "--search", "alice", "--json", "--db", db])
    import json

    data = json.loads(result.output)
    assert len(data) == 1
    assert "apple_contacts" in data[0]["sources"]
    assert "apple_calendar" in data[0]["sources"]
