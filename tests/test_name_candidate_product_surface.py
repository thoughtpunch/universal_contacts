"""Product-surface guarantee (task 5.3): person labels come from canonical read models.

Today / briefing / obligation / relationship views render ``PersonResolver.get_person().
preferred_name`` (query.py display_name / counterparty_name). A pending LLM candidate is NOT
that canonical name; an owner-accepted candidate becomes it after the correction. This proves the
product surface renders promoted canonical names and never an unpromoted candidate as fact.
"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest

from universal_contacts import storage
from universal_contacts.engine import PeopleEngine
from universal_contacts.schemas.ids import CanonicalID
from universal_contacts.schemas.name_inference import LLM_NAME_INFERENCE_SOURCE

pytestmark = pytest.mark.unit

_NOW = datetime(2026, 7, 15, 12, 0, tzinfo=UTC)
_NOW_ISO = _NOW.isoformat()


def _seed(eng: PeopleEngine) -> tuple[str, str]:
    conn: sqlite3.Connection = eng._conn_or_raise()
    pid = str(uuid4())
    storage.create_person(conn, pid, "bob@acme.com", _NOW_ISO)
    conn.execute(
        "INSERT INTO identifiers (canonical_id,identifier_type,value,normalized_value,source,"
        "observed_at,created_at,updated_at,ingested_at) VALUES (?,?,?,?,?,?,?,?,?)",
        (
            pid,
            "email",
            "bob@acme.com",
            "bob@acme.com",
            "gmail",
            _NOW_ISO,
            _NOW_ISO,
            _NOW_ISO,
            _NOW_ISO,
        ),
    )
    cid = storage.enqueue_name_candidate(
        conn, pid, ["bob@acme.com"], "fp-1", _NOW_ISO, source=LLM_NAME_INFERENCE_SOURCE
    )
    storage.record_name_candidate_result(
        conn,
        str(cid),
        status="pending",
        now=_NOW_ISO,
        candidate_name="Bob Example",
        confidence=0.85,
    )
    conn.commit()
    return pid, str(cid)


def test_pending_candidate_is_not_the_canonical_product_label() -> None:
    eng = PeopleEngine(db_path=":memory:", now=_NOW)
    eng.initialize()
    pid, _cid = _seed(eng)
    summary = eng.get_person(CanonicalID(value=UUID(pid)))
    assert summary is not None
    # The product surface renders this canonical label — NOT the pending candidate.
    assert summary.preferred_name == "bob@acme.com"
    assert summary.preferred_name != "Bob Example"


def test_accepted_candidate_becomes_the_canonical_product_label() -> None:
    eng = PeopleEngine(db_path=":memory:", now=_NOW)
    eng.initialize()
    pid, cid = _seed(eng)
    eng.accept_name_candidate(cid, "Bob Example")
    summary = eng.get_person(CanonicalID(value=UUID(pid)))
    assert summary is not None
    # After owner acceptance, the product surface refreshes to the promoted canonical name.
    assert summary.preferred_name == "Bob Example"
