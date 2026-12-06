"""Hardening of merge provenance and undo: clock, tokens, vetoes, rebuilds, the downstream feed.

Synthetic data only; real engines throughout.
"""

from __future__ import annotations

import pytest
from merge_undo_support import (
    NOW,
    add,
    assert_one,
    conn,
    make_engine,
    merge,
    signal,
    undo,
)

NOW_ISO = NOW.isoformat()


def _stamps(engine, sql: str, *params: object) -> set[str]:
    return {str(value) for row in conn(engine).execute(sql, params) for value in row}


@pytest.mark.unit
def test_merge_undo_veto_and_name_carry_writes_stamp_the_injected_clock():
    """Finding 28: audit columns of merge, undo, veto and name-carry rows use the engine clock."""
    engine = make_engine()
    keep = assert_one(
        engine, signal("Quill Varden", emails=("quill@example.com",), cards=("card-q1",))
    )
    gone = assert_one(
        engine, signal("Quillon Varden", emails=("quillon@example.org",), cards=("card-q2",))
    )
    stranger = add(engine, "Orrin Vasch", ["orrin@example.com"])
    engine.assert_fact("not_same", gone, other_person_id=stranger, reason="Unrelated")
    # The veto dropped the stored projection; asserting the record again stores a fresh one.
    assert_one(engine, signal("Quillon Varden", emails=("quillon@example.org",), cards=("card-q2",)))

    event_id = merge(engine, keep, gone)["merge_event_id"]

    assert _stamps(
        engine,
        "SELECT updated_at FROM name_variants WHERE canonical_id = ? AND variant = ?",
        keep,
        "Quillon Varden",
    ) == {NOW_ISO}
    assert _stamps(
        engine,
        "SELECT updated_at FROM identity_projection_state WHERE canonical_id = ?",
        keep,
    ) >= {NOW_ISO}
    undo(engine, event_id)

    for table in ("merge_log", "veto_pairs", "merge_veto"):
        assert _stamps(engine, f"SELECT created_at, updated_at FROM {table}") == {NOW_ISO}, table


# ── Finding 9: undo removes only the veto support its own merge contributed ──────


def _vetoed(engine, a: str, b: str) -> bool:
    from universal_contacts import storage

    return storage.get_veto_pair(conn(engine), a, b) is not None


@pytest.mark.unit
def test_undo_keeps_a_veto_the_owner_asserted_on_the_survivor_after_the_merge():
    engine = make_engine()
    keep = add(engine, "Maelis Corvane", ["maelis@example.com"])
    gone = add(engine, "Maelys Corvane", ["maelys@example.org"])
    stranger = add(engine, "Ruvik Tannor", ["ruvik@example.com"])
    engine.assert_fact("not_same", gone, other_person_id=stranger, reason="Different people")
    event_id = merge(engine, keep, gone)["merge_event_id"]
    assert _vetoed(engine, keep, stranger)  # carried by the merge

    # Same words, same clock: the owner now says it about the merged record itself.
    engine.assert_fact("not_same", keep, other_person_id=stranger, reason="Different people")
    undo(engine, event_id)

    assert _vetoed(engine, keep, stranger), "the owner's own later veto was erased by the undo"
    assert _vetoed(engine, gone, stranger)


@pytest.mark.unit
def test_undo_keeps_a_carried_veto_another_standing_merge_still_supports():
    engine = make_engine()
    keep = add(engine, "Isaure Benvoy", ["isaure@example.com"])
    first = add(engine, "Isaura Benvoy", ["isaura@example.org"])
    second = add(engine, "I. Benvoy", ["ibenvoy@example.net"])
    stranger = add(engine, "Thane Okerlund", ["thane@example.com"])
    engine.assert_fact("not_same", first, other_person_id=stranger, reason="Not Thane")
    engine.assert_fact("not_same", second, other_person_id=stranger, reason="Not Thane either")
    first_event = merge(engine, keep, first)["merge_event_id"]
    second_event = merge(engine, keep, second)["merge_event_id"]

    undo(engine, first_event)
    # ``second`` is still part of ``keep`` and still must not merge with the stranger.
    assert _vetoed(engine, keep, stranger)

    undo(engine, second_event)
    # Nothing merged into ``keep`` vetoes the stranger any more; the originals stand.
    assert not _vetoed(engine, keep, stranger)
    assert _vetoed(engine, first, stranger) and _vetoed(engine, second, stranger)


@pytest.mark.unit
def test_store_from_before_veto_origins_marks_only_merge_carried_vetoes():
    """The additive ``veto_pairs.origin`` migration: carried rows are recognised, others kept."""
    from universal_contacts import storage

    engine = make_engine()
    keep = add(engine, "Odalys Brenmark", ["odalys@example.com"])
    gone = add(engine, "Odalis Brenmark", ["odalis@example.org"])
    stranger = add(engine, "Kessim Dray", ["kessim@example.com"])
    bystander = add(engine, "Yoric Pell", ["yoric@example.com"])
    engine.assert_fact("not_same", gone, other_person_id=stranger, reason="Different people")
    engine.assert_fact("not_same", keep, other_person_id=bystander, reason="Not Yoric")
    event_id = merge(engine, keep, gone)["merge_event_id"]
    c = conn(engine)
    with c:
        c.execute("ALTER TABLE veto_pairs DROP COLUMN origin")  # a store written before it
        storage.create_tables(c)
        storage.create_tables(c)  # idempotent

    assert storage.veto_is_carried(c, keep, stranger)
    assert not storage.veto_is_carried(c, keep, bystander)
    assert not storage.veto_is_carried(c, gone, stranger)
    undo(engine, event_id)
    assert not _vetoed(engine, keep, stranger)
    assert _vetoed(engine, keep, bystander) and _vetoed(engine, gone, stranger)
