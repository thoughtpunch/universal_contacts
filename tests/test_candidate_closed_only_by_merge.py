"""A review candidate is closed as ``merged`` only by an actual merge (review finding 16).

Re-importing one person with a soft value the other also carries used to mark their pending
candidate ``merged`` while both stayed live and no merge event existed.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from universal_contacts import storage
from universal_contacts.engine import PeopleEngine
from universal_contacts.schemas.identity import IdentifierType, IdentityName
from universal_contacts.testing.factories import make_identifier, make_identity_signal

pytestmark = pytest.mark.unit

NOW = datetime(2026, 6, 16, 9, tzinfo=UTC)
NOW_S = NOW.isoformat()
E = IdentifierType.email
ORG = IdentifierType.org
A = "00000000-0000-4000-8000-0000000000a1"
B = "00000000-0000-4000-8000-0000000000b1"
C = "00000000-0000-4000-8000-0000000000c1"


def _engine(db_path: str = ":memory:") -> PeopleEngine:
    engine = PeopleEngine(db_path=db_path, now=NOW)
    engine.initialize()
    return engine


def _signal(name: str, *idents: tuple[IdentifierType, str]):
    return make_identity_signal(
        [make_identifier(v, identifier_type=t, source="mail", observed_at=NOW) for t, v in idents],
        display_name=IdentityName(value=name, source="mail", confidence=0.9),
        source="mail",
        observed_at=NOW,
    )


def _status(conn, a: str, b: str) -> str:
    return str(
        conn.execute(
            "SELECT status FROM merge_candidates WHERE canonical_pair_key = ?",
            (storage.canonical_pair_key(a, b),),
        ).fetchone()[0]
    )


def test_a_shared_soft_value_does_not_close_a_pending_candidate() -> None:
    engine = _engine()
    (a,) = engine.assert_identities([_signal("Tereli Quorvane", (E, "tereli@quorvane.example"))])
    (b,) = engine.assert_identities(
        [_signal("Tereli Quorvanne", (E, "t.q@ormandine.example"), (ORG, "Quorbex Labs"))]
    )
    conn = engine._conn_or_raise()
    with conn:
        conn.execute("DELETE FROM merge_candidates")
        storage.insert_merge_candidate(conn, "cand-1", str(a), str(b), 0.7, {"name": 0.7}, NOW_S)

    (again,) = engine.assert_identities(
        [_signal("Tereli Quorvane", (E, "tereli@quorvane.example"), (ORG, "Quorbex Labs"))]
    )

    assert again == a
    assert _status(conn, str(a), str(b)) == "pending"
    assert storage.is_live_person(conn, str(a)) and storage.is_live_person(conn, str(b))
    assert conn.execute("SELECT COUNT(*) FROM merge_log").fetchone()[0] == 0
    evidence = conn.execute("SELECT evidence_log FROM merge_candidates").fetchone()[0]
    assert "hard_key_confirm" not in str(evidence)


def test_a_real_merge_still_closes_the_exact_pair() -> None:
    engine = _engine()
    (a,) = engine.assert_identities([_signal("Tereli Quorvane", (E, "tereli@quorvane.example"))])
    (b,) = engine.assert_identities([_signal("Tereli Quorvanne", (E, "t.q@ormandine.example"))])
    conn = engine._conn_or_raise()
    with conn:
        conn.execute("DELETE FROM merge_candidates")
        storage.insert_merge_candidate(conn, "cand-1", str(a), str(b), 0.7, {"name": 0.7}, NOW_S)
    engine.accept_merge("cand-1")
    assert _status(conn, str(a), str(b)) == "accepted"
    assert conn.execute("SELECT COUNT(*) FROM merge_log").fetchone()[0] == 1


def test_legacy_merged_rows_without_a_merge_return_to_review(tmp_path: Path) -> None:
    db = str(tmp_path / "people.db")
    engine = _engine(db)
    conn = engine._conn_or_raise()
    with conn:
        for person, name in ((A, "Tereli Quorvane"), (B, "Tereli Quorvanne"), (C, "Bexley Orm")):
            storage.create_person(conn, person, name, NOW_S)
        storage.insert_merge_candidate(conn, "falsely-closed", A, B, 1.0, {"name": 0.7}, NOW_S)
        storage.insert_merge_candidate(conn, "vetoed", A, C, 1.0, {"name": 0.7}, NOW_S)
        storage.insert_merge_candidate(conn, "open", B, C, 0.6, {"name": 0.6}, NOW_S)
        storage.veto_pair(conn, A, C, "different people", NOW_S)
        conn.execute("UPDATE merge_candidates SET status = 'merged' WHERE id <> 'open'")

    restarted = _engine(db)
    conn = restarted._conn_or_raise()
    assert _status(conn, A, B) == "pending"
    assert _status(conn, A, C) == "merged"  # the owner already decided this pair
    assert _status(conn, B, C) == "pending"
    with conn:
        assert storage.reopen_unbacked_merged_candidates(conn) == 0  # idempotent


def test_a_candidate_closed_by_a_real_merge_is_left_alone(tmp_path: Path) -> None:
    db = str(tmp_path / "people.db")
    engine = _engine(db)
    (a,) = engine.assert_identities([_signal("Tereli Quorvane", (E, "tereli@quorvane.example"))])
    (b,) = engine.assert_identities([_signal("Tereli Quorvanne", (E, "t.q@ormandine.example"))])
    conn = engine._conn_or_raise()
    with conn:
        conn.execute("DELETE FROM merge_candidates")
        storage.insert_merge_candidate(conn, "cand-1", str(a), str(b), 0.7, {"name": 0.7}, NOW_S)
    engine.accept_merge("cand-1")
    with conn:
        conn.execute("UPDATE merge_candidates SET status = 'merged'")
    restarted = _engine(db)
    assert _status(restarted._conn_or_raise(), str(a), str(b)) == "merged"
