"""Quarantining a disputed identifier never rewrites ownership history (review finding 4).

Only the claimant's CURRENT (open) tenure moves to the neutral holder, row by row, and each
move is recorded. A closed tenure — someone's recorded past ownership — is never touched.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from universal_contacts import storage
from universal_contacts.engine import PeopleEngine
from universal_contacts.schemas.identity import IdentifierType, IdentityName
from universal_contacts.testing.factories import make_identifier, make_identity_signal

pytestmark = pytest.mark.unit

NOW = datetime(2026, 8, 4, 9, tzinfo=UTC)
JUNE = datetime(2026, 6, 1, tzinfo=UTC)
JULY = datetime(2026, 7, 1, tzinfo=UTC)
E = IdentifierType.email
CN = IdentifierType.apple_contact_id
MAILBOX = "desk@quorvane.example"
OTHER = "bexley@ormandine.example"


def _engine() -> PeopleEngine:
    engine = PeopleEngine(db_path=":memory:", now=NOW)
    engine.initialize()
    return engine


def _signal(name: str, *idents: tuple[IdentifierType, str], at: datetime = NOW):
    return make_identity_signal(
        [make_identifier(v, identifier_type=t, source="apple_contacts", observed_at=at)
         for t, v in idents],
        display_name=IdentityName(value=name, source="apple_contacts", confidence=0.9),
        source="apple_contacts",
        observed_at=at,
    )


def _tenures(engine: PeopleEngine, value: str) -> list[tuple[str, str, str | None]]:
    rows = engine._conn_or_raise().execute(
        "SELECT canonical_id, valid_from, valid_until FROM identifiers "
        "WHERE normalized_value = ? ORDER BY valid_from",
        (value,),
    )
    return [(str(a), str(b), None if c is None else str(c)) for a, b, c in rows]


def test_a_closed_tenure_survives_quarantine_of_the_current_holder() -> None:
    engine = _engine()
    (a,) = engine.assert_identities([_signal("Tereli Quorvane", (E, MAILBOX), at=JUNE)])
    (b,) = engine.assert_identities(
        [_signal("Bexley Ormandine", (CN, "card-b"), (E, OTHER), at=JUNE)]
    )
    engine.record_identifier_transfer(E, MAILBOX, str(b), JULY, NOW, "owner", "role handed over")
    before = _tenures(engine, MAILBOX)
    assert [(holder, until) for holder, _, until in before] == [
        (str(a), JULY.isoformat()), (str(b), None)
    ]

    # A second, conflicting card lists the mailbox and another address B holds.
    (second,) = engine.assert_identities(
        [_signal("Ysolde Marrowick", (CN, "card-y"), (E, MAILBOX), (E, OTHER))]
    )

    assert str(second) not in {str(a), str(b)}
    after = _tenures(engine, MAILBOX)
    # A's recorded past ownership is exactly as it was: same holder, same bounds.
    assert after[0] == before[0]
    # Only the current tenure went to the neutral holder; its bounds did not change.
    stub, valid_from, valid_until = after[1]
    assert stub not in {str(a), str(b), str(second)}
    assert (valid_from, valid_until) == (before[1][1], None)
    assert len(after) == 2
    # As-of the past, the address still answers with who held it then.
    holder = storage.lookup_identifier(
        engine._conn_or_raise(), "email", MAILBOX, as_of=JUNE.isoformat()
    )
    assert holder == str(a)


def test_each_quarantine_move_is_recorded() -> None:
    engine = _engine()
    (kim,) = engine.assert_identities([_signal("Kim Doe", (CN, "cn-kim"), (E, MAILBOX))])
    (lee,) = engine.assert_identities([_signal("Lee Poe", (CN, "cn-lee"), (E, MAILBOX))])
    assert lee != kim
    conn = engine._conn_or_raise()
    (stub,) = (
        str(row[0])
        for row in conn.execute(
            "SELECT DISTINCT canonical_id FROM identifiers WHERE normalized_value = ?", (MAILBOX,)
        )
    )
    audit = conn.execute(
        "SELECT corrected_by, entity_canonical_id, entity_b_canonical_id, field, old_value, "
        "source FROM corrections WHERE correction_type = 'identifier_quarantine'"
    ).fetchall()
    assert [tuple(row) for row in audit] == [
        ("system", str(kim), stub, "email", MAILBOX, "apple_contacts")
    ]
