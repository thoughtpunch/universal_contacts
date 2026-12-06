"""Behavioural coverage for the time-sliced identifier-ownership seams in ``storage.py``.

Transfers, boundary corrections, closed-tenure restore and the post-rebuild replay of recorded
transfers/releases — exercised against an in-memory store with synthetic people only.
"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime

import pytest

from universal_contacts import storage
from universal_contacts.engine import PeopleEngine
from universal_contacts.schemas.errors import ResolutionError
from universal_contacts.schemas.identifier_ownership import OWNERSHIP_EPOCH

pytestmark = pytest.mark.unit

NOW = datetime(2026, 8, 26, 12, 0, 0, tzinfo=UTC)
NOW_S = NOW.isoformat()
JUNE_S = datetime(2026, 6, 1, tzinfo=UTC).isoformat()
JULY_S = datetime(2026, 7, 1, tzinfo=UTC).isoformat()

A = "00000000-0000-4000-8000-0000000000a1"
B = "00000000-0000-4000-8000-0000000000b2"
C = "00000000-0000-4000-8000-0000000000c3"
PHONE = "+15550100177"
ADDR = "handover@quill.example"


def _conn() -> sqlite3.Connection:
    engine = PeopleEngine(db_path=":memory:", now=NOW)
    engine.initialize()
    conn = engine._conn_or_raise()
    for pid, name in ((A, "Orlantha Brevik"), (B, "Teodor Quill"), (C, "Ysolde Marrow")):
        storage.create_person(conn, pid, name, NOW_S)
    return conn


def _transfer(conn: sqlite3.Connection, itype: str, value: str, to: str, at: str) -> dict:
    return storage.record_identifier_transfer(
        conn, itype, value, value, to, at, NOW_S, "owner", "test transfer"
    )


def _rows(conn: sqlite3.Connection, value: str) -> list[tuple]:
    return conn.execute(
        "SELECT canonical_id, identifier_type, valid_from, valid_until FROM identifiers "
        "WHERE normalized_value = ? ORDER BY valid_from, identifier_type",
        (value,),
    ).fetchall()


def test_non_email_transfer_closes_the_prior_phone_holder() -> None:
    conn = _conn()
    storage.insert_identifier(conn, A, "phone_e164", PHONE, PHONE, "test", NOW_S)
    result = _transfer(conn, "phone_e164", PHONE, B, JULY_S)
    assert result == {"status": "transferred", "closed": 1, "opened": 1}
    assert _rows(conn, PHONE) == [
        (A, "phone_e164", OWNERSHIP_EPOCH, JULY_S),
        (B, "phone_e164", JULY_S, None),
    ]


def test_transfer_refuses_a_value_split_across_two_open_holders() -> None:
    conn = _conn()
    # A legacy cross-family split: one address open under two people (different types).
    for pid, itype in ((A, "email"), (B, "calendar_email")):
        conn.execute(
            "INSERT INTO identifiers (canonical_id, identifier_type, value, normalized_value, "
            "source, observed_at) VALUES (?, ?, ?, ?, 'test', ?)",
            (pid, itype, ADDR, ADDR, NOW_S),
        )
    with pytest.raises(ResolutionError, match="more than one person"):
        _transfer(conn, "email", ADDR, C, JULY_S)


def test_declaring_the_start_of_an_epoch_open_tenure_bounds_it() -> None:
    conn = _conn()
    storage.insert_identifier(conn, A, "email", ADDR, ADDR, "test", NOW_S)
    storage.insert_identifier(conn, A, "calendar_email", ADDR, ADDR, "test", NOW_S)
    result = _transfer(conn, "email", ADDR, A, JULY_S)
    assert result == {"status": "bounded", "closed": 0, "opened": 1}
    assert {r[2] for r in _rows(conn, ADDR)} == {JULY_S}
    audit = conn.execute(
        "SELECT old_value, new_value FROM corrections WHERE correction_type = 'identifier_transfer'"
    ).fetchall()
    assert audit == [(OWNERSHIP_EPOCH, JULY_S)]


def test_correcting_a_boundary_without_a_prior_interval_is_refused() -> None:
    conn = _conn()
    assert _transfer(conn, "phone_e164", PHONE, A, JULY_S)["status"] == "opened"
    with pytest.raises(ResolutionError, match="no adjoining prior interval"):
        _transfer(conn, "phone_e164", PHONE, A, JUNE_S)
    assert _rows(conn, PHONE) == [(A, "phone_e164", JULY_S, None)]


def test_transfer_before_the_current_holders_start_is_refused() -> None:
    conn = _conn()
    _transfer(conn, "phone_e164", PHONE, A, JULY_S)
    with pytest.raises(ResolutionError, match="precedes the current holder"):
        _transfer(conn, "phone_e164", PHONE, B, JUNE_S)
    with pytest.raises(ResolutionError, match="precedes the current holder"):
        _transfer(conn, "phone_e164", PHONE, B, JULY_S)


def test_restore_of_an_empty_tenure_writes_nothing() -> None:
    conn = _conn()
    storage.restore_closed_tenure(
        conn, A, "phone_e164", PHONE, PHONE, "test", NOW_S, valid_until=OWNERSHIP_EPOCH
    )
    assert _rows(conn, PHONE) == []
    storage.restore_closed_tenure(
        conn, A, "phone_e164", PHONE, PHONE, "test", NOW_S, valid_until=JULY_S
    )
    assert _rows(conn, PHONE) == [(A, "phone_e164", OWNERSHIP_EPOCH, JULY_S)]


def test_replay_reapplies_releases_and_transfers_and_skips_unreplayable_rows() -> None:
    conn = _conn()
    w = storage.write_correction
    storage.insert_identifier(conn, A, "email", ADDR, ADDR, "test", NOW_S)
    storage.insert_identifier(conn, A, "calendar_email", ADDR, ADDR, "test", NOW_S)
    storage.insert_identifier(conn, B, "slack_uid", "UQ7", "UQ7", "test", NOW_S)
    # Unreplayable audit rows.
    w(conn, "identifier_transfer", A, "r", "owner", NOW_S)  # no field
    w(conn, "identifier_transfer", A, "r", "owner", NOW_S, field="phone_e164", new_value=JULY_S)
    w(conn, "identifier_release", A, "r", "owner", NOW_S, field="email", new_value=JULY_S)
    w(conn, "identifier_transfer", A, "r", "owner", NOW_S, field="phone_e164:", new_value=JULY_S)
    # Replayable: an email-family release, a typed release, and a transfer.
    w(
        conn,
        "identifier_release",
        A,
        "r",
        "owner",
        NOW_S,
        field="email",
        old_value=ADDR,
        new_value=JULY_S,
    )
    w(
        conn,
        "identifier_release",
        B,
        "r",
        "owner",
        NOW_S,
        field="slack_uid",
        old_value="UQ7",
        new_value=JUNE_S,
    )
    w(
        conn,
        "identifier_transfer",
        C,
        "r",
        "owner",
        NOW_S,
        field=f"phone_e164:{PHONE}",
        new_value=JULY_S,
    )

    assert storage.reapply_identifier_transfers(conn, NOW_S) == 3
    assert {r[3] for r in _rows(conn, ADDR)} == {JULY_S}
    assert _rows(conn, "UQ7") == [(B, "slack_uid", OWNERSHIP_EPOCH, JUNE_S)]
    assert _rows(conn, PHONE) == [(C, "phone_e164", JULY_S, None)]
    # Converged state: a second replay is a chain of no-ops on the intervals.
    before = conn.execute("SELECT * FROM identifiers ORDER BY seq").fetchall()
    storage.reapply_identifier_transfers(conn, NOW_S)
    after = conn.execute("SELECT seq, canonical_id, valid_from, valid_until FROM identifiers")
    assert len(after.fetchall()) == len(before)
