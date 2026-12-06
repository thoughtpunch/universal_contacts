"""Behavioural coverage for ``merge.py`` guard paths (removals, releases, split/accept/reject)."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

import pytest

from universal_contacts import merge, storage
from universal_contacts.engine import PeopleEngine
from universal_contacts.errors import (
    InvalidCandidateStateError,
    InvalidSplitError,
    PersonNotFoundError,
)
from universal_contacts.normalization import normalize
from universal_contacts.schemas.evidence import IdentitySignal
from universal_contacts.schemas.identity import ForgetScope, IdentifierType, RawIdentifier
from universal_contacts.schemas.ids import CanonicalID
from universal_contacts.testing.factories import make_identifier, make_identity_signal

pytestmark = pytest.mark.unit

NOW = datetime(2026, 8, 26, 12, 0, 0, tzinfo=UTC)
LATER = datetime(2026, 9, 1, 12, 0, 0, tzinfo=UTC)


def _engine(now: datetime = NOW) -> PeopleEngine:
    engine = PeopleEngine(db_path=":memory:", now=now)
    engine.initialize()
    return engine


def _ident(value: str, itype: IdentifierType = IdentifierType.email) -> RawIdentifier:
    return make_identifier(value, identifier_type=itype, source="apple_contacts", observed_at=NOW)


def _signal(*idents: RawIdentifier) -> IdentitySignal:
    return make_identity_signal(
        list(idents), source="apple_contacts", co_occurrence_context="card", observed_at=NOW
    )


def _pairs(*idents: RawIdentifier) -> list[tuple[RawIdentifier, str]]:
    return [(i, normalize(i)) for i in idents]


def _identifier_values(engine: PeopleEngine, person_id: str) -> list[tuple[str, str | None]]:
    conn = engine._conn_or_raise()
    rows = conn.execute(
        "SELECT normalized_value, valid_until FROM identifiers WHERE canonical_id = ? "
        "ORDER BY normalized_value",
        (person_id,),
    ).fetchall()
    return [(str(r[0]), r[1]) for r in rows]


def test_signal_carrying_only_removed_identifiers_is_a_no_op() -> None:
    engine = _engine()
    kept, gone = _ident("vesna@north.example"), _ident("vesna@old.example")
    [person] = engine.assert_identities([_signal(kept, gone)])
    pid = str(person.value)
    [row] = [r for r in engine.list_identifier_rows(pid) if r["value"] == gone.value]
    engine.remove_identifier(pid, row["id"], "never hers", source="owner")
    conn = engine._conn_or_raise()
    before_updated = storage.get_person(conn, pid)["updated_at"]

    merge.add_identifiers_from_signal(conn, pid, _signal(gone), _pairs(gone), "2030-01-01T00:00:00")

    assert [v for v, _ in _identifier_values(engine, pid)] == [kept.value]
    # Nothing was written: the person was not even touched.
    assert storage.get_person(conn, pid)["updated_at"] == before_updated


def test_replay_of_released_identifier_restores_only_closed_tenure() -> None:
    engine = _engine()
    held, other = _ident("orsolya@past.example"), _ident("orsolya@now.example")
    [person] = engine.assert_identities([_signal(held)])
    pid = str(person.value)
    released = engine.record_identifier_release(IdentifierType.email, held.value, LATER, LATER)
    assert released == {"status": "released", "closed": 1}
    conn = engine._conn_or_raise()

    # Only the released value: closed tenure stays closed, nothing re-opens, early return.
    merge.add_identifiers_from_signal(conn, pid, _signal(held), _pairs(held), "2030-01-01")
    rows = _identifier_values(engine, pid)
    assert len(rows) == 1 and rows[0][0] == held.value and rows[0][1] is not None

    # Released + a fresh value: the fresh one is attached open, the released one stays closed.
    merge.add_identifiers_from_signal(
        conn, pid, _signal(held, other), _pairs(held, other), "2030-01-01"
    )
    rows = dict(_identifier_values(engine, pid))
    assert rows[other.value] is None
    assert rows[held.value] is not None


def test_replay_reconstructs_missing_closed_tenure() -> None:
    engine = _engine()
    held = _ident("teodor@past.example")
    [person] = engine.assert_identities([_signal(held)])
    pid = str(person.value)
    engine.record_identifier_release(IdentifierType.email, held.value, LATER, LATER)
    conn = engine._conn_or_raise()
    # Simulate a projection rebuild: the identifier rows are gone, the correction stands.
    conn.execute("DELETE FROM identifiers WHERE canonical_id = ?", (pid,))

    merge.add_identifiers_from_signal(conn, pid, _signal(held), _pairs(held), "2030-01-01")

    rows = _identifier_values(engine, pid)
    assert len(rows) == 1 and rows[0][1] is not None, "closed tenure must be reconstructed closed"


def _card_person(engine: PeopleEngine, *contact_ids: str) -> str:
    idents = [_ident(c, IdentifierType.apple_contact_id) for c in contact_ids]
    [person] = engine.assert_identities([_signal(*idents)])
    return str(person.value)


def test_split_rejects_unknown_person() -> None:
    engine = _engine()
    with pytest.raises(PersonNotFoundError):
        engine.split_person("00000000-0000-4000-8000-000000000000", ["cn-x"])


def test_split_rejects_forgotten_person() -> None:
    engine = _engine()
    pid = _card_person(engine, "cn-a", "cn-b")
    engine.forget_person(
        _cid(pid),
        reason=None,
        scope=ForgetScope.whole_person,
        now=NOW,
    )
    with pytest.raises(PersonNotFoundError, match="active person"):
        engine.split_person(pid, ["cn-a"])


def _cid(pid: str) -> CanonicalID:
    return CanonicalID(value=UUID(pid))


def test_split_rejects_owner() -> None:
    engine = _engine()
    pid = _card_person(engine, "cn-a", "cn-b")
    engine.set_owner(_cid(pid))
    with pytest.raises(InvalidSplitError, match="owner"):
        engine.split_person(pid, ["cn-a"])


def test_split_rejects_contact_ids_not_on_person() -> None:
    engine = _engine()
    pid = _card_person(engine, "cn-a", "cn-b")
    with pytest.raises(InvalidSplitError, match="contact IDs on this person"):
        engine.split_person(pid, ["cn-zzz"])


def _queue_pair(engine: PeopleEngine) -> tuple[str, str, str]:
    a = _card_person(engine, "cn-a1")
    b = _card_person(engine, "cn-b1")
    conn = engine._conn_or_raise()
    with conn:
        assert merge.queue_merge_candidate(conn, a, b, 0.7, {"why": "test"}, NOW.isoformat())
    [cand] = engine.get_pending_candidates()
    return str(cand["id"]), a, b


def test_accept_merge_refuses_pair_with_source_record_veto() -> None:
    engine = _engine()
    cand_id, a, b = _queue_pair(engine)
    conn = engine._conn_or_raise()
    # A contact-card-level veto (merge_veto) leaves the candidate open but forbids the merge.
    with conn:
        storage.insert_veto_pair(conn, "cn-a1", "cn-b1", NOW.isoformat(), "distinct cards")
    assert storage.get_merge_candidate(conn, cand_id)["status"] == "pending"
    with pytest.raises(InvalidCandidateStateError, match="owner veto"):
        engine.accept_merge(cand_id)
    assert storage.is_live_person(conn, a) and storage.is_live_person(conn, b)


def test_reject_merge_refuses_already_decided_candidate() -> None:
    engine = _engine()
    cand_id, _a, _b = _queue_pair(engine)
    engine.reject_merge(cand_id)
    with pytest.raises(InvalidCandidateStateError, match="status=rejected"):
        engine.reject_merge(cand_id)


def test_reject_merge_refuses_stale_pair() -> None:
    engine = _engine()
    cand_id, a, _b = _queue_pair(engine)
    engine.forget_person(_cid(a), reason=None, scope=ForgetScope.whole_person, now=NOW)
    conn = engine._conn_or_raise()
    # Forgetting may supersede the question; force it open to exercise the liveness guard.
    with conn:
        conn.execute("UPDATE merge_candidates SET status = 'pending' WHERE id = ?", (cand_id,))
    with pytest.raises(InvalidCandidateStateError, match="no longer"):
        engine.reject_merge(cand_id)
    assert storage.get_merge_candidate(conn, cand_id)["status"] == "pending"
