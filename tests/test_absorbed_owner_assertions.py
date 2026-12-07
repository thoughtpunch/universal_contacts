"""An absorbed person's owner assertions still count on the survivor (review finding 12).

The owner's preferred-name correction and entity-kind assertion stay attached to the id they
were made on. The surviving person reads them through its merge lineage: an unopposed
assertion applies, conflicting ones are held, and an undo takes them away again.
"""

from __future__ import annotations

import pytest
from merge_undo_support import (
    add,
    assert_one,
    conn,
    live,
    make_engine,
    merge,
    merge_events,
    signal,
    undo,
)

from universal_contacts import storage
from universal_contacts.engine import PeopleEngine

pytestmark = pytest.mark.unit

A_MAIL = "tereli@quorvane.example"
B_MAIL = "bexley@ormandine.example"


def _pair() -> tuple[PeopleEngine, str, str]:
    engine = make_engine()
    a = add(engine, "Tereli Quorvane", [A_MAIL])
    b = add(engine, "Bexley Ormandine", [B_MAIL])
    return engine, a, b


def _row(engine: PeopleEngine, person: str) -> tuple[str, str, str | None]:
    row = conn(engine).execute(
        "SELECT preferred_name, COALESCE(entity_kind, 'person'), entity_kind_source "
        "FROM persons WHERE id = ?",
        (person,),
    ).fetchone()
    return str(row[0]), str(row[1]), row[2]


def _assert_on(engine: PeopleEngine, person: str, name: str, kind: str) -> None:
    engine.correct_person(person, "preferred_name", name, "owner said so", "test")
    engine.assert_entity_kind(person, kind, "owner said so", "test")


def _bridge(engine: PeopleEngine) -> str:
    return assert_one(engine, signal("Tereli Quorvane", emails=(A_MAIL, B_MAIL), source="crm"))


def test_an_import_merge_carries_the_absorbed_persons_assertions_to_the_survivor() -> None:
    engine, a, b = _pair()
    _assert_on(engine, b, "Ormandine Supply", "organization")

    assert _bridge(engine) == a and not live(engine, b)

    assert _row(engine, a) == ("Ormandine Supply", "organization", "owner_lineage")
    # The originals stay on the id they were made on.
    c = conn(engine)
    assert storage.owner_asserted_preferred_name(c, b) == "Ormandine Supply"
    assert storage.owner_asserted_preferred_name(c, a) is None
    assert storage.get_entity_kind_assertions(c) == {b: "organization"}
    assert storage.effective_owner_preferred_name(c, a) == ("Ormandine Supply", True, False)
    # Classification keeps reading it through the lineage, and inference never overrides it.
    counts = engine.reclassify_entity_kinds()
    assert counts["owner_asserted"] == 1 and counts["held_for_review"] == 0
    for source in ("mail", "chat", "calendar", "notes"):
        assert_one(engine, signal("Tereli Quorvane", emails=(A_MAIL,), source=source))
    assert _row(engine, a)[:2] == ("Ormandine Supply", "organization")


def test_an_owner_confirmed_merge_carries_them_too_and_undo_takes_them_back() -> None:
    engine, a, b = _pair()
    before = _row(engine, a)
    _assert_on(engine, b, "Ormandine Supply", "organization")
    merge(engine, a, b)
    assert _row(engine, a)[:2] == ("Ormandine Supply", "organization")

    undo(engine, merge_events(engine)[0]["event_id"])

    assert live(engine, a) and live(engine, b)
    assert _row(engine, a)[:2] == before[:2]
    assert _row(engine, b)[:2] == ("Ormandine Supply", "organization")
    assert storage.effective_owner_preferred_name(conn(engine), a) == (None, False, False)


def test_the_survivors_own_assertions_win_and_the_conflict_is_held() -> None:
    engine, a, b = _pair()
    _assert_on(engine, a, "Tereli Q.", "person")
    _assert_on(engine, b, "Ormandine Supply", "organization")

    assert _bridge(engine) == a

    assert _row(engine, a) == ("Tereli Q.", "person", "owner")
    c = conn(engine)
    assert storage.effective_owner_preferred_name(c, a) == ("Tereli Q.", False, True)
    applied, held = storage.effective_entity_kind_assertions(c)
    assert applied == {a: ("person", False)} and held == {a}
    assert engine.reclassify_entity_kinds()["held_for_review"] == 1


def test_two_absorbed_people_who_disagree_apply_nothing() -> None:
    engine, a, b = _pair()
    d = add(engine, "Dorwen Halvick", ["dorwen@halvick.example"])
    before = _row(engine, a)
    _assert_on(engine, b, "Ormandine Supply", "organization")
    _assert_on(engine, d, "Halvick Robot", "service")
    merge(engine, a, b)
    merge(engine, a, d)

    c = conn(engine)
    assert storage.effective_owner_preferred_name(c, a) == (None, False, True)
    assert storage.effective_entity_kind_assertions(c) == ({}, {a})
    # The first, unopposed assertion was applied; once opposed it is withdrawn again.
    assert _row(engine, a)[:2] == before[:2]


def test_agreeing_assertions_along_a_chain_apply_once() -> None:
    engine, a, b = _pair()
    d = add(engine, "Dorwen Halvick", ["dorwen@halvick.example"])
    _assert_on(engine, b, "Ormandine Supply", "organization")
    _assert_on(engine, d, "Ormandine Supply", "organization")
    merge(engine, b, d)
    survivor = b if live(engine, b) else d
    merge(engine, a, survivor)
    assert _row(engine, a) == ("Ormandine Supply", "organization", "owner_lineage")
    assert conn(engine).execute(
        "SELECT COUNT(*) FROM corrections WHERE correction_type = 'inherited_name' "
        "AND entity_canonical_id = ?", (a,),
    ).fetchone()[0] == 1


def test_an_owner_rename_after_the_merge_is_not_reverted_by_undo() -> None:
    engine, a, b = _pair()
    _assert_on(engine, b, "Ormandine Supply", "organization")
    merge(engine, a, b)
    engine.correct_person(a, "preferred_name", "Tereli the First", "owner said so", "test")
    undo(engine, merge_events(engine)[0]["event_id"])
    assert _row(engine, a)[0] == "Tereli the First"


def test_a_forgotten_survivor_takes_nothing_from_its_lineage() -> None:
    engine, a, b = _pair()
    _assert_on(engine, b, "Ormandine Supply", "organization")
    merge(engine, a, b)
    c = conn(engine)
    with c:  # as if the pass had not run yet, then the owner forgot the survivor
        c.execute(
            "UPDATE persons SET preferred_name = 'Tereli Quorvane', "
            "forgotten_at = '2026-01-16T00:00:00+00:00' WHERE id = ?", (a,),
        )
    engine.reclassify_entity_kinds()
    assert _row(engine, a)[0] == "Tereli Quorvane"


def test_undo_restores_the_survivors_exact_kind_stamp() -> None:
    engine, a, b = _pair()
    before = _row(engine, a)
    engine.assert_entity_kind(b, "organization", "owner said so", "test")
    merge(engine, a, b)
    assert _row(engine, a)[1:] == ("organization", "owner_lineage")
    undo(engine, merge_events(engine)[0]["event_id"])
    assert _row(engine, a) == before
    kinds = [
        str(r[0]) for r in conn(engine).execute(
            "SELECT correction_type FROM corrections WHERE entity_canonical_id = ? "
            "AND field = 'entity_kind' ORDER BY rowid", (a,),
        )
    ]
    assert kinds == ["inherited_entity_kind", "inherited_entity_kind_withdrawn"]
