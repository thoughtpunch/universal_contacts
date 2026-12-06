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
