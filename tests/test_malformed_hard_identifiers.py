"""A malformed value is not a hard identifier (review finding 11).

``email="unknown"`` on two unrelated provider signals must not make them one person. Such a
value is held as evidence in the candidate log: it is never looked up, never attached, and a
legacy row that already stores one never answers a lookup.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime

import pytest

from universal_contacts import storage
from universal_contacts.engine import PeopleEngine
from universal_contacts.errors import PeopleError
from universal_contacts.normalization import is_usable_key
from universal_contacts.schemas.identity import IdentifierType, IdentityName
from universal_contacts.testing.factories import make_identifier, make_identity_signal

pytestmark = pytest.mark.unit

NOW = datetime(2026, 6, 9, 14, tzinfo=UTC)
E = IdentifierType.email
P = IdentifierType.phone_e164
PHONE = "+15550100142"


def _engine() -> PeopleEngine:
    engine = PeopleEngine(db_path=":memory:", now=NOW)
    engine.initialize()
    return engine


def _signal(name: str, *idents: tuple[IdentifierType, str], source: str = "mail"):
    return make_identity_signal(
        [make_identifier(v, identifier_type=t, source=source, observed_at=NOW) for t, v in idents],
        display_name=IdentityName(value=name, source=source, confidence=0.9),
        source=source,
        observed_at=NOW,
    )


def _stored_values(engine: PeopleEngine) -> set[str]:
    return {str(r[0]) for r in engine._conn_or_raise().execute("SELECT value FROM identifiers")}


@pytest.mark.parametrize(
    ("kind", "key", "usable"),
    [
        ("email", "tereli@quorvane.example", True),
        ("calendar_email", "t.q+x@mail.quorvane.example", True),
        ("email", "unknown", False),
        ("email", "tereli@", False),
        ("email", "@quorvane.example", False),
        ("email", "tereli@localhost", False),
        ("email", "tereli@quorvane..example", False),
        ("email", "tereli quorvane@quorvane.example", False),
        ("email", "a@b@quorvane.example", False),
        ("slack_email", "", False),
        ("slack_uid", "U0SYNTH0001", True),
        ("slack_uid", "unknown", False),
        ("github_handle", "n/a", False),
        ("phone_e164", PHONE, True),
        ("org", "none", False),
        ("fax", "5550100", True),
    ],
)
def test_usable_keys(kind: str, key: str, usable: bool) -> None:
    assert is_usable_key(kind, key) is usable


@pytest.mark.parametrize("junk", ["unknown", "UNKNOWN ", "n/a", "undisclosed-recipients:;"])
def test_unrelated_signals_sharing_a_malformed_email_stay_separate(junk: str) -> None:
    engine = _engine()
    first, second = engine.assert_identities(
        [_signal("Tereli Quorvane", (E, junk)), _signal("Bexley Ormandine", (E, junk))]
    )
    assert first != second
    conn = engine._conn_or_raise()
    assert storage.count_persons(conn) == 2
    assert conn.execute("SELECT COUNT(*) FROM merge_log").fetchone()[0] == 0
    assert _stored_values(engine) == set()
    # The observation itself is kept, as evidence, in the append-only candidate log.
    assert storage.count_identity_candidates(conn) == 2


def test_a_placeholder_account_id_is_not_a_hard_identifier() -> None:
    engine = _engine()
    first, second = engine.assert_identities(
        [
            _signal("Tereli Quorvane", (IdentifierType.slack_uid, "unknown"), source="slack"),
            _signal("Bexley Ormandine", (IdentifierType.slack_uid, "Unknown"), source="slack"),
        ]
    )
    assert first != second


def test_the_valid_identifiers_of_a_signal_still_resolve_it() -> None:
    engine = _engine()
    (known,) = engine.assert_identities([_signal("Tereli Quorvane", (P, PHONE))])
    (again,) = engine.assert_identities(
        [_signal("Tereli Quorvane", (E, "unknown"), (P, PHONE), source="chat")]
    )
    assert again == known
    assert _stored_values(engine) == {PHONE}


def test_a_legacy_row_with_a_malformed_key_never_answers_a_lookup(
    caplog: pytest.LogCaptureFixture,
) -> None:
    engine = _engine()
    conn = engine._conn_or_raise()
    legacy = "00000000-0000-4000-8000-0000000000e1"
    with conn:
        storage.create_person(conn, legacy, "Legacy Catch-All", NOW.isoformat())
        storage.insert_identifier(conn, legacy, "email", "unknown", "unknown", "mail", NOW.isoformat())

    probe = make_identifier("unknown", identifier_type=E, observed_at=NOW)
    assert engine.resolve(probe) is None
    assert engine.resolve_batch([probe]) == {}
    assert storage.lookup_email_any_type(conn, "unknown", as_of=NOW.isoformat()) == []
    assert engine.find_or_activate_person(E, "unknown", NOW)["canonical_id"] is None

    caplog.set_level(logging.INFO, logger="universal_contacts")
    (fresh,) = engine.assert_identities([_signal("Bexley Ormandine", (E, "unknown"))])
    assert str(fresh) != legacy
    held = [r for r in caplog.records if r.getMessage() == "malformed_identifiers_held"]
    assert [(r.count, r.identifier_types) for r in held] == [(1, ["email"])]


def test_the_owner_cannot_add_a_malformed_identifier() -> None:
    engine = _engine()
    (person,) = engine.assert_identities([_signal("Tereli Quorvane", (P, PHONE))])
    with pytest.raises(PeopleError) as info:
        engine.add_identifier(str(person), "email", "tereli-at-quorvane", "typo", "owner")
    assert info.value.details["step"] == "add_identifier"
    assert "user_action" in info.value.details
    assert "tereli" not in str(info.value)
    assert _stored_values(engine) == {PHONE}


def test_resolution_of_malformed_signals_is_deterministic() -> None:
    def run() -> list[tuple[str, int]]:
        engine = _engine()
        engine.assert_identities(
            [
                _signal("Tereli Quorvane", (E, "unknown")),
                _signal("Bexley Ormandine", (E, "unknown"), (P, PHONE)),
                _signal("Tereli Quorvane", (E, "unknown")),
            ]
        )
        conn = engine._conn_or_raise()
        return [
            (str(r[0]), int(r[1]))
            for r in conn.execute(
                "SELECT p.preferred_name, COUNT(i.seq) FROM persons p "
                "LEFT JOIN identifiers i ON i.canonical_id = p.id "
                "GROUP BY p.id ORDER BY p.preferred_name"
            )
        ]

    assert run() == run() == [("Bexley Ormandine", 1), ("Tereli Quorvane", 0)]
