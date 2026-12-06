"""Selector + queue-store tests for the name-candidate batch pass (task 1.3)."""

from __future__ import annotations

import sqlite3

import pytest

from universal_contacts import storage
from universal_contacts.schemas.name_inference import LLM_NAME_INFERENCE_SOURCE

_NOW = "2026-07-15T12:00:00+00:00"


def _conn() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    storage.create_tables(conn)
    return conn


def _person(
    conn: sqlite3.Connection,
    pid: str,
    name: str,
    email: str,
    *,
    owner: bool = False,
    observed: str = _NOW,
) -> None:
    storage.create_person(conn, pid, name, _NOW)
    if owner:
        conn.execute("UPDATE persons SET is_owner=1 WHERE id=?", (pid,))
    conn.execute(
        "INSERT INTO identifiers (canonical_id,identifier_type,value,normalized_value,source,"
        "observed_at,created_at,updated_at,ingested_at) VALUES (?,?,?,?,?,?,?,?,?)",
        (pid, "email", email, email, "gmail", observed, _NOW, _NOW, _NOW),
    )
    conn.commit()


@pytest.mark.unit
def test_selector_excludes_owner_and_display_named() -> None:
    conn = _conn()
    _person(conn, "owner", "Owner", "owner@example.com", owner=True)
    _person(conn, "named", "Alice Example", "alice@example.com")
    _person(conn, "poor", "bob@example.com", "bob@example.com")
    items = storage.select_name_poor_candidates(conn, limit=200)
    ids = [i.canonical_id for i in items]
    assert ids == ["poor"]
    assert items[0].identifier_type == "email"
    assert items[0].canonical_id


@pytest.mark.unit
def test_selector_stable_across_runs() -> None:
    conn = _conn()
    _person(conn, "poor-a", "a@example.com", "a@example.com", observed="2026-07-10T00:00:00+00:00")
    _person(conn, "poor-b", "b@example.com", "b@example.com", observed="2026-07-11T00:00:00+00:00")
    first = storage.select_name_poor_candidates(conn, limit=200)
    second = storage.select_name_poor_candidates(conn, limit=200)
    assert [(i.canonical_id, i.fingerprint) for i in first] == [
        (i.canonical_id, i.fingerprint) for i in second
    ]
    # stable order by first-observed then id
    assert [i.canonical_id for i in first] == ["poor-a", "poor-b"]


@pytest.mark.unit
@pytest.mark.parametrize("limit", [100, 200, 500])
def test_selector_honors_batch_limits(limit: int) -> None:
    conn = _conn()
    for n in range(600):
        _person(conn, f"p{n:04d}", f"user{n}@example.com", f"user{n}@example.com")
    items = storage.select_name_poor_candidates(conn, limit=limit)
    assert len(items) == limit


@pytest.mark.unit
def test_enqueue_is_idempotent_by_fingerprint() -> None:
    conn = _conn()
    _person(conn, "poor", "bob@example.com", "bob@example.com")
    item = storage.select_name_poor_candidates(conn, limit=10)[0]
    cid = storage.enqueue_name_candidate(
        conn, "poor", item.evidence_ids, item.fingerprint, _NOW, source=LLM_NAME_INFERENCE_SOURCE
    )
    assert cid is not None
    dup = storage.enqueue_name_candidate(
        conn, "poor", item.evidence_ids, item.fingerprint, _NOW, source=LLM_NAME_INFERENCE_SOURCE
    )
    assert dup is None
    assert storage.person_has_candidate_fingerprint(conn, "poor", item.fingerprint)
    assert len(storage.list_queued_name_candidates(conn, 100)) == 1


@pytest.mark.unit
def test_record_result_and_counts() -> None:
    conn = _conn()
    _person(conn, "poor", "bob@example.com", "bob@example.com")
    item = storage.select_name_poor_candidates(conn, limit=10)[0]
    cid = storage.enqueue_name_candidate(
        conn, "poor", item.evidence_ids, item.fingerprint, _NOW, source=LLM_NAME_INFERENCE_SOURCE
    )
    assert cid
    storage.record_name_candidate_result(
        conn,
        cid,
        status="pending",
        now=_NOW,
        candidate_name="Bob Example",
        confidence=0.8,
        rationale_code="signature",
        run_id="run-1",
    )
    assert storage.count_name_candidates_by_status(conn) == {"pending": 1}
    rows = storage.list_name_candidates(conn, status="pending", canonical_id="poor")
    assert rows[0]["candidate_name"] == "Bob Example"
    assert rows[0]["confidence"] == pytest.approx(0.8)
    storage.mark_name_candidate_status(conn, cid, "accepted", _NOW)
    assert storage.count_name_candidates_by_status(conn) == {"accepted": 1}
