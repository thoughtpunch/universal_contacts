"""Branch coverage for the batch name-inference pass: prompt shape, validation, dry-run abstain."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime

import pytest

from universal_contacts import name_batch, storage
from universal_contacts.engine import PeopleEngine
from universal_contacts.schemas.name_inference import NameCandidateInput
from universal_contacts.testing.mocks import FakeLLM

_NOW = datetime(2026, 7, 15, 12, 0, tzinfo=UTC)
_NOW_ISO = _NOW.isoformat()

pytestmark = pytest.mark.unit


def _conn() -> sqlite3.Connection:
    eng = PeopleEngine(db_path=":memory:", now=_NOW)
    eng.initialize()
    return eng._conn_or_raise()


def _seed_name_poor(conn: sqlite3.Connection, pid: str, email: str) -> None:
    storage.create_person(conn, pid, email, _NOW_ISO)
    conn.execute(
        "INSERT INTO identifiers (canonical_id,identifier_type,value,normalized_value,source,"
        "observed_at,created_at,updated_at,ingested_at) VALUES (?,?,?,?,?,?,?,?,?)",
        (pid, "email", email, email, "gmail", _NOW_ISO, _NOW_ISO, _NOW_ISO, _NOW_ISO),
    )
    conn.commit()


def test_item_prompt_includes_signature_lines_and_truncated_snippets() -> None:
    item = NameCandidateInput(
        canonical_id="p0",
        identifier_type="email",
        identifier_value="qorvane@orvane.example",
        source="gmail",
        first_observed_at=_NOW,
        evidence_ids=["qorvane@orvane.example"],
        fingerprint="fp",
        signature_name_lines=["Quill Orvane", "Q. Orvane", "QO", "Quill", "dropped"],
        summary_snippets=["x" * 200, "second", "third", "dropped"],
    )
    prompt = name_batch.build_item_prompt(item)
    assert "email_local_part: qorvane" in prompt
    assert "email_domain_class: org" in prompt
    assert "signature_name_lines: Quill Orvane; Q. Orvane; QO; Quill" in prompt
    assert "dropped" not in prompt
    assert "summary_snippets: " + "x" * 120 + "; second; third" in prompt


@pytest.mark.parametrize(
    "name",
    [
        "Q",  # too short
        "Q" * 81,  # too long
        "12345",  # no letters
        "Quill qorvane@orvane.example",  # contains an email
        "+1 Quill",  # phone-shaped
    ],
)
def test_invalid_candidate_names_are_rejected(name: str) -> None:
    assert name_batch._is_valid_candidate_name(name) is False


def test_valid_candidate_name_is_accepted() -> None:
    assert name_batch._is_valid_candidate_name("Quill Orvane") is True


def test_dry_run_abstain_persists_nothing() -> None:
    conn = _conn()
    _seed_name_poor(conn, "p0", "qorvane@orvane.example")
    llm = FakeLLM(text=json.dumps([{"candidate_name": "Q", "confidence": 0.9}]))
    summary = name_batch.run_name_inference_pass(conn, llm, _NOW_ISO, dry_run=True)
    assert summary.dry_run is True
    assert summary.scanned == 1
    assert summary.abstained == 1
    assert summary.candidates == 0
    assert storage.count_name_candidates_by_status(conn) == {}
