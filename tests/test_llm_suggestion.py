"""Tests for N7: LLM merge-candidate suggestion (flag-gated) + the owner-confirmation bridge.

Proposals are scored by the probabilistic matcher before they may queue (so these pairs carry
an invented rare full name; a pair the evidence does not support is covered in
``test_matching_engine.py``). The merge-decision gate (``run_deep_dive``) and the human bridge (``get_pending_decision_items`` → confirm/reject) already ship; these tests prove N7
adds only a flag-gated candidate *source* + provenance, and never an LLM-decided merge.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest

from universal_contacts import storage
from universal_contacts.engine import PeopleEngine
from universal_contacts.llm_suggestion import ProposedPair, suggest_llm_candidates
from universal_contacts.resolution import run_deep_dive

NOW = datetime(2026, 5, 18, 12, 0, 0, tzinfo=UTC)
NOW_ISO = NOW.isoformat()

pytestmark = pytest.mark.unit


def _engine() -> PeopleEngine:
    engine = PeopleEngine(db_path=":memory:", now=NOW)
    engine.initialize()
    return engine


def _person(conn: object, name: str) -> str:
    cid = str(uuid.uuid4())
    conn.execute(  # type: ignore[union-attr]
        "INSERT INTO persons (id, preferred_name, is_owner, created_at, updated_at) "
        "VALUES (?, ?, 0, ?, ?)",
        (cid, name, NOW_ISO, NOW_ISO),
    )
    return cid


# ── flag-gated candidate generation ───────────────────────────────────────────


def test_config_flag_defaults_off() -> None:
    from universal_contacts.schemas.config import Config, IdentityConfig

    assert IdentityConfig().llm_candidate_suggestion_enabled is False
    assert Config().identity.llm_candidate_suggestion_enabled is False


def test_candidate_generation_off_by_default() -> None:
    engine = _engine()
    conn = engine._conn_or_raise()
    a, b = _person(conn, "Zorvan Quillabrook"), _person(conn, "Zorvan Quillabrook")
    called = {"n": 0}

    def _proposer(c: object) -> list[ProposedPair]:
        called["n"] += 1
        return [ProposedPair(a, b, 0.8, "same handle")]

    queued = suggest_llm_candidates(conn, NOW_ISO, enabled=False, proposer=_proposer)
    assert queued == []
    assert called["n"] == 0  # proposer not even invoked when the flag is off


def test_llm_proposed_pair_is_queued_gated_not_merged() -> None:
    engine = _engine()
    conn = engine._conn_or_raise()
    a, b = _person(conn, "Zorvan Quillabrook"), _person(conn, "Zorvan Quillabrook")

    def _proposer(c: object) -> list[ProposedPair]:
        return [ProposedPair(a, b, 0.82, "looks like the same person")]

    queued = suggest_llm_candidates(
        conn, NOW_ISO, enabled=True, proposer=_proposer, source_run_id="run-9"
    )
    assert len(queued) == 1
    # QUEUED only — both persons still exist (no auto-merge on the proposal)
    n_persons = conn.execute("SELECT COUNT(*) FROM persons").fetchone()[0]
    assert n_persons == 2
    cand = storage.get_merge_candidate(conn, queued[0])
    assert cand["status"] == "pending"


def test_suggestion_is_auditable() -> None:
    engine = _engine()
    conn = engine._conn_or_raise()
    a, b = _person(conn, "Zorvan Quillabrook"), _person(conn, "Zorvan Quillabrook")

    queued = suggest_llm_candidates(
        conn,
        NOW_ISO,
        enabled=True,
        source_run_id="run-7",
        proposer=lambda c: [ProposedPair(a, b, 0.8, "shared nickname 'Ali'")],
    )
    cand = storage.get_merge_candidate(conn, queued[0])
    import json

    reasons = json.loads(cand["reasons"]) if isinstance(cand["reasons"], str) else cand["reasons"]
    assert reasons["source"] == "llm"
    assert reasons["rationale"] == "shared nickname 'Ali'"
    assert reasons["source_run_id"] == "run-7"
    # rationale also recorded in the evidence_log (append_candidate_evidence)
    row = conn.execute(
        "SELECT evidence_log FROM merge_candidates WHERE id = ?", (queued[0],)
    ).fetchone()
    log = json.loads(row[0]) if row and row[0] else []
    assert any(e.get("source") == "llm" for e in log)


def test_duplicate_suggestion_is_idempotent() -> None:
    engine = _engine()
    conn = engine._conn_or_raise()
    a, b = _person(conn, "Zorvan Quillabrook"), _person(conn, "Zorvan Quillabrook")
    proposer = lambda c: [ProposedPair(a, b, 0.8, "same")]  # noqa: E731
    first = suggest_llm_candidates(conn, NOW_ISO, enabled=True, proposer=proposer)
    second = suggest_llm_candidates(conn, NOW_ISO, enabled=True, proposer=proposer)
    assert len(first) == 1 and second == []  # second is a no-op (pair already queued)
    n = conn.execute("SELECT COUNT(*) FROM merge_candidates").fetchone()[0]
    assert n == 1


# ── owner-confirmation bridge (existing, verified) ────────────────────────────


def test_queued_candidate_becomes_owner_question() -> None:
    from universal_contacts.schemas.decisions import DecisionType

    engine = _engine()
    conn = engine._conn_or_raise()
    a, b = _person(conn, "Zorvan Quillabrook"), _person(conn, "Zorvan Quillabrook")
    suggest_llm_candidates(
        conn, NOW_ISO, enabled=True, proposer=lambda c: [ProposedPair(a, b, 0.8, "r")]
    )
    conn.commit()
    items = engine.get_pending_decision_items()
    assert len(items) == 1
    assert items[0].decision_type == DecisionType.merge_candidate
    assert "confirm" in items[0].available_actions and "reject" in items[0].available_actions


def test_owner_reject_vetoes_without_merge() -> None:
    engine = _engine()
    conn = engine._conn_or_raise()
    a, b = _person(conn, "Zorvan Quillabrook"), _person(conn, "Zorvan Quillabrook")
    queued = suggest_llm_candidates(
        conn, NOW_ISO, enabled=True, proposer=lambda c: [ProposedPair(a, b, 0.8, "r")]
    )
    conn.commit()
    engine.reject_merge(queued[0])
    # both persons survive a reject; the candidate is no longer pending
    assert conn.execute("SELECT COUNT(*) FROM persons").fetchone()[0] == 2
    cand = storage.get_merge_candidate(conn, queued[0])
    assert cand["status"] == "rejected"


# ── the gate is unchanged: LLM suggests, never resolves ───────────────────────


def test_uncorroborated_llm_recommendation_does_not_merge() -> None:
    engine = _engine()
    conn = engine._conn_or_raise()
    # Two persons with NO shared contact ids and NO shared sphere → uncorroborated.
    a, b = _person(conn, "Zorvan Quillabrook"), _person(conn, "Zorvan Quillabrook")
    cand_id = str(uuid.uuid4())
    storage.insert_merge_candidate(conn, cand_id, a, b, 0.9, {"source": "llm"}, NOW_ISO)
    conn.commit()

    class _MergeReco:
        result = True  # the LLM recommends merging

    class _LLM:
        def available(self) -> bool:
            return True

    # A reader with no shared sphere → corroborated=False → the gate must NOT merge.
    class _Reader:
        def get_sphere(self, _cid: object) -> None:
            return None

        def share_thread(self, *_ids: object) -> bool:
            return False

    import universal_contacts.resolution as res

    orig = res.disambiguate_with_fm
    res.disambiguate_with_fm = lambda *args, **kw: _MergeReco()  # force a merge recommendation
    try:
        outcome = run_deep_dive(conn, cand_id, NOW_ISO, reader=_Reader(), llm=_LLM())
    finally:
        res.disambiguate_with_fm = orig
    assert outcome == "queued"  # uncorroborated → routed to the owner, NEVER auto-merged
    assert conn.execute("SELECT COUNT(*) FROM persons").fetchone()[0] == 2
