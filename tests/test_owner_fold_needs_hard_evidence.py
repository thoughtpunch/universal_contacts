"""A provider self-stamp folds a record into the owner only on hard evidence (finding 5).

A self-stamp that resolved to someone other than the owner is merged into the owner only when
it carries a hard identifier the owner alone holds. Otherwise the pair is queued for the
owner to decide; a veto is never re-proposed; every fold is a merge event.
"""

from __future__ import annotations

import pytest
from merge_undo_support import add, assert_one, conn, live, make_engine, merge_events, signal

from universal_contacts.engine import PeopleEngine
from universal_contacts.schemas.identity import IdentifierType

pytestmark = pytest.mark.unit

OWNER_MAIL = "quenby@hollis.example"
SELF_MARK = ((IdentifierType.owner_self, "self"),)


def _with_owner() -> tuple[PeopleEngine, str]:
    engine = make_engine()
    owner = add(engine, "Quenby Hollis", [OWNER_MAIL])
    engine.confirm_owner(engine.resolve_reference(owner).canonical_id)
    return engine, owner


def _owner_candidates(engine: PeopleEngine, owner: str) -> list[tuple[frozenset[str], str]]:
    rows = conn(engine).execute(
        "SELECT a_canonical_id, b_canonical_id, status FROM merge_candidates "
        "WHERE a_canonical_id = ? OR b_canonical_id = ?",
        (owner, owner),
    )
    return [(frozenset((str(a), str(b))), str(status)) for a, b, status in rows]


@pytest.mark.parametrize("source", ["whatsapp", "apple_contacts"])
def test_a_soft_only_self_stamp_is_queued_not_folded(source: str) -> None:
    engine, owner = _with_owner()
    resolved = assert_one(engine, signal("Me", other=SELF_MARK, source=source, is_self=True))
    assert resolved != owner
    assert live(engine, owner) and live(engine, resolved) and merge_events(engine) == []
    assert _owner_candidates(engine, owner) == [(frozenset((owner, resolved)), "pending")]


def test_a_high_trust_self_stamp_with_disjoint_hard_keys_is_queued_not_folded() -> None:
    engine, owner = _with_owner()
    stray = add(engine, "Q. Hollis", ["q.hollis@elsewhere.example"])
    resolved = assert_one(
        engine,
        signal("Q. Hollis", emails=("q.hollis@elsewhere.example",), source="apple_contacts",
               is_self=True),
    )
    assert resolved == stray
    assert live(engine, stray) and merge_events(engine) == []
    assert _owner_candidates(engine, owner) == [(frozenset((owner, stray)), "pending")]
    assert str(engine.get_owner_id()) == owner


def test_a_self_stamp_carrying_the_owners_own_hard_key_folds_and_records_the_merge() -> None:
    engine = make_engine()
    owner = assert_one(
        engine, signal("Quenby Hollis", emails=(OWNER_MAIL,), cards=("card-owner",))
    )
    engine.confirm_owner(engine.resolve_reference(owner).canonical_id)
    other = assert_one(
        engine, signal("Ysolde Marrowick", phones=("+15550100177",), cards=("card-other",))
    )
    # Two incompatible cards block the link, so this cardless stamp lands on its own record —
    # while carrying an address only the owner holds.
    resolved = assert_one(
        engine,
        signal("Quenby Hollis", emails=(OWNER_MAIL,), phones=("+15550100177",),
               source="apple_contacts", is_self=True),
    )
    assert resolved == owner and live(engine, other)
    (event,) = [e for e in merge_events(engine) if e["merge_type"] == "owner_fold"]
    assert event["merged_into_canonical_id"] == owner
    assert event["source"] == "import:apple_contacts"
    assert event["reason"] == "owner self-signal via apple_contacts"


def test_a_stamp_whose_only_hard_key_is_sliced_or_malformed_proves_nothing() -> None:
    engine, owner = _with_owner()
    resolved = assert_one(
        engine,
        signal("Me", emails=("unknown",), other=SELF_MARK, source="apple_contacts", is_self=True),
    )
    assert resolved != owner and merge_events(engine) == []


def test_a_vetoed_self_stamp_is_neither_folded_nor_proposed_again() -> None:
    engine, owner = _with_owner()
    other = add(engine, "Quentin Hollis", ["quentin@elsewhere.example"])
    engine.assert_fact("not_same", owner, other_person_id=other)
    resolved = assert_one(
        engine,
        signal("Quentin Hollis", emails=("quentin@elsewhere.example",), source="apple_contacts",
               is_self=True),
    )
    assert resolved == other and live(engine, other) and merge_events(engine) == []
    assert all(status != "pending" for _, status in _owner_candidates(engine, owner))


def test_the_first_self_stamp_still_seeds_the_owner() -> None:
    engine = make_engine()
    seed = assert_one(engine, signal("Me", other=SELF_MARK, source="whatsapp", is_self=True))
    assert str(engine.get_owner_id()) == seed
