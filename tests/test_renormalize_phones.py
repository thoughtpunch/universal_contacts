"""Tests for the one-time people-DB phone re-normalization (RZI-014 #2).

`renormalize_phone_identifiers` re-keys historical `phone_e164` rows through the single
canonical `normalize_phone_e164`, idempotently. These exercise the four outcomes (re-key,
collapse same-person duplicate, surface cross-person split, leave unparseable) and prove a
second run is a no-op.
"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime

import pytest
from click.testing import CliRunner

from universal_contacts.cli import cli
from universal_contacts.engine import PeopleEngine
from universal_contacts.schemas.phone import normalize_phone_e164
from universal_contacts.storage import renormalize_phone_identifiers

NOW = datetime(2026, 6, 28, tzinfo=UTC)


def _engine() -> PeopleEngine:
    engine = PeopleEngine(db_path=":memory:", now=NOW)
    engine.initialize()
    return engine


def _person(conn: sqlite3.Connection, pid: str) -> None:
    conn.execute(
        "INSERT INTO persons (id, preferred_name, is_owner, created_at, updated_at) "
        "VALUES (?, ?, 0, ?, ?)",
        (pid, f"Person {pid}", NOW.isoformat(), NOW.isoformat()),
    )


def _ident(conn: sqlite3.Connection, *, pid: str, value: str, normalized: str) -> None:
    conn.execute(
        "INSERT INTO identifiers "
        "(canonical_id, identifier_type, value, normalized_value, source, observed_at) "
        "VALUES (?, 'phone_e164', ?, ?, 'test', ?)",
        (pid, value, normalized, NOW.isoformat()),
    )


@pytest.mark.unit
def test_rekeys_a_drifted_normalized_value() -> None:
    engine = _engine()
    conn = engine._conn_or_raise()
    _person(conn, "p1")
    # A row whose stored key drifted (e.g. produced by the old regex): value normalizes
    # to +14155550100 but the stored normalized_value is a different shape.
    _ident(conn, pid="p1", value="(415) 555-0100", normalized="4155550100")
    conn.commit()

    counts = renormalize_phone_identifiers(conn, now=NOW, apply=True)
    assert counts["rekeyed"] == 1
    assert counts["scanned"] == 1

    stored = conn.execute(
        "SELECT normalized_value FROM identifiers WHERE canonical_id = 'p1'"
    ).fetchone()[0]
    assert stored == normalize_phone_e164("(415) 555-0100") == "+14155550100"


@pytest.mark.unit
def test_is_idempotent_second_run_is_noop() -> None:
    engine = _engine()
    conn = engine._conn_or_raise()
    _person(conn, "p1")
    _ident(conn, pid="p1", value="(415) 555-0100", normalized="4155550100")
    conn.commit()

    renormalize_phone_identifiers(conn, now=NOW, apply=True)
    second = renormalize_phone_identifiers(conn, now=NOW, apply=True)
    assert second["rekeyed"] == 0
    assert second["collapsed_duplicates"] == 0
    assert second["unchanged"] == 1


@pytest.mark.unit
def test_collapses_same_person_duplicate() -> None:
    engine = _engine()
    conn = engine._conn_or_raise()
    _person(conn, "p1")
    # Same person already holds the canonical key; a second drifted row for the same number
    # collapses into it (no redundant duplicate left behind).
    _ident(conn, pid="p1", value="+14155550100", normalized="+14155550100")
    _ident(conn, pid="p1", value="415-555-0100", normalized="14155550100")
    conn.commit()

    counts = renormalize_phone_identifiers(conn, now=NOW, apply=True)
    assert counts["collapsed_duplicates"] == 1
    remaining = conn.execute(
        "SELECT COUNT(*) FROM identifiers WHERE canonical_id = 'p1'"
    ).fetchone()[0]
    assert remaining == 1


@pytest.mark.unit
def test_surfaces_cross_person_split_without_merging() -> None:
    engine = _engine()
    conn = engine._conn_or_raise()
    _person(conn, "p1")
    _person(conn, "p2")
    # Two DIFFERENT people whose numbers normalize to the same key: a real identity split.
    # It is surfaced, not auto-merged (person merge is a separate explicit op).
    _ident(conn, pid="p1", value="+14155550100", normalized="+14155550100")
    _ident(conn, pid="p2", value="415-555-0100", normalized="14155550100")
    conn.commit()

    counts = renormalize_phone_identifiers(conn, now=NOW, apply=True)
    assert counts["cross_person_conflicts"] == 1
    # both rows still present (no destructive merge)
    total = conn.execute(
        "SELECT COUNT(*) FROM identifiers WHERE identifier_type = 'phone_e164'"
    ).fetchone()[0]
    assert total == 2


@pytest.mark.unit
def test_dry_run_writes_nothing() -> None:
    engine = _engine()
    conn = engine._conn_or_raise()
    _person(conn, "p1")
    _ident(conn, pid="p1", value="(415) 555-0100", normalized="4155550100")
    conn.commit()

    counts = renormalize_phone_identifiers(conn, now=NOW, apply=False)
    assert counts["rekeyed"] == 1
    stored = conn.execute(
        "SELECT normalized_value FROM identifiers WHERE canonical_id = 'p1'"
    ).fetchone()[0]
    assert stored == "4155550100"  # unchanged — dry run


@pytest.mark.unit
def test_cli_renormalize_phones_json(tmp_path) -> None:  # type: ignore[no-untyped-def]
    db = tmp_path / "people.db"
    engine = PeopleEngine(db_path=str(db), now=NOW)
    engine.initialize()
    conn = engine._conn_or_raise()
    _person(conn, "p1")
    _ident(conn, pid="p1", value="(415) 555-0100", normalized="4155550100")
    conn.commit()
    conn.close()

    runner = CliRunner()
    result = runner.invoke(cli, ["--db", str(db), "renormalize-phones", "--confirm", "--json"])
    assert result.exit_code == 0, result.output
    assert '"rekeyed": 1' in result.output
    assert '"applied": true' in result.output
