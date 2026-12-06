"""Owner corrections are durable control, not inference inputs (RZI-023 regressions).

Four defects found by the FIX-001/003/006 + ERASE-005 behavioral scenarios (2026-08-27):

* ``merge_persons`` (the owner-driven corrections-API merge) wrote NO ``merge_log`` row, so the
  backplane's identity-merge healing never repointed the absorbed person's derived rows — an owner
  who merged two fragmented records kept a permanently split relationship history.
* ``merge_persons_split_person`` seeded the carved-out record with the name of the record it was
  split OUT OF, so People displayed two people under one person's name.
* Source-name accretion promoted a variant over an explicit ``correct_person`` display-name
  correction: the owner's name is written straight to ``persons.preferred_name`` and never recorded
  as a variant, so its comparison count was always 0 and any name seen three times replaced it.
* A deleted Contacts card left its ``apple_contact_id`` identifier behind forever, so the product
  went on claiming a source record that no longer exists.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from universal_contacts.engine import PeopleEngine
from universal_contacts.schemas.evidence import IdentitySignal
from universal_contacts.schemas.identity import IdentifierType, IdentityName, IdentityNameKind
from universal_contacts.testing.factories import make_identifier, make_identity_signal

pytestmark = pytest.mark.unit

NOW = datetime(2026, 8, 26, 12, 0, 0, tzinfo=UTC)

ALICE = "alice@example.com"
BOB = "bob@example.org"
BOB_CARD = "cn-bob"


def _engine() -> PeopleEngine:
    engine = PeopleEngine(db_path=":memory:", now=NOW)
    engine.initialize()
    return engine


def _signal(
    value: str,
    *,
    identifier_type: IdentifierType = IdentifierType.email,
    source: str = "apple_contacts",
    name: str | None = None,
    extra: tuple[tuple[str, IdentifierType], ...] = (),
) -> IdentitySignal:
    identifiers = [
        make_identifier(value, identifier_type=identifier_type, source=source, observed_at=NOW)
    ]
    identifiers.extend(
        make_identifier(v, identifier_type=t, source=source, observed_at=NOW) for v, t in extra
    )
    signal = make_identity_signal(
        identifiers, source=source, co_occurrence_context="fixture", observed_at=NOW
    )
    if name is None:
        return signal
    return signal.model_copy(
        update={
            "display_name": IdentityName(
                value=name,
                kind=IdentityNameKind.display_name,
                source=source,
                confidence=0.9,
            )
        }
    )


def test_owner_merge_writes_the_durable_merge_log_row() -> None:
    engine = _engine()
    [keep] = engine.assert_identities([_signal(ALICE, name="Alice Anderson")])
    [absorb] = engine.assert_identities([_signal(BOB, name="Bob Baker")])

    engine.merge_persons(str(keep.value), str(absorb.value), "same person", "chat")

    merges = engine.merges_since(0)
    assert [(m["merged_from"], m["merged_into"]) for m in merges] == [
        (str(absorb.value), str(keep.value))
    ], merges
    # …and the healing consumer's watermark walk is idempotent over it.
    assert engine.merges_since(int(merges[0]["seq"])) == []


def test_split_record_is_not_named_after_the_record_it_left() -> None:
    engine = _engine()
    [person] = engine.assert_identities(
        [_signal(ALICE, name="Alice Anderson", extra=((BOB, IdentifierType.email),))]
    )
    person_id = str(person.value)
    bob_rows = [r["id"] for r in engine.list_identifier_rows(person_id) if r["value"] == BOB]
    assert bob_rows

    new_id, moved = engine.merge_persons_split_person(person_id, bob_rows, "different", "chat")
    assert moved == len(bob_rows)

    new_person = engine.get_person(engine.resolve(_signal(BOB).identifiers[0]))
    assert new_person is not None
    assert str(new_person.canonical_id) == new_id
    assert new_person.preferred_name != "Alice Anderson"
    # Seeded from its OWN contact point → an opaque stub the accretion path upgrades on the first
    # real display name observed for it.
    assert new_person.preferred_name == BOB
    engine.assert_identities([_signal(BOB, name="Bob Baker")])
    upgraded = engine.get_person(engine.resolve(_signal(BOB).identifiers[0]))
    assert upgraded is not None
    assert upgraded.preferred_name == "Bob Baker"


def test_source_name_accretion_never_overwrites_an_owner_correction() -> None:
    engine = _engine()
    [person] = engine.assert_identities([_signal(ALICE, name="Alexandra Anderson")])
    person_id = str(person.value)
    engine.correct_person(person_id, "preferred_name", "Alex A.", "she goes by Alex", "chat")

    # The source name is observed by four more providers — enough to promote by count.
    for source in ("apple_calendar", "apple_mail", "slack", "imessage"):
        engine.assert_identities([_signal(ALICE, source=source, name="Alexandra Anderson")])

    assert engine.get_person(person).preferred_name == "Alex A."
    # The observed variants are still kept as provenance, just never promoted.
    variants = {v["variant"]: v["observed_count"] for v in engine.get_name_variants(person_id)}
    assert variants["Alexandra Anderson"] >= 3, variants


def test_a_later_owner_correction_supersedes_the_earlier_one() -> None:
    engine = _engine()
    [person] = engine.assert_identities([_signal(ALICE, name="Alexandra Anderson")])
    person_id = str(person.value)
    engine.correct_person(person_id, "preferred_name", "Alex A.", "first", "chat")
    engine.correct_person(person_id, "preferred_name", "Lexi", "second", "chat")
    engine.assert_identities([_signal(ALICE, source="slack", name="Alexandra Anderson")])
    assert engine.get_person(person).preferred_name == "Lexi"


def test_absent_source_records_are_retracted_but_identity_facts_are_kept() -> None:
    engine = _engine()
    [person] = engine.assert_identities(
        [
            _signal(
                BOB,
                name="Bob Baker",
                extra=((BOB_CARD, IdentifierType.apple_contact_id),),
            )
        ]
    )
    person_id = str(person.value)
    assert BOB_CARD in {r["value"] for r in engine.list_identifier_rows(person_id)}

    # A complete Contacts read that no longer contains the card.
    removed = engine.retract_absent_source_records(
        IdentifierType.apple_contact_id, {"cn-someone-else"}, NOW
    )
    assert removed == 1
    values = {r["value"] for r in engine.list_identifier_rows(person_id)}
    assert BOB_CARD not in values
    assert BOB in values  # the email the card taught us is a retained observation
    assert engine.get_person(person).preferred_name == "Bob Baker"

    # Idempotent, and NOT an owner removal: a re-created card re-links normally.
    assert (
        engine.retract_absent_source_records(
            IdentifierType.apple_contact_id, {"cn-someone-else"}, NOW
        )
        == 0
    )
    engine.assert_identities(
        [_signal(BOB, name="Bob Baker", extra=((BOB_CARD, IdentifierType.apple_contact_id),))]
    )
    assert BOB_CARD in {r["value"] for r in engine.list_identifier_rows(person_id)}
