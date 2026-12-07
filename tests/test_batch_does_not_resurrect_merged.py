"""A batch never resurrects a person it merged away (review finding 1).

A cached observation of B followed, in the same batch, by a record that merges B into A used
to answer with B and then re-activate B in the revival sweep.
"""

from __future__ import annotations

import pytest
from merge_undo_support import NOW, add, conn, live, make_engine, merge, merge_events, signal

from universal_contacts import storage

pytestmark = pytest.mark.unit

NOW_S = NOW.isoformat()
PHONE = "+15550100142"


def test_a_cached_answer_follows_the_merge_made_later_in_the_same_batch() -> None:
    engine = make_engine()
    a = add(engine, "Tereli Quorvane", ["tereli@quorvane.example"])
    cached = signal("Tereli Q.", phones=(PHONE,), source="chat")
    b = str(engine.assert_identities([cached])[0])
    linking = signal(
        "Tereli Quorvane", emails=("tereli@quorvane.example",), phones=(PHONE,), source="crm"
    )

    results = [str(r) for r in engine.assert_identities([cached, linking])]

    assert results == [a, a]
    assert live(engine, a) and not live(engine, b)
    row = conn(engine).execute(
        "SELECT is_active, merged_into_canonical_id FROM persons WHERE id = ?", (b,)
    ).fetchone()
    assert tuple(row) == (0, a)
    assert [(e["merged_from_canonical_id"], e["merged_into_canonical_id"])
            for e in merge_events(engine)] == [(b, a)]
    assert storage.count_persons(conn(engine)) == 1


def test_revival_never_reactivates_a_merged_away_person() -> None:
    engine = make_engine()
    a = add(engine, "Tereli Quorvane", ["tereli@quorvane.example"])
    b = add(engine, "Tereli Quorvanne", ["t.q@ormandine.example"])
    merge(engine, a, b)
    c = conn(engine)
    with c:
        assert storage.revive_person_row(c, b, NOW_S) == 0
    assert not live(engine, b)


def test_the_live_canonical_follows_a_chain_and_survives_a_loop() -> None:
    engine = make_engine()
    a = add(engine, "Tereli Quorvane", ["tereli@quorvane.example"])
    b = add(engine, "Tereli Quorvanne", ["t.q@ormandine.example"])
    d = add(engine, "T. Quorvane", ["tq@quorvane.example"])
    merge(engine, b, d)
    survivor = b if live(engine, b) else d
    gone = d if survivor == b else b
    merge(engine, a, survivor)
    final = a if live(engine, a) else survivor
    c = conn(engine)
    assert storage.live_canonical(c, gone) == final
    assert storage.live_canonical(c, final) == final
    assert storage.live_canonical(c, "00000000-0000-4000-8000-00000000dead") == (
        "00000000-0000-4000-8000-00000000dead"
    )
    with c:  # a corrupt loop must terminate, not spin
        c.execute("UPDATE persons SET merged_into_canonical_id = ? WHERE id = ?", (gone, final))
    assert storage.live_canonical(c, gone) in {gone, final, survivor, a}


def test_a_demoted_person_still_revives() -> None:
    engine = make_engine()
    a = add(engine, "Tereli Quorvane", ["tereli@quorvane.example"])
    c = conn(engine)
    with c:
        c.execute("UPDATE persons SET is_active = 0 WHERE id = ?", (a,))
        assert storage.revive_person_row(c, a, NOW_S) == 1
