"""Unit tests for review-queue, merge, and reject CLI commands (tasks 3.4-3.6)."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest
from click.testing import CliRunner

from universal_contacts import storage
from universal_contacts.cli import cli
from universal_contacts.engine import PeopleEngine

_NOW = datetime(2024, 6, 1, 12, 0, 0, tzinfo=UTC)


def _engine(tmp_path: Path) -> PeopleEngine:
    engine = PeopleEngine(db_path=str(tmp_path / "people.db"), now=_NOW)
    engine.initialize()
    return engine


def _db_flag(tmp_path: Path) -> str:
    return str(tmp_path / "people.db")


# ── Task 3.4 — review-queue shows pending candidates ─────────────────────


@pytest.mark.unit
def test_review_queue_shows_pending_candidates(tmp_path: Path) -> None:
    """review-queue output contains pending candidates: id, score, evidence_count, days_pending."""
    engine = _engine(tmp_path)
    conn = engine._conn_or_raise()
    _now_str = _NOW.isoformat()

    id_a = str(uuid4())
    id_b = str(uuid4())
    storage.create_person(conn, id_a, "Alice Smith", _now_str)
    storage.create_person(conn, id_b, "Alicia Smith", _now_str)
    cand_id = str(uuid4())
    storage.insert_merge_candidate(conn, cand_id, id_a, id_b, 0.72, {"name": 0.72}, _now_str)
    conn.commit()

    runner = CliRunner()
    # --db must come after command name so it reaches the command's own --db option
    result = runner.invoke(cli, ["review-queue", "--db", _db_flag(tmp_path), "--type", "merge"])
    assert result.exit_code == 0, result.output
    assert cand_id in result.output


@pytest.mark.unit
def test_review_queue_json_output(tmp_path: Path) -> None:
    """review-queue --json returns list with queue, id, score, evidence_count fields."""
    engine = _engine(tmp_path)
    conn = engine._conn_or_raise()
    _now_str = _NOW.isoformat()

    id_a = str(uuid4())
    id_b = str(uuid4())
    storage.create_person(conn, id_a, "Bob Jones", _now_str)
    storage.create_person(conn, id_b, "Bobby Jones", _now_str)
    cand_id = str(uuid4())
    storage.insert_merge_candidate(conn, cand_id, id_a, id_b, 0.75, {}, _now_str)
    conn.commit()

    runner = CliRunner()
    result = runner.invoke(
        cli, ["review-queue", "--db", _db_flag(tmp_path), "--type", "merge", "--json"]
    )
    assert result.exit_code == 0, result.output
    rows = json.loads(result.output)
    assert isinstance(rows, list)
    assert len(rows) == 1
    row = rows[0]
    assert row["queue"] == "merge"
    assert row["id"] == cand_id
    assert "score" in row
    assert "evidence_count" in row
    assert "days_pending" in row


@pytest.mark.unit
def test_review_queue_empty(tmp_path: Path) -> None:
    """review-queue with no candidates shows 'No items pending review'."""
    _engine(tmp_path)
    runner = CliRunner()
    result = runner.invoke(cli, ["review-queue", "--db", _db_flag(tmp_path)])
    assert result.exit_code == 0, result.output
    assert "No items" in result.output


# ── Task 3.5 — merge subcommand merges the pair ───────────────────────────


@pytest.mark.unit
def test_merge_subcommand_json_output(tmp_path: Path) -> None:
    """merge <candidate_id> --json returns status='merged' and winner_canonical_id."""
    engine = _engine(tmp_path)
    conn = engine._conn_or_raise()
    _now_str = _NOW.isoformat()

    id_a = str(uuid4())
    id_b = str(uuid4())
    storage.create_person(conn, id_a, "Dave A", _now_str)
    storage.create_person(conn, id_b, "David B", _now_str)
    storage.insert_identifier(
        conn, id_a, "email", "dave@example.com", "dave@example.com", "test", _now_str
    )
    storage.insert_identifier(
        conn, id_b, "email", "david@example.com", "david@example.com", "test", _now_str
    )
    cand_id = str(uuid4())
    storage.insert_merge_candidate(conn, cand_id, id_a, id_b, 0.75, {}, _now_str)
    conn.commit()

    runner = CliRunner()
    result = runner.invoke(cli, ["merge", "--db", _db_flag(tmp_path), cand_id, "--yes", "--json"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert data["status"] == "merged"
    assert "winner_canonical_id" in data


@pytest.mark.unit
def test_merge_subcommand_updates_status(tmp_path: Path) -> None:
    """merge <candidate_id> merges the pair (winner canonical survives)."""
    engine = _engine(tmp_path)
    conn = engine._conn_or_raise()
    _now_str = _NOW.isoformat()

    id_a = str(uuid4())
    id_b = str(uuid4())
    storage.create_person(conn, id_a, "Eve A", _now_str)
    storage.create_person(conn, id_b, "Eve B", _now_str)
    storage.insert_identifier(
        conn, id_a, "email", "evea@example.com", "evea@example.com", "test", _now_str
    )
    storage.insert_identifier(
        conn, id_b, "email", "eveb@example.com", "eveb@example.com", "test", _now_str
    )
    cand_id = str(uuid4())
    storage.insert_merge_candidate(conn, cand_id, id_a, id_b, 0.75, {}, _now_str)
    conn.commit()

    runner = CliRunner()
    result = runner.invoke(cli, ["merge", "--db", _db_flag(tmp_path), cand_id, "--yes"])
    assert result.exit_code == 0, result.output
    assert "Merged" in result.output or "merged" in result.output.lower()


# ── Task 3.6 — reject subcommand inserts veto_pairs row ──────────────────


@pytest.mark.unit
def test_reject_subcommand_inserts_veto_pairs_row(tmp_path: Path) -> None:
    """reject <candidate_id> inserts a row into veto_pairs (canonical-level veto)."""
    engine = _engine(tmp_path)
    conn = engine._conn_or_raise()
    _now_str = _NOW.isoformat()

    id_a = str(uuid4())
    id_b = str(uuid4())
    storage.create_person(conn, id_a, "Frank Smith", _now_str)
    storage.create_person(conn, id_b, "Franklin Smith", _now_str)
    cand_id = str(uuid4())
    storage.insert_merge_candidate(conn, cand_id, id_a, id_b, 0.70, {}, _now_str)
    conn.commit()

    runner = CliRunner()
    result = runner.invoke(cli, ["reject", "--db", _db_flag(tmp_path), cand_id])
    assert result.exit_code == 0, result.output

    # veto_pairs row must be present (canonical-level veto — tested via same engine conn)
    assert storage.is_pair_vetoed(conn, id_a, id_b)

    # Candidate status updated
    cand = storage.get_merge_candidate(conn, cand_id)
    assert cand is not None
    assert cand["status"] == "rejected"


@pytest.mark.unit
def test_reject_subcommand_json(tmp_path: Path) -> None:
    """reject <candidate_id> --json returns status='rejected'."""
    engine = _engine(tmp_path)
    conn = engine._conn_or_raise()
    _now_str = _NOW.isoformat()

    id_a = str(uuid4())
    id_b = str(uuid4())
    storage.create_person(conn, id_a, "Grace", _now_str)
    storage.create_person(conn, id_b, "Gracie", _now_str)
    cand_id = str(uuid4())
    storage.insert_merge_candidate(conn, cand_id, id_a, id_b, 0.68, {}, _now_str)
    conn.commit()

    runner = CliRunner()
    result = runner.invoke(cli, ["reject", "--db", _db_flag(tmp_path), cand_id, "--json"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert data["status"] == "rejected"
    assert data["candidate_id"] == cand_id
