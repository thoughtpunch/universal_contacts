"""Re-scoring pending legacy candidates: dry run, apply, and the CLI command.

All names are invented; mailboxes use reserved example domains.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from click.testing import CliRunner

from universal_contacts import matching, storage
from universal_contacts.cli import cli
from universal_contacts.engine import PeopleEngine
from universal_contacts.schemas.evidence import IdentitySignal
from universal_contacts.schemas.identity import IdentifierType as T
from universal_contacts.schemas.identity import IdentityName, RawIdentifier
from universal_contacts.schemas.ids import CanonicalID

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)
NOW_S = NOW.isoformat()

LEGACY_NAME = {"source": "deterministic_name_collision", "match_type": "phonetic"}


def _person(engine: PeopleEngine, name: str, email: str) -> str:
    signal = IdentitySignal(
        identifiers=[
            RawIdentifier(identifier_type=T.email, value=email, source="test", observed_at=NOW)
        ],
        co_occurrence_context="rescore test",
        display_name=IdentityName(value=name, source="test", confidence=0.9),
        source="test",
        observed_at=NOW,
    )
    return str(engine.assert_identities([signal])[0].value)


def _seed(db_path: str) -> tuple[PeopleEngine, dict[str, str]]:
    """A store whose queue holds what the old scorers queued, plus one current candidate.

    relatives / first_name: legacy, the current model would not queue them.
    rare: legacy, still worth review. policy_*: policy exceptions. current: already current.
    """
    engine = PeopleEngine(db_path=db_path, now=NOW)
    engine.initialize()
    conn = engine._conn_or_raise()
    people = {
        "zorvan": _person(engine, "Zorvan Quillabrook", "zorvan@example.com"),
        "maren": _person(engine, "Maren Quillabrook", "maren@example.org"),
        "tobin_a": _person(engine, "Tobin", "tobin1@example.com"),
        "tobin_b": _person(engine, "Tobin Elowen", "tobin2@example.org"),
        "rare_a": _person(engine, "Lioren Vantrask", "lioren1@example.com"),
        "rare_b": _person(engine, "Lioren Vantrask", "lioren2@example.org"),
        "now_a": _person(engine, "Ysolde Brannick", "ysolde1@example.com"),
        "now_b": _person(engine, "Ysolde Brannick", "ysolde2@example.org"),
        "card_a": _person(engine, "Corwin Aldermere", "corwin@example.com"),
        "card_b": _person(engine, "Hester Pellam", "hester@example.org"),
        "stamp": _person(engine, "Edda Marrow", "edda@example.com"),
    }
    assert len(engine.get_pending_candidates()) == 2  # rare + now, both by the current model
    candidates: dict[str, str] = {}
    with conn:
        conn.execute(
            "DELETE FROM merge_candidates WHERE canonical_pair_key = ?",
            (storage.canonical_pair_key(people["rare_a"], people["rare_b"]),),
        )
        for key, a, b, score, reasons in [
            ("relatives", "zorvan", "maren", 0.71, LEGACY_NAME),
            ("first_name", "tobin_a", "tobin_b", 0.66, LEGACY_NAME),
            ("rare", "rare_a", "rare_b", 0.61, LEGACY_NAME),
            ("policy_hard", "card_a", "card_b", 0.9, {"source": "ambiguous_hard_link"}),
            ("policy_owner", "stamp", "card_a", 0.9, {"owner_stamp_blocked": True}),
        ]:
            candidates[key] = str(uuid4())
            assert storage.insert_merge_candidate(
                conn, candidates[key], people[a], people[b], score, reasons, NOW_S
            )
    return engine, candidates


def _row(engine: PeopleEngine, candidate_id: str) -> dict[str, Any]:
    row = (
        engine._conn_or_raise()
        .execute(
            "SELECT status, score, reasons, evidence_log FROM merge_candidates WHERE id = ?",
            (candidate_id,),
        )
        .fetchone()
    )
    return {
        "status": row[0],
        "score": row[1],
        "reasons": json.loads(row[2]),
        "evidence_log": json.loads(row[3]) if row[3] else [],
    }


EXPECTED_COUNTS = {
    "pending": 6,
    "skipped_current": 1,
    "skipped_policy": 2,
    "legacy": 3,
    "kept": 1,
    "retired": 2,
}


def test_dry_run_reports_and_writes_nothing() -> None:
    engine, candidates = _seed(":memory:")
    before = {key: _row(engine, cid) for key, cid in candidates.items()}

    summary = engine.rescore_merge_candidates()

    assert summary["applied"] is False
    assert {key: summary[key] for key in EXPECTED_COUNTS} == EXPECTED_COUNTS
    assert summary["retired_by_name_level"] == {
        "surname_agree_given_conflict": 1,
        "given_only": 1,
    }
    assert summary["model_version"] == matching.MODEL_VERSION
    assert summary["review_threshold"] == matching.REVIEW_THRESHOLD
    assert {key: _row(engine, cid) for key, cid in candidates.items()} == before


def test_apply_retires_weak_legacy_candidates_and_keeps_history() -> None:
    engine, candidates = _seed(":memory:")

    summary = engine.rescore_merge_candidates(apply=True)

    assert summary["applied"] is True
    assert {key: summary[key] for key in EXPECTED_COUNTS} == EXPECTED_COUNTS
    for key in ("relatives", "first_name"):
        row = _row(engine, candidates[key])
        assert row["status"] == "superseded"
        # The row is retired, not rewritten: legacy score and reasons stay as they were.
        assert row["reasons"] == LEGACY_NAME
        [entry] = row["evidence_log"]
        assert entry["kind"] == "fs_rescore"
        assert entry["outcome"] == "superseded_below_review_threshold"
        assert entry["posterior"] < matching.REVIEW_THRESHOLD
        assert entry["model_version"] == matching.MODEL_VERSION

    kept = _row(engine, candidates["rare"])
    assert kept["status"] == "pending"
    assert kept["score"] == kept["reasons"]["posterior"] >= matching.REVIEW_THRESHOLD
    assert kept["reasons"]["model_version"] == matching.MODEL_VERSION
    assert kept["reasons"]["producer"] == "rescore"
    assert kept["reasons"]["legacy_score"] == 0.61
    assert kept["reasons"]["legacy_reasons"] == LEGACY_NAME

    for key in ("policy_hard", "policy_owner"):
        assert _row(engine, candidates[key])["status"] == "pending"
        assert "model_version" not in _row(engine, candidates[key])["reasons"]

    # Running it again finds nothing left to do.
    again = engine.rescore_merge_candidates(apply=True)
    assert again["legacy"] == 0 and again["retired"] == 0 and again["skipped_current"] == 2
    # A retired pair is not proposed again by the bulk pass.
    assert engine.generate_merge_candidates()["inserted"] == 0


def test_legacy_owner_lookalike_is_kept_whatever_its_score() -> None:
    engine = PeopleEngine(db_path=":memory:", now=NOW)
    engine.initialize()
    conn = engine._conn_or_raise()
    owner = _person(engine, "John Smith", "john@quillworks.example")
    other = _person(engine, "John Smith", "j.smith@quillworks.example")
    engine.confirm_owner(CanonicalID(value=UUID(owner)), NOW)
    with conn:
        conn.execute("DELETE FROM merge_candidates")
        candidate_id = str(uuid4())
        storage.insert_merge_candidate(conn, candidate_id, other, owner, 0.6, LEGACY_NAME, NOW_S)

    summary = engine.rescore_merge_candidates(apply=True)

    assert summary["kept"] == 1 and summary["retired"] == 0
    assert _row(engine, candidate_id)["reasons"]["looks_like_owner"] is True


def test_cli_rescore_candidates_is_a_dry_run_unless_apply(tmp_path: Path) -> None:
    db = str(tmp_path / "people.db")
    _engine, candidates = _seed(db)
    runner = CliRunner()

    dry = runner.invoke(cli, ["rescore-candidates", "--db", db])
    assert dry.exit_code == 0, dry.output
    assert "Would retire 2 of 3 legacy candidates" in dry.output
    assert "given_only: 1" in dry.output
    assert "Dry run — pass --yes to write." in dry.output
    assert "Tip: snapshot first with: sqlite3 " in dry.output

    as_json = runner.invoke(cli, ["rescore-candidates", "--db", db, "--json"])
    assert json.loads(as_json.output)["applied"] is False

    check = PeopleEngine(db_path=db, now=NOW)
    check.initialize()
    assert _row(check, candidates["relatives"])["status"] == "pending"

    applied = runner.invoke(cli, ["rescore-candidates", "--db", db, "--apply"])
    assert applied.exit_code == 0, applied.output
    assert "Retired 2 of 3 legacy candidates" in applied.output
    assert "Dry run" not in applied.output

    check = PeopleEngine(db_path=db, now=NOW)
    check.initialize()
    assert _row(check, candidates["relatives"])["status"] == "superseded"
    assert _row(check, candidates["rare"])["status"] == "pending"
