"""Unit tests for PeopleEngine.get_pending_decision_items — section 3."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest

from universal_contacts import storage
from universal_contacts.engine import PeopleEngine

NOW = datetime(2026, 5, 18, 12, 0, 0, tzinfo=UTC)
NOW_ISO = NOW.isoformat()


def _make_engine() -> PeopleEngine:
    engine = PeopleEngine(db_path=":memory:", now=NOW)
    engine.initialize()
    return engine


def _insert_person(conn: object, name: str) -> str:
    cid = str(uuid.uuid4())
    conn.execute(  # type: ignore[union-attr]
        "INSERT INTO persons (id, preferred_name, is_owner, created_at, updated_at) "
        "VALUES (?, ?, 0, ?, ?)",
        (cid, name, NOW_ISO, NOW_ISO),
    )
    return cid


@pytest.mark.unit
def test_queued_merge_candidate_returns_decision_item() -> None:
    """Queued merge candidate → DecisionItem with correct type, engine, source_id."""
    from universal_contacts.schemas.decisions import DecisionType

    engine = _make_engine()
    conn = engine._conn_or_raise()

    cid_a = _insert_person(conn, "Alice Example")
    cid_b = _insert_person(conn, "Alice E. Example")
    cand_id = str(uuid.uuid4())
    storage.insert_merge_candidate(conn, cand_id, cid_a, cid_b, 0.88, {"email": True}, NOW_ISO)
    conn.commit()

    items = engine.get_pending_decision_items()

    assert len(items) == 1
    item = items[0]
    assert item.decision_type == DecisionType.merge_candidate
    assert item.source_engine == "universal-contacts"
    assert item.source_id == cand_id
    assert "Alice" in item.subject_description


@pytest.mark.unit
def test_rejected_merge_candidate_not_returned() -> None:
    """Rejected merge candidate (status='rejected') is excluded from decision items."""
    engine = _make_engine()
    conn = engine._conn_or_raise()

    cid_a = _insert_person(conn, "Bob Example")
    cid_b = _insert_person(conn, "Bob E. Example")
    cand_id = str(uuid.uuid4())
    storage.insert_merge_candidate(conn, cand_id, cid_a, cid_b, 0.90, {}, NOW_ISO)
    # Mark as rejected
    conn.execute("UPDATE merge_candidates SET status = 'rejected' WHERE id = ?", (cand_id,))
    conn.commit()

    items = engine.get_pending_decision_items()

    assert len(items) == 0


@pytest.mark.unit
@pytest.mark.parametrize("how", ["merged_away", "forgotten"])
def test_pending_pair_with_dead_side_is_not_askable(how: str) -> None:
    """A pair whose person was merged away / forgotten elsewhere is retired at the source — the
    queue, the count, and the drain all agree it is no longer a question."""
    engine = _make_engine()
    conn = engine._conn_or_raise()

    cid_a = _insert_person(conn, "Carol Example")
    cid_b = _insert_person(conn, "Carol Example")
    other = _insert_person(conn, "Somebody Else")
    cand = str(uuid.uuid4())
    storage.insert_merge_candidate(conn, cand, cid_a, cid_b, 0.99, {}, NOW_ISO)
    conn.commit()
    assert len(engine.get_pending_decision_items()) == 1

    if how == "merged_away":
        storage.soft_delete_person(conn, cid_b, other, NOW_ISO)
    else:
        storage.set_person_forgotten(
            conn, cid_b, forgotten_at=NOW_ISO, reason=None, scope="person", now=NOW_ISO
        )
    conn.commit()

    assert engine.get_pending_decision_items() == []
    assert storage.count_pending_candidates(conn) == 0
    status = conn.execute("SELECT status FROM merge_candidates WHERE id = ?", (cand,)).fetchone()
    assert status[0] == "superseded"


@pytest.mark.unit
def test_accepting_a_merge_retires_the_losers_other_open_questions() -> None:
    """Merging A+B must close every other open question naming the absorbed person — left open,
    it rendered a dead record in review and crashed the next accept (IndexError on winner lookup).
    """
    engine = _make_engine()
    conn = engine._conn_or_raise()
    a = _insert_person(conn, "Dana Example")
    b = _insert_person(conn, "Dana Example")
    c = _insert_person(conn, "Dana Example")
    ab, bc = str(uuid.uuid4()), str(uuid.uuid4())
    storage.insert_merge_candidate(conn, ab, a, b, 0.99, {}, NOW_ISO)
    storage.insert_merge_candidate(conn, bc, b, c, 0.98, {}, NOW_ISO)
    conn.commit()

    # Same created_at → the earlier row (a) wins; b is absorbed.
    assert str(engine.accept_merge(ab).value) == a

    statuses = dict(conn.execute("SELECT id, status FROM merge_candidates").fetchall())
    assert statuses == {ab: "accepted", bc: "superseded"}
    assert engine.get_pending_decision_items() == []


@pytest.mark.unit
def test_accepting_a_pair_whose_person_is_gone_fails_typed_not_indexerror() -> None:
    from universal_contacts.errors import InvalidCandidateStateError

    engine = _make_engine()
    conn = engine._conn_or_raise()
    a = _insert_person(conn, "Eve Example")
    b = _insert_person(conn, "Eve Example")
    cand = str(uuid.uuid4())
    storage.insert_merge_candidate(conn, cand, a, b, 0.99, {}, NOW_ISO)
    conn.execute("DELETE FROM persons WHERE id = ?", (b,))
    conn.commit()

    with pytest.raises(InvalidCandidateStateError) as exc:
        engine.accept_merge(cand)
    assert exc.value.details["user_action"]
    with pytest.raises(InvalidCandidateStateError):
        engine.reject_merge(cand)


@pytest.mark.unit
def test_repair_retires_dead_open_questions_and_is_idempotent() -> None:
    engine = _make_engine()
    conn = engine._conn_or_raise()
    a = _insert_person(conn, "Finn Example")
    b = _insert_person(conn, "Finn Example")
    live_a = _insert_person(conn, "Gale Example")
    live_b = _insert_person(conn, "Gale Example")
    dead, live = str(uuid.uuid4()), str(uuid.uuid4())
    storage.insert_merge_candidate(conn, dead, a, b, 0.9, {}, NOW_ISO)
    storage.insert_merge_candidate(conn, live, live_a, live_b, 0.9, {}, NOW_ISO)
    conn.execute("DELETE FROM persons WHERE id = ?", (b,))
    conn.commit()

    assert storage.supersede_dead_candidates(conn) == 1
    assert storage.supersede_dead_candidates(conn) == 0
    statuses = dict(conn.execute("SELECT id, status FROM merge_candidates").fetchall())
    assert statuses == {dead: "superseded", live: "pending"}


@pytest.mark.unit
def test_forgetting_a_person_retires_their_open_questions() -> None:
    engine = _make_engine()
    conn = engine._conn_or_raise()
    a = _insert_person(conn, "Hal Example")
    b = _insert_person(conn, "Hal Example")
    cand = str(uuid.uuid4())
    storage.insert_merge_candidate(conn, cand, a, b, 0.9, {}, NOW_ISO)
    storage.set_person_forgotten(
        conn, b, forgotten_at=NOW_ISO, reason=None, scope="person", now=NOW_ISO
    )
    conn.commit()
    status = conn.execute("SELECT status FROM merge_candidates WHERE id = ?", (cand,)).fetchone()
    assert status[0] == "superseded"
