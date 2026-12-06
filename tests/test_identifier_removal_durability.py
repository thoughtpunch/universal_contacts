"""An owner `identifier_remove` correction survives provider re-assert / projection replay.

Regression for the boomerang defect caught by the OWN-004 behavioral scenario (Recognizing
the Owner): identifiers are a projection of the durable identity-candidate log, so a re-sync
or projection replay of a stored multi-identifier signal (e.g. a Contacts card) silently
RE-ATTACHED an address the owner had explicitly removed — the owner correction was undone by
inference (RZI-023 violation). The fix: ``merge.add_identifiers_from_signal`` consults
``storage.standing_identifier_removals`` — a standing removal blocks re-attachment to that
person until a LATER explicit ``identifier_add`` supersedes it (latest correction wins).
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from universal_contacts.engine import PeopleEngine
from universal_contacts.schemas.evidence import IdentitySignal
from universal_contacts.schemas.identity import IdentifierType
from universal_contacts.testing.factories import make_identifier as _make_identifier
from universal_contacts.testing.factories import make_identity_signal as _make_identity_signal

pytestmark = pytest.mark.unit

NOW = datetime(2026, 8, 26, 12, 0, 0, tzinfo=UTC)

KEPT = "alex@north.example"
REMOVED = "alex@oldco.example"
CARD_ID = "cn-owner"


def _engine() -> PeopleEngine:
    engine = PeopleEngine(db_path=":memory:", now=NOW)
    engine.initialize()
    return engine


def _card_signal() -> IdentitySignal:
    """A Contacts-card-shaped signal linking both addresses under one contact id."""
    return _make_identity_signal(
        [
            _make_identifier(
                CARD_ID,
                identifier_type=IdentifierType.apple_contact_id,
                source="apple_contacts",
                observed_at=NOW,
            ),
            _make_identifier(
                KEPT, identifier_type=IdentifierType.email, source="apple_contacts", observed_at=NOW
            ),
            _make_identifier(
                REMOVED,
                identifier_type=IdentifierType.email,
                source="apple_contacts",
                observed_at=NOW,
            ),
        ],
        source="apple_contacts",
        co_occurrence_context="contact card",
        observed_at=NOW,
    )


def _remove_all_rows_for(engine: PeopleEngine, person_id: str, value: str) -> int:
    removed = 0
    for row in engine.list_identifier_rows(person_id):
        if row["value"] == value:
            engine.remove_identifier(person_id, row["id"], "address released", source="owner")
            removed += 1
    return removed


def test_removed_identifier_is_not_reattached_by_signal_replay() -> None:
    engine = _engine()
    [person] = engine.assert_identities([_card_signal()])
    person_id = str(person.value)

    assert _remove_all_rows_for(engine, person_id, REMOVED) == 1
    assert engine.get_canonical_id_for_identifier(IdentifierType.email, REMOVED) is None

    # The SAME card signal re-arrives (provider re-sync / identity-projection replay). It
    # still hard-matches the person via the contact id + kept address — but the removed
    # address must NOT silently come back onto them.
    [again] = engine.assert_identities([_card_signal()])
    assert str(again.value) == person_id
    values = {r["value"] for r in engine.list_identifier_rows(person_id)}
    assert REMOVED not in values, "owner identifier removal was undone by signal replay"
    assert KEPT in values

    # Email-is-email: the removal stands across the whole email family — a calendar
    # observation of the removed address must not re-attach it to this person either; it
    # resolves to a NEW person (the address's next holder), never back to the corrected one.
    calendar_signal = _make_identity_signal(
        [
            _make_identifier(
                REMOVED,
                identifier_type=IdentifierType.calendar_email,
                source="apple_calendar",
                observed_at=NOW,
            )
        ],
        source="apple_calendar",
        co_occurrence_context="co-attendance",
        observed_at=NOW,
    )
    [holder] = engine.assert_identities([calendar_signal])
    assert str(holder.value) != person_id
    values_after = {r["value"] for r in engine.list_identifier_rows(person_id)}
    assert REMOVED not in values_after


def test_explicit_add_supersedes_standing_removal() -> None:
    engine = _engine()
    [person] = engine.assert_identities([_card_signal()])
    person_id = str(person.value)
    assert _remove_all_rows_for(engine, person_id, REMOVED) == 1

    # The owner changes their mind: an explicit add is a LATER correction and wins.
    engine.add_identifier(person_id, "email", REMOVED, "re-added by owner", source="owner")
    values = {r["value"] for r in engine.list_identifier_rows(person_id)}
    assert REMOVED in values

    # And with the removal superseded, replaying the card signal keeps it attached.
    [again] = engine.assert_identities([_card_signal()])
    assert str(again.value) == person_id
    assert REMOVED in {r["value"] for r in engine.list_identifier_rows(person_id)}
