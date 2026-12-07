"""A forgotten person's identifiers never resurface (review finding 2).

Public resolution and activation return no match for a forgotten holder. During ingest a
tombstoned key neither authorizes a merge nor is attached to anyone else; the tombstone and
its bindings stay in place, so suppression keeps working across replay.
"""

from __future__ import annotations

from uuid import UUID

import pytest
from merge_undo_support import NOW, add, assert_one, conn, make_engine, merge_events, signal

from universal_contacts import storage
from universal_contacts.engine import PeopleEngine
from universal_contacts.schemas.identity import CanonicalID, ForgetScope, IdentifierType
from universal_contacts.testing.factories import make_identifier

pytestmark = pytest.mark.unit

E = IdentifierType.email
A_MAIL = "tereli@quorvane.example"
B_MAIL = "bexley@ormandine.example"


def _cid(engine: PeopleEngine, person: str) -> CanonicalID:
    return engine.resolve_reference(person).canonical_id


def _forgotten_pair() -> tuple[PeopleEngine, str, str, CanonicalID]:
    engine = make_engine()
    a = add(engine, "Tereli Quorvane", [A_MAIL])
    b = add(engine, "Bexley Ormandine", [B_MAIL])
    b_cid = _cid(engine, b)
    engine.forget_person(b_cid, reason="asked", scope=ForgetScope.whole_person, now=NOW)
    return engine, a, b, b_cid


def _holders(engine: PeopleEngine, value: str) -> set[str]:
    return {
        str(row[0])
        for row in conn(engine).execute(
            "SELECT canonical_id FROM identifiers WHERE normalized_value = ?", (value,)
        )
    }


def test_public_lookups_do_not_expose_a_forgotten_holder() -> None:
    engine, _a, _b, b_cid = _forgotten_pair()
    probe = make_identifier(B_MAIL, observed_at=NOW)
    assert engine.resolve(probe) is None
    assert engine.resolve_batch([probe]) == {}
    assert engine.get_canonical_id_for_identifier(E, B_MAIL) is None
    assert engine.find_person(B_MAIL) is None
    assert engine.get_active_person(b_cid) is None
    found = engine.find_or_activate_person(E, B_MAIL, NOW)
    assert (found["canonical_id"], found["matched"]) == (None, "none")
    # The internal, tombstone-aware suppression check still knows the value.
    assert engine.is_forgotten_identifier(probe) is True
    assert engine.is_forgotten(b_cid) is True


def test_a_record_linking_a_forgotten_person_merges_nothing_and_moves_no_identifier() -> None:
    engine, a, b, b_cid = _forgotten_pair()

    resolved = assert_one(engine, signal("Tereli Quorvane", emails=(A_MAIL, B_MAIL), source="crm"))

    assert resolved == a
    assert merge_events(engine) == []
    assert _holders(engine, B_MAIL) == {b}  # the binding stays on the tombstone
    assert engine.is_forgotten(b_cid)
    assert engine.resolve(make_identifier(B_MAIL, observed_at=NOW)) is None
    assert conn(engine).execute(
        "SELECT COUNT(*) FROM merge_candidates WHERE a_canonical_id = ? OR b_canonical_id = ?",
        (b, b),
    ).fetchone()[0] == 0


def test_a_record_of_only_the_forgotten_person_stays_on_the_tombstone() -> None:
    engine, _a, b, b_cid = _forgotten_pair()
    resolved = assert_one(engine, signal("Bexley O.", emails=(B_MAIL,), source="mail"))
    assert resolved == b and engine.is_forgotten(b_cid)
    rows = conn(engine).execute("SELECT COUNT(*) FROM persons").fetchone()[0]
    assert rows == 2  # nobody new was minted for the forgotten person's record


def test_two_forgotten_people_are_not_merged_by_a_linking_record() -> None:
    engine, a, b, _b_cid = _forgotten_pair()
    engine.forget_person(_cid(engine, a), reason="asked", scope=ForgetScope.whole_person, now=NOW)
    resolved = assert_one(engine, signal("Someone", emails=(A_MAIL, B_MAIL), source="crm"))
    assert resolved in {a, b} and merge_events(engine) == []
    assert _holders(engine, A_MAIL) == {a} and _holders(engine, B_MAIL) == {b}


def test_a_forgotten_soft_key_holder_raises_no_review_question() -> None:
    engine = make_engine()
    org = (IdentifierType.org, "Quorbex Labs")
    b = assert_one(engine, signal("Bexley Ormandine", other=(org,), source="dir"))
    engine.forget_person(_cid(engine, b), reason="asked", scope=ForgetScope.whole_person, now=NOW)
    other = assert_one(engine, signal("Bexley Ormandine", other=(org,), source="other_dir"))
    assert other != b
    assert conn(engine).execute("SELECT COUNT(*) FROM merge_candidates").fetchone()[0] == 0


def test_a_forgotten_person_named_by_a_handle_is_not_proposed_as_its_stub() -> None:
    engine = make_engine()
    handle = "U0SYNTH7Q2Z"
    stub = "00000000-0000-4000-8000-0000000000f2"
    c = conn(engine)
    with c:
        storage.create_person(c, stub, handle, NOW.isoformat())
    engine.forget_person(
        CanonicalID(value=UUID(stub)),
        reason="asked", scope=ForgetScope.whole_person, now=NOW,
    )
    assert_one(engine, signal("Tereli Quorvane", other=((IdentifierType.slack_uid, handle),)))
    assert c.execute("SELECT COUNT(*) FROM merge_candidates").fetchone()[0] == 0
