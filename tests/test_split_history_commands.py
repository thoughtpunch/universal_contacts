"""Unit tests for universal-contacts history and universal-contacts split commands."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest
from click.testing import CliRunner

from universal_contacts.cli import cli
from universal_contacts.engine import PeopleEngine
from universal_contacts.storage import get_merge_history_for_canonical

NOW = datetime(2024, 1, 15, 12, 0, 0, tzinfo=UTC)
NOW_ISO = NOW.isoformat()

ID_A = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
ID_B = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
ID_C = "cccccccc-cccc-cccc-cccc-cccccccccccc"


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


def _merge_log(conn, from_id, into_id, merge_type="name_only", confidence=0.99, snapshot=None):
    conn.execute(
        """INSERT INTO merge_log
           (merged_from_canonical_id, merged_into_canonical_id, reason, merged_at,
            merge_type, confidence, source_identifiers_snapshot)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (
            from_id,
            into_id,
            "test merge",
            NOW_ISO,
            merge_type,
            confidence,
            json.dumps(snapshot or []),
        ),
    )


# ── get_merge_history_for_canonical ──────────────────────────────────────────


@pytest.mark.unit
def test_history_shows_absorbed_rows(tmp_path):
    db = _fresh_db(tmp_path)
    conn = _get_conn(db)
    _p(conn, ID_A, "Alice Liddell")
    _i(conn, ID_A, "email", "alice@work.com", "apple_contacts")
    _merge_log(conn, ID_B, ID_A, snapshot=["contact-bbb"])
    conn.commit()

    rows = get_merge_history_for_canonical(conn, ID_A)
    assert len(rows) == 1
    assert rows[0]["merged_from_canonical_id"] == ID_B
    assert rows[0]["merged_into_canonical_id"] == ID_A
    assert rows[0]["contact_ids_snapshot"] == ["contact-bbb"]


@pytest.mark.unit
def test_history_empty_for_never_merged(tmp_path):
    db = _fresh_db(tmp_path)
    conn = _get_conn(db)
    _p(conn, ID_A, "Alice Liddell")
    _i(conn, ID_A, "email", "alice@work.com")
    conn.commit()

    assert get_merge_history_for_canonical(conn, ID_A) == []


@pytest.mark.unit
def test_history_shows_both_directions(tmp_path):
    """A canonical that absorbed B and was later itself absorbed by C shows all rows."""
    db = _fresh_db(tmp_path)
    conn = _get_conn(db)
    _p(conn, ID_A, "Alice")
    _i(conn, ID_A, "email", "a@x.com")
    _merge_log(conn, ID_B, ID_A, snapshot=["contact-b"])  # A absorbed B
    _merge_log(conn, ID_A, ID_C, snapshot=["contact-a"])  # C absorbed A
    conn.commit()

    rows = get_merge_history_for_canonical(conn, ID_A)
    directions = {(r["merged_from_canonical_id"], r["merged_into_canonical_id"]) for r in rows}
    assert (ID_B, ID_A) in directions
    assert (ID_A, ID_C) in directions


# ── history CLI command ───────────────────────────────────────────────────────


@pytest.mark.unit
def test_history_command_json(tmp_path):
    db = _fresh_db(tmp_path)
    conn = _get_conn(db)
    _p(conn, ID_A, "Alice Liddell")
    _i(conn, ID_A, "email", "alice@work.com")
    _merge_log(conn, ID_B, ID_A, confidence=0.999, snapshot=["contact-bbb"])
    conn.commit()

    result = CliRunner().invoke(cli, ["history", ID_A, "--json", "--db", db])
    assert result.exit_code == 0
    data = json.loads(result.output)
    assert len(data) == 1
    assert data[0]["merged_from_canonical_id"] == ID_B
    assert data[0]["contact_ids_snapshot"] == ["contact-bbb"]


@pytest.mark.unit
def test_history_command_prefix_resolution(tmp_path):
    db = _fresh_db(tmp_path)
    conn = _get_conn(db)
    _p(conn, ID_A, "Alice Liddell")
    _i(conn, ID_A, "email", "alice@work.com")
    conn.commit()

    # Short prefix — should resolve to ID_A
    result = CliRunner().invoke(cli, ["history", "aaaaaaaa", "--json", "--db", db])
    assert result.exit_code == 0


@pytest.mark.unit
def test_history_command_unknown_id_exits_1(tmp_path):
    db = _fresh_db(tmp_path)
    result = CliRunner().invoke(cli, ["history", "00000000", "--db", db])
    assert result.exit_code == 1


@pytest.mark.unit
def test_history_command_no_history_pretty(tmp_path):
    db = _fresh_db(tmp_path)
    conn = _get_conn(db)
    _p(conn, ID_A, "Alice Liddell")
    _i(conn, ID_A, "email", "alice@work.com")
    conn.commit()

    result = CliRunner().invoke(cli, ["history", ID_A, "--db", db])
    assert result.exit_code == 0
    assert "No merge history" in result.output


# ── split CLI command ─────────────────────────────────────────────────────────


@pytest.mark.unit
def test_split_creates_new_canonical(tmp_path):
    db = _fresh_db(tmp_path)
    conn = _get_conn(db)
    _p(conn, ID_A, "Alice Liddell")
    _i(conn, ID_A, "apple_contact_id", "contact-aaa", "apple_contacts")
    _i(conn, ID_A, "apple_contact_id", "contact-bbb", "apple_contacts")
    _i(conn, ID_A, "email", "alice@work.com")
    conn.commit()

    result = CliRunner().invoke(
        cli,
        ["split", ID_A, "contact-bbb", "--yes", "--json", "--db", db],
    )
    assert result.exit_code == 0
    data = json.loads(result.output)
    assert data["original_id"] == ID_A
    assert data["new_id"] != ID_A
    assert data["split_contact_ids"] == ["contact-bbb"]
    assert data["veto_inserted"] is True

    # Two canonicals now exist
    count = conn.execute("SELECT COUNT(*) FROM persons").fetchone()[0]
    assert count == 2


@pytest.mark.unit
def test_split_original_retains_remaining_identifiers(tmp_path):
    db = _fresh_db(tmp_path)
    conn = _get_conn(db)
    _p(conn, ID_A, "Alice Liddell")
    _i(conn, ID_A, "apple_contact_id", "contact-aaa")
    _i(conn, ID_A, "apple_contact_id", "contact-bbb")
    _i(conn, ID_A, "email", "alice@work.com")
    conn.commit()

    result = CliRunner().invoke(cli, ["split", ID_A, "contact-bbb", "--yes", "--json", "--db", db])
    assert result.exit_code == 0
    data = json.loads(result.output)
    new_id = data["new_id"]

    # contact-aaa still belongs to original
    original_contacts = conn.execute(
        "SELECT normalized_value FROM identifiers"
        " WHERE canonical_id = ? AND identifier_type = 'apple_contact_id'",
        (ID_A,),
    ).fetchall()
    assert any(r[0] == "contact-aaa" for r in original_contacts)

    # contact-bbb belongs to new canonical
    new_contacts = conn.execute(
        "SELECT normalized_value FROM identifiers"
        " WHERE canonical_id = ? AND identifier_type = 'apple_contact_id'",
        (new_id,),
    ).fetchall()
    assert any(r[0] == "contact-bbb" for r in new_contacts)


@pytest.mark.unit
def test_split_veto_prevents_rescore_remerge(tmp_path):
    """After split, rescore must not re-merge the two resulting canonicals."""
    db = _fresh_db(tmp_path)
    conn = _get_conn(db)
    _p(conn, ID_A, "Thessaly Vornhaut")
    _i(conn, ID_A, "apple_contact_id", "contact-aaa")
    _i(conn, ID_A, "apple_contact_id", "contact-bbb")
    _i(conn, ID_A, "email", "thessaly@x.com")
    conn.commit()

    # Split off contact-bbb
    split_result = CliRunner().invoke(cli, ["split", ID_A, "contact-bbb", "--yes", "--json", "--db", db])
    assert split_result.exit_code == 0

    # Rescore should find 0 merges (veto blocks it)
    rescore_result = CliRunner().invoke(cli, ["rescore", "--json", "--db", db])
    assert rescore_result.exit_code == 0
    data = json.loads(rescore_result.output)
    assert data["merged"] == 0


@pytest.mark.unit
def test_split_person_not_found_exits_1(tmp_path):
    db = _fresh_db(tmp_path)
    result = CliRunner().invoke(
        cli,
        ["split", "00000000-0000-0000-0000-000000000000", "contact-x", "--db", db],
    )
    assert result.exit_code == 1


@pytest.mark.unit
def test_split_invalid_contact_id_exits_1(tmp_path):
    """Splitting a contact_id that doesn't exist leaves the original untouched."""
    db = _fresh_db(tmp_path)
    conn = _get_conn(db)
    _p(conn, ID_A, "Alice Liddell")
    _i(conn, ID_A, "apple_contact_id", "contact-aaa")
    conn.commit()

    # contact-bbb doesn't exist — split_person raises InvalidSplitError (would empty original)
    result = CliRunner().invoke(cli, ["split", ID_A, "contact-aaa", "--yes", "--json", "--db", db])
    # This splits the ONLY contact off — should fail (would leave original empty)
    assert result.exit_code == 1
    assert json.loads(result.output)["code"] == "INVALID_SPLIT_ERROR"
