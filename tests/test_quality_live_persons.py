"""``quality`` and ``dupes`` report on LIVE persons only.

A merged-away person (``is_active = 0``) or a forgotten person (``forgotten_at`` set) is not a
distinct person any more: surfacing it in a quality report or as half of a duplicate pair is a
false finding, and for a forgotten person it re-surfaces someone the owner asked to forget.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from datetime import UTC, datetime

import pytest
from click.testing import CliRunner

from universal_contacts import storage
from universal_contacts.cli import cli
from universal_contacts.engine import PeopleEngine

NOW = datetime(2024, 1, 15, 12, 0, 0, tzinfo=UTC)
NOW_ISO = NOW.isoformat()


def _db_with_dead_persons(tmp_path) -> str:
    db_path = str(tmp_path / "people.db")
    engine = PeopleEngine(db_path=db_path, now=NOW)
    engine.initialize()
    conn = engine._conn_or_raise()
    rows = [
        # (id, name, is_active, merged_into, forgotten_at)
        ("live-a", "Alice Example", 1, None, None),
        ("merged-a", "Alice Example", 0, "live-a", None),  # merged into live-a, same name
        ("forgot-1", "99", 1, None, NOW_ISO),  # forgotten, junk name
        ("merged-2", "bob@example.com", 0, "live-a", None),  # merged, email-as-name
    ]
    for cid, name, active, merged_into, forgotten in rows:
        conn.execute(
            "INSERT INTO persons (id, preferred_name, created_at, updated_at, is_active,"
            " merged_into_canonical_id, merged_at, forgotten_at, forgotten_reason,"
            " forgotten_scope) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                cid,
                name,
                NOW_ISO,
                NOW_ISO,
                active,
                merged_into,
                NOW_ISO if merged_into else None,
                forgotten,
                "owner_request" if forgotten else None,
                "person" if forgotten else None,
            ),
        )
    conn.commit()
    return db_path


DEAD = {"merged-a", "forgot-1", "merged-2"}


@pytest.mark.unit
def test_quality_excludes_merged_and_forgotten(tmp_path) -> None:
    db = _db_with_dead_persons(tmp_path)
    result = CliRunner().invoke(cli, ["quality", "--json", "--db", db])
    assert result.exit_code == 0, result.output
    reported = {row["canonical_id"] for row in json.loads(result.output)}
    assert reported.isdisjoint(DEAD), reported & DEAD
    assert "live-a" in reported  # live person is still reported (no email)


@pytest.mark.unit
def test_exact_name_dupes_ignore_merged_away_twin(tmp_path) -> None:
    db = _db_with_dead_persons(tmp_path)
    conn = sqlite3.connect(db)
    groups = storage.find_exact_name_dupes(conn)
    assert not any(DEAD & set(g["canonical_ids"]) for g in groups), groups


@pytest.mark.unit
def test_update_fts_failure_is_logged_not_swallowed(caplog) -> None:
    conn = sqlite3.connect(":memory:")  # no persons_fts table → sqlite3.Error on write
    with (
        caplog.at_level(logging.WARNING, logger="universal_contacts"),
        pytest.raises(sqlite3.OperationalError, match="persons_fts"),
    ):
        storage.update_fts(conn, "cid-1", "Name", "", fts_available=True)
    assert any(r.message == "fts_update_failed" for r in caplog.records), caplog.records
