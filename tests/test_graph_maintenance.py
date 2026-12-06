"""Unit tests for people-graph-maintenance: lookup_email_any_type fix, rescore, rebuild."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest
from click.testing import CliRunner

from universal_contacts.cli import cli
from universal_contacts.engine import PeopleEngine
from universal_contacts.storage import (
    count_identifiers,
    count_persons,
    lookup_email_any_type,
)

NOW = datetime(2024, 1, 15, 12, 0, 0, tzinfo=UTC)
# Probes ask about the present of this pinned world (as-of contract).
AS_OF = "2026-09-01T00:00:00+00:00"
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


# ── lookup_email_any_type ─────────────────────────────────────────────────────


@pytest.mark.unit
def test_lookup_email_any_type_single_canonical(tmp_path):
    db = _fresh_db(tmp_path)
    conn = _get_conn(db)
    _p(conn, "aaa", "Alice")
    _i(conn, "aaa", "email", "alice@work.com")
    conn.commit()

    result = lookup_email_any_type(conn, "alice@work.com", as_of=AS_OF)
    assert result == ["aaa"]


@pytest.mark.unit
def test_lookup_email_any_type_multi_type_returns_both(tmp_path):
    """Same normalized email under different types across two canonicals → both returned."""
    db = _fresh_db(tmp_path)
    conn = _get_conn(db)
    _p(conn, "aaa", "Alice")
    _p(conn, "bbb", "Alicia")
    _i(conn, "aaa", "email", "alice@work.com")
    _i(conn, "bbb", "calendar_email", "alice@work.com")
    conn.commit()

    result = lookup_email_any_type(conn, "alice@work.com", as_of=AS_OF)
    assert set(result) == {"aaa", "bbb"}


@pytest.mark.unit
def test_lookup_email_any_type_no_match(tmp_path):
    db = _fresh_db(tmp_path)
    conn = _get_conn(db)
    conn.commit()

    assert lookup_email_any_type(conn, "nobody@nowhere.com", as_of=AS_OF) == []


@pytest.mark.unit
def test_email_collision_goes_to_review_on_resync(tmp_path):
    """Two canonicals holding one email under different types are NOT merged by a signal.

    One key answering for two people identifies neither: both stay, the pair is queued.
    """
    from universal_contacts.schemas.evidence import IdentitySignal
    from universal_contacts.schemas.identity import IdentifierType, IdentityName, RawIdentifier

    db = _fresh_db(tmp_path)
    engine = PeopleEngine(db_path=db, now=NOW)
    engine.initialize()
    conn = engine._conn_or_raise()

    # Manually create the split-record state: same email under different types.
    # Use valid UUIDs since engine._uuid_from_str requires them.
    id_a = "aaaaaaaa-0000-0000-0000-000000000001"
    id_b = "bbbbbbbb-0000-0000-0000-000000000002"
    _p(conn, id_a, "Alice")
    _i(conn, id_a, "email", "alice@work.com")
    _p(conn, id_b, "Alicia")
    _i(conn, id_b, "calendar_email", "alice@work.com")
    conn.commit()

    assert count_persons(conn) == 2

    # Now process a signal with that email — the hard-key path finds both claimants
    signal = IdentitySignal(
        source="apple_calendar",
        co_occurrence_context="apple calendar identity",
        display_name=IdentityName(value="Alice", source="apple_calendar", confidence=0.8),
        observed_at=NOW,
        identifiers=[
            RawIdentifier(
                identifier_type=IdentifierType.calendar_email,
                value="alice@work.com",
                source="apple_calendar",
                observed_at=NOW,
            ),
        ],
    )
    [resolved] = engine.assert_identities([signal])

    assert str(resolved) not in {id_a, id_b}
    assert count_persons(conn) == 3
    assert conn.execute("SELECT COUNT(*) FROM merge_log").fetchone()[0] == 0
    pending = conn.execute(
        "SELECT a_canonical_id, b_canonical_id FROM merge_candidates WHERE status = 'pending'"
    ).fetchall()
    assert {id_a, id_b} in [set(row) for row in pending]


# ── rescore command ───────────────────────────────────────────────────────────


@pytest.mark.unit
def test_rescore_queues_rare_name_split(tmp_path):
    """Two persons with the same rare name and no shared identifiers are queued for review."""
    db = _fresh_db(tmp_path)
    conn = _get_conn(db)
    # Thessaly Vornhaut — very rare name (rarity_weight ~1.0)
    _p(conn, "aaa", "Thessaly Vornhaut")
    _i(conn, "aaa", "phone_e164", "+14155551111")
    _p(conn, "bbb", "Thessaly Vornhaut")
    _i(conn, "bbb", "email", "thessaly@example.com")
    conn.commit()

    assert count_persons(conn) == 2

    result = CliRunner().invoke(cli, ["rescore", "--json", "--db", db])
    assert result.exit_code == 0
    data = json.loads(result.output)
    assert data["merged"] == 0
    assert data["queued"] == 1
    assert count_persons(conn) == 2
    queued = conn.execute(
        "SELECT COUNT(*) FROM merge_candidates WHERE status = 'pending'"
    ).fetchone()
    assert queued[0] == 1


@pytest.mark.unit
def test_rescore_skips_common_names(tmp_path):
    """Two persons named 'John Smith' are NOT merged (too common)."""
    db = _fresh_db(tmp_path)
    conn = _get_conn(db)
    _p(conn, "aaa", "John Smith")
    _i(conn, "aaa", "email", "john1@a.com")
    _p(conn, "bbb", "John Smith")
    _i(conn, "bbb", "email", "john2@b.com")
    conn.commit()

    result = CliRunner().invoke(cli, ["rescore", "--json", "--db", db])
    assert result.exit_code == 0
    data = json.loads(result.output)
    assert data["merged"] == 0
    assert count_persons(conn) == 2


@pytest.mark.unit
def test_rescore_skips_excluded_names(tmp_path):
    """Single-word or junk names are excluded from rescore."""
    db = _fresh_db(tmp_path)
    conn = _get_conn(db)
    _p(conn, "aaa", "Alice")  # single word — excluded
    _i(conn, "aaa", "email", "alice@x.com")
    _p(conn, "bbb", "Alice")
    _i(conn, "bbb", "email", "alice@y.com")
    conn.commit()

    result = CliRunner().invoke(cli, ["rescore", "--json", "--db", db])
    assert result.exit_code == 0
    data = json.loads(result.output)
    assert data["merged"] == 0


@pytest.mark.unit
def test_rescore_skips_vetoed_pair(tmp_path):
    """Vetoed pair with matching rare name is not merged."""
    db = _fresh_db(tmp_path)
    conn = _get_conn(db)
    _p(conn, "aaa", "Ondrea Kestrelmoor")
    _i(conn, "aaa", "apple_contact_id", "contact-aaa")
    _i(conn, "aaa", "email", "ondrea1@x.com")
    _p(conn, "bbb", "Ondrea Kestrelmoor")
    _i(conn, "bbb", "apple_contact_id", "contact-bbb")
    _i(conn, "bbb", "email", "ondrea2@y.com")
    # Insert veto
    conn.execute(
        "INSERT INTO merge_veto (a_source_item_id, b_source_item_id, vetoed_at, reason)"
        " VALUES (?, ?, ?, ?)",
        ("contact-aaa", "contact-bbb", NOW_ISO, "test"),
    )
    conn.commit()

    result = CliRunner().invoke(cli, ["rescore", "--json", "--db", db])
    assert result.exit_code == 0
    data = json.loads(result.output)
    assert data["merged"] == 0
    assert count_persons(conn) == 2


@pytest.mark.unit
def test_rescore_empty_graph(tmp_path):
    db = _fresh_db(tmp_path)
    result = CliRunner().invoke(cli, ["rescore", "--json", "--db", db])
    assert result.exit_code == 0
    data = json.loads(result.output)
    assert data["merged"] == 0
    assert data["persons_evaluated"] == 0


# ── rebuild command ───────────────────────────────────────────────────────────


@pytest.mark.unit
def test_rebuild_flushes_all_tables(tmp_path):
    db = _fresh_db(tmp_path)
    conn = _get_conn(db)
    _p(conn, "aaa", "Alice Liddell")
    _i(conn, "aaa", "email", "alice@x.com")
    _i(conn, "aaa", "phone_e164", "+14155551234")
    _p(conn, "bbb", "Bob Builder")
    _i(conn, "bbb", "email", "bob@x.com")
    conn.commit()

    assert count_persons(conn) == 2
    assert count_identifiers(conn) >= 3

    result = CliRunner().invoke(cli, ["rebuild", "--yes", "--db", db])
    assert result.exit_code == 0
    assert count_persons(conn) == 0
    assert count_identifiers(conn) == 0


@pytest.mark.unit
def test_rebuild_aborts_without_confirmation(tmp_path):
    db = _fresh_db(tmp_path)
    conn = _get_conn(db)
    _p(conn, "aaa", "Alice Liddell")
    _i(conn, "aaa", "email", "alice@x.com")
    conn.commit()

    result = CliRunner().invoke(cli, ["rebuild", "--db", db], input="no\n")
    assert result.exit_code == 0
    assert "Aborted" in result.output
    assert count_persons(conn) == 1
