"""Batch name-inference pass + projection-guard tests (tasks 2.x, 4.2, 4.3)."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime

import pytest

from universal_contacts import name_batch, resolution, storage
from universal_contacts.engine import PeopleEngine
from universal_contacts.schemas.evidence import IdentitySignal
from universal_contacts.schemas.identity import (
    IdentifierType,
    IdentityName,
    IdentityNameKind,
    RawIdentifier,
)
from universal_contacts.schemas.name_inference import LLM_NAME_INFERENCE_SOURCE, NameCandidateInput
from universal_contacts.testing.mocks import FakeLLM

_NOW = datetime(2026, 7, 15, 12, 0, tzinfo=UTC)
_NOW_ISO = _NOW.isoformat()


def _engine() -> PeopleEngine:
    eng = PeopleEngine(db_path=":memory:", now=_NOW)
    eng.initialize()
    return eng


def _seed_name_poor(conn: sqlite3.Connection, pid: str, email: str) -> None:
    storage.create_person(conn, pid, email, _NOW_ISO)
    conn.execute(
        "INSERT INTO identifiers (canonical_id,identifier_type,value,normalized_value,source,"
        "observed_at,created_at,updated_at,ingested_at) VALUES (?,?,?,?,?,?,?,?,?)",
        (pid, "email", email, email, "gmail", _NOW_ISO, _NOW_ISO, _NOW_ISO, _NOW_ISO),
    )
    conn.commit()


def _array_llm(names: list[str | None]) -> FakeLLM:
    """A FakeLLM whose complete() returns a JSON array of candidate objects."""
    objs = [
        {"candidate_name": n, "confidence": 0.9, "rationale_code": "localpart"}
        if n is not None
        else {"candidate_name": None, "abstain_reason": "insufficient_evidence"}
        for n in names
    ]
    return FakeLLM(text=json.dumps(objs))


@pytest.mark.unit
def test_batch_emits_candidates_without_canonical_mutation() -> None:
    eng = _engine()
    conn = eng._conn_or_raise()
    for i in range(3):
        _seed_name_poor(conn, f"p{i}", f"user{i}@acme.com")
        item = storage.select_name_poor_candidates(conn, limit=10, canonical_ids=[f"p{i}"])[0]
        storage.enqueue_name_candidate(
            conn,
            f"p{i}",
            item.evidence_ids,
            item.fingerprint,
            _NOW_ISO,
            source=LLM_NAME_INFERENCE_SOURCE,
        )
    conn.commit()
    summary = eng.infer_name_candidates(_array_llm(["Alice Ex", "Bob Ex", None]), _NOW)
    assert summary.candidates == 2
    assert summary.abstained == 1
    assert summary.pending == 2
    # Candidate-only: canonical preferred_name is untouched by the LLM pass.
    for i in range(3):
        assert storage.get_person(conn, f"p{i}")["preferred_name"] == f"user{i}@acme.com"


@pytest.mark.unit
def test_parse_failure_abstains_for_batch() -> None:
    eng = _engine()
    conn = eng._conn_or_raise()
    _seed_name_poor(conn, "p0", "user0@acme.com")
    item = storage.select_name_poor_candidates(conn, limit=10, canonical_ids=["p0"])[0]
    storage.enqueue_name_candidate(
        conn, "p0", item.evidence_ids, item.fingerprint, _NOW_ISO, source=LLM_NAME_INFERENCE_SOURCE
    )
    conn.commit()
    summary = eng.infer_name_candidates(FakeLLM(text="not json at all"), _NOW)
    assert summary.parse_failed == 1
    assert summary.candidates == 0
    # Work held (row stays queued), nothing fabricated.
    assert storage.count_name_candidates_by_status(conn) == {"queued": 1}


@pytest.mark.unit
def test_llm_unavailable_leaves_work_pending() -> None:
    eng = _engine()
    conn = eng._conn_or_raise()
    _seed_name_poor(conn, "p0", "user0@acme.com")
    summary = eng.infer_name_candidates(None, _NOW)
    assert summary.llm_unavailable is True
    assert summary.pending == summary.scanned == 1
    assert summary.candidates == 0


@pytest.mark.unit
def test_unchanged_candidates_skipped_no_llm_call() -> None:
    eng = _engine()
    conn = eng._conn_or_raise()
    _seed_name_poor(conn, "p0", "user0@acme.com")
    llm = _array_llm(["Alice Ex"])
    first = eng.infer_name_candidates(llm, _NOW)
    assert first.candidates == 1
    calls_after_first = len(llm.calls)
    second = eng.infer_name_candidates(llm, _NOW)
    assert second.skipped_unchanged == 1
    assert second.scanned == 0
    assert len(llm.calls) == calls_after_first, "no LLM call for skipped items"


@pytest.mark.unit
def test_dry_run_is_aggregate_only_and_persists_nothing() -> None:
    eng = _engine()
    conn = eng._conn_or_raise()
    _seed_name_poor(conn, "p0", "user0@acme.com")
    summary = eng.infer_name_candidates(_array_llm(["Alice Ex"]), _NOW, dry_run=True)
    assert summary.dry_run is True
    assert summary.scanned == 1
    assert summary.candidates == 1
    # No queue/candidate rows persisted in dry-run.
    assert storage.count_name_candidates_by_status(conn) == {}


@pytest.mark.unit
def test_build_item_prompt_omits_raw_context() -> None:
    item = NameCandidateInput(
        canonical_id="p0",
        identifier_type="email",
        identifier_value="bob@acme.com",
        source="gmail",
        first_observed_at=_NOW,
        evidence_ids=["msg-1"],
        display_variants=["B. Ex"],
        fingerprint="fp",
    )
    prompt = name_batch.build_item_prompt(item)
    assert "bob" in prompt  # local-part feature is allowed
    assert "bob@acme.com" not in prompt  # full raw email is not embedded


# ── Projection guard (task 4.2 / 4.3) ────────────────────────────────────────


def _llm_name_signal(name: str) -> IdentitySignal:
    return IdentitySignal(
        identifiers=[
            RawIdentifier(
                identifier_type=IdentifierType.email,
                value="bob@acme.com",
                source="gmail",
                observed_at=_NOW,
            )
        ],
        co_occurrence_context="llm name candidate",
        display_name=IdentityName(
            value=name,
            source=LLM_NAME_INFERENCE_SOURCE,
            confidence=0.95,
            kind=IdentityNameKind.candidate,
        ),
        source=LLM_NAME_INFERENCE_SOURCE,
        observed_at=_NOW,
    )


@pytest.mark.unit
def test_repeated_llm_candidate_does_not_promote() -> None:
    eng = _engine()
    conn = eng._conn_or_raise()
    _seed_name_poor(conn, "p0", "bob@acme.com")
    for _ in range(3):
        with conn:
            resolution._record_name_variant(conn, "p0", _llm_name_signal("Bob Example"), _NOW_ISO)
    # Never promoted by repeated LLM observation.
    assert storage.get_person(conn, "p0")["preferred_name"] == "bob@acme.com"
    # And the LLM source did not pollute the name_variants count store.
    assert storage.get_name_variants(conn, "p0") == []


@pytest.mark.unit
def test_corroborated_non_llm_name_can_promote() -> None:
    eng = _engine()
    conn = eng._conn_or_raise()
    _seed_name_poor(conn, "p0", "bob@acme.com")
    signature_signal = IdentitySignal(
        identifiers=[
            RawIdentifier(
                identifier_type=IdentifierType.email,
                value="bob@acme.com",
                source="gmail",
                observed_at=_NOW,
            )
        ],
        co_occurrence_context="email signature",
        display_name=IdentityName(
            value="Bob Example",
            source="mail_signature",
            confidence=0.9,
            kind=IdentityNameKind.display_name,
        ),
        source="gmail",
        observed_at=_NOW,
    )
    with conn:
        resolution._record_name_variant(conn, "p0", signature_signal, _NOW_ISO)
    # A non-LLM real name upgrades the identifier-shaped (opaque) preferred_name.
    assert storage.get_person(conn, "p0")["preferred_name"] == "Bob Example"
