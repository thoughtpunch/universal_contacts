"""No-PII guarantee (task 5.4): the batch pass logs/returns aggregates only.

Runtime logs, the returned summary, and dry-run output MUST NOT contain raw emails, message
bodies, signature text, or prompt bodies — only aggregate counts and opaque keys.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from datetime import UTC, datetime

import pytest

from universal_contacts import storage
from universal_contacts.engine import PeopleEngine
from universal_contacts.schemas.name_inference import LLM_NAME_INFERENCE_SOURCE
from universal_contacts.testing.mocks import FakeLLM

pytestmark = pytest.mark.unit

_NOW = datetime(2026, 7, 15, 12, 0, tzinfo=UTC)
_NOW_ISO = _NOW.isoformat()
_RAW_EMAIL = "bob.smith@secret-corp.com"
_CANDIDATE = "Bob Smith"


def _seed(eng: PeopleEngine) -> None:
    conn: sqlite3.Connection = eng._conn_or_raise()
    storage.create_person(conn, "p0", _RAW_EMAIL, _NOW_ISO)
    conn.execute(
        "INSERT INTO identifiers (canonical_id,identifier_type,value,normalized_value,source,"
        "observed_at,created_at,updated_at,ingested_at) VALUES (?,?,?,?,?,?,?,?,?)",
        ("p0", "email", _RAW_EMAIL, _RAW_EMAIL, "gmail", _NOW_ISO, _NOW_ISO, _NOW_ISO, _NOW_ISO),
    )
    item = storage.select_name_poor_candidates(conn, limit=1, canonical_ids=["p0"])[0]
    storage.enqueue_name_candidate(
        conn,
        "p0",
        item.evidence_ids,
        item.fingerprint,
        _NOW_ISO,
        source=LLM_NAME_INFERENCE_SOURCE,
    )
    conn.commit()


def test_pass_logs_carry_no_raw_email_or_candidate_name(caplog: pytest.LogCaptureFixture) -> None:
    eng = PeopleEngine(db_path=":memory:", now=_NOW)
    eng.initialize()
    _seed(eng)
    llm = FakeLLM(text=json.dumps([{"candidate_name": _CANDIDATE, "confidence": 0.9}]))
    with caplog.at_level(logging.INFO, logger="universal_contacts.name_batch"):
        summary = eng.infer_name_candidates(llm, _NOW)
    assert summary.candidates == 1
    blob = "\n".join(
        r.getMessage() + json.dumps(getattr(r, "__dict__", {}), default=str) for r in caplog.records
    )
    assert _RAW_EMAIL not in blob
    assert "secret-corp" not in blob
    assert _CANDIDATE not in blob


def test_summary_is_aggregate_only() -> None:
    eng = PeopleEngine(db_path=":memory:", now=_NOW)
    eng.initialize()
    _seed(eng)
    llm = FakeLLM(text=json.dumps([{"candidate_name": _CANDIDATE, "confidence": 0.9}]))
    summary = eng.infer_name_candidates(llm, _NOW)
    dumped = summary.model_dump()
    # Only integer counts + two booleans — no names/emails/free-text fields.
    assert all(isinstance(v, (int, bool)) for v in dumped.values())
    serialized = json.dumps(dumped)
    assert _RAW_EMAIL not in serialized
    assert _CANDIDATE not in serialized
