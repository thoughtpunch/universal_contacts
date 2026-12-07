"""A display name shaped like an account id is not that account (review finding 6).

A person whose preferred name equals an incoming Slack UID used to join the hard-match set on
that name alone, and could absorb whoever the UID really arrived with. A name carries no
provider namespace or account key, so it now only raises a review question.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from universal_contacts import storage
from universal_contacts.engine import PeopleEngine
from universal_contacts.schemas.identity import IdentifierType, IdentityName
from universal_contacts.testing.factories import make_identifier, make_identity_signal

pytestmark = pytest.mark.unit

NOW = datetime(2026, 6, 30, 9, tzinfo=UTC)
NOW_S = NOW.isoformat()
E = IdentifierType.email
UID = IdentifierType.slack_uid
HANDLE = "U0SYNTH7Q2Z"


def _engine() -> PeopleEngine:
    engine = PeopleEngine(db_path=":memory:", now=NOW)
    engine.initialize()
    return engine


def _signal(name: str | None, *idents: tuple[IdentifierType, str], source: str = "slack"):
    return make_identity_signal(
        [make_identifier(v, identifier_type=t, source=source, observed_at=NOW) for t, v in idents],
        display_name=IdentityName(value=name, source=source, confidence=0.9) if name else None,
        source=source,
        observed_at=NOW,
    )


def _candidates(engine: PeopleEngine) -> list[tuple[set[str], str, str]]:
    rows = engine._conn_or_raise().execute(
        "SELECT a_canonical_id, b_canonical_id, status, reasons FROM merge_candidates"
    )
    return [({str(a), str(b)}, str(status), str(reasons)) for a, b, status, reasons in rows]


def _named_like_the_handle(engine: PeopleEngine, email: str | None) -> str:
    person = "00000000-0000-4000-8000-0000000000f6"
    conn = engine._conn_or_raise()
    with conn:
        storage.create_person(conn, person, HANDLE, NOW_S)
        if email:
            storage.insert_identifier(conn, person, "email", email, email, "mail", NOW_S)
    return person


def test_a_person_named_like_a_uid_does_not_absorb_the_uids_real_holder() -> None:
    engine = _engine()
    named = _named_like_the_handle(engine, "tereli@quorvane.example")
    (other,) = engine.assert_identities(
        [_signal("Bexley Ormandine", (E, "bexley@ormandine.example"), source="mail")]
    )

    (resolved,) = engine.assert_identities(
        [_signal("Bexley Ormandine", (E, "bexley@ormandine.example"), (UID, HANDLE))]
    )

    conn = engine._conn_or_raise()
    assert resolved == other
    assert storage.is_live_person(conn, named) and storage.is_live_person(conn, str(other))
    assert conn.execute("SELECT COUNT(*) FROM merge_log").fetchone()[0] == 0
    assert str(engine.get_canonical_id_for_identifier(UID, HANDLE)) == str(other)
    assert str(engine.get_canonical_id_for_identifier(E, "tereli@quorvane.example")) == named
    [(pair, status, reasons)] = _candidates(engine)
    assert (pair, status) == ({named, str(other)}, "pending")
    assert '"opaque_name_stub"' in reasons and HANDLE not in reasons


def test_a_name_only_stub_goes_to_review_when_its_handle_arrives() -> None:
    engine = _engine()
    stub = _named_like_the_handle(engine, None)
    (resolved,) = engine.assert_identities([_signal("Tereli Quorvane", (UID, HANDLE))])
    assert str(resolved) != stub
    assert storage.is_live_person(engine._conn_or_raise(), stub)
    [(pair, status, _)] = _candidates(engine)
    assert (pair, status) == ({stub, str(resolved)}, "pending")


def test_a_vetoed_stub_pair_is_not_asked_again() -> None:
    engine = _engine()
    stub = _named_like_the_handle(engine, None)
    (holder,) = engine.assert_identities([_signal("Tereli Quorvane", (UID, HANDLE))])
    conn = engine._conn_or_raise()
    with conn:
        conn.execute("DELETE FROM merge_candidates")
        storage.veto_pair(conn, stub, str(holder), "different people", NOW_S)
    engine.assert_identities([_signal("Tereli Q.", (UID, HANDLE))])
    assert _candidates(engine) == []


def test_a_stub_that_holds_the_handle_itself_still_resolves_and_upgrades() -> None:
    engine = _engine()
    (held,) = engine.assert_identities([_signal(None, (UID, HANDLE))])
    (released,) = engine.assert_identities([_signal("Tereli Quorvane", (UID, HANDLE))])
    assert released == held
    person = storage.get_person(engine._conn_or_raise(), str(held))
    assert person is not None and person["preferred_name"] == "Tereli Quorvane"
    assert _candidates(engine) == []


def test_the_prior_holder_of_a_transferred_address_is_not_a_stub_of_it() -> None:
    engine = _engine()
    address = "desk@quorvane.example"
    (prior,) = engine.assert_identities([_signal(None, (E, address), source="mail")])
    (successor,) = engine.assert_identities(
        [_signal("Bexley Ormandine", (E, "bexley@ormandine.example"), source="mail")]
    )
    engine.record_identifier_transfer(
        E, address, str(successor), NOW.replace(hour=4), NOW, "owner", "role handed over"
    )
    later = make_identity_signal(
        [make_identifier(address, source="mail", observed_at=NOW.replace(hour=8))],
        source="mail",
        observed_at=NOW.replace(hour=8),
    )
    assert engine.assert_identities([later]) == [successor]
    assert prior != successor and _candidates(engine) == []
