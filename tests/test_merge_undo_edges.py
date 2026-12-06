"""Edges of merge provenance and undo: source-record vetoes, decided questions, re-asserted vetoes."""

from __future__ import annotations

import pytest
from click.testing import CliRunner
from merge_undo_support import (
    LATER,
    NOW,
    add,
    assert_one,
    conn,
    live,
    make_engine,
    merge,
    signal,
    undo,
)

import universal_contacts.merge as merge_ops
from universal_contacts import storage
from universal_contacts.cli import cli
from universal_contacts.same_person import confirm_merge, preview_merge

NOW_ISO = NOW.isoformat()


@pytest.mark.unit
def test_override_preview_names_source_record_vetoes_once_each():
    engine = make_engine()
    a = assert_one(engine, signal("Tov Brindle", emails=("tov@example.com",), cards=("card-1",)))
    b = assert_one(
        engine, signal("Tovias Brindle", emails=("tovias@example.org",), cards=("card-2",))
    )
    engine.assert_fact("not_same", a, other_person_id=b, reason="Father and son")
    c = conn(engine)
    with c:
        storage.insert_veto_pair(c, "card-2", "card-1", NOW_ISO, "Father and son")

    preview = preview_merge(engine, a, b, override_veto=True)

    reasons = preview["veto_override"]["reasons"]
    assert reasons[0] == "Father and son"
    assert len(reasons) == len(set(reasons))
    assert "Father and son" in preview["summary"]
    result = confirm_merge(
        engine, a, b, preview["confirmation_token"], source="test", override_veto=True
    )
    # Undo returns the address-book card to the restored person, and the veto stands again.
    undo(engine, result["merge_event_id"])
    assert storage.get_apple_contact_ids(c, b) == ["card-2"]
    assert storage.person_pair_blocked(c, a, b)


@pytest.mark.unit
def test_a_question_decided_before_the_merge_is_not_reopened_by_the_undo():
    engine = make_engine()
    a = add(engine, "Ysolde Marrow", ["ysolde@example.com"])
    b = add(engine, "Ysolde Marow", ["ysa@example.com"])
    (candidate,) = engine.get_pending_candidates()
    engine.reject_merge(candidate["id"])  # the owner said no...
    preview = preview_merge(engine, a, b, override_veto=True)  # ...then changed their mind
    event_id = confirm_merge(
        engine, a, b, preview["confirmation_token"], source="test", override_veto=True
    )["merge_event_id"]

    undo_preview = engine.preview_undo(event_id)
    assert undo_preview["candidates_reopening"] == []
    engine.undo_merge(event_id, undo_preview["confirmation_token"], source="test")

    assert live(engine, b)
    assert storage.get_merge_candidate(conn(engine), candidate["id"])["status"] == "vetoed"
    assert engine.get_pending_candidates() == []


@pytest.mark.unit
def test_a_carried_veto_the_owner_restated_since_stays_after_the_undo():
    engine = make_engine()
    keep = add(engine, "Fen Ashdown", ["fen@example.com"])
    gone = add(engine, "Fenwick Ashdown", ["fenwick@example.com"])
    stranger = add(engine, "Fenella Ashby", ["fenella@example.com"])
    other = add(engine, "Fenton Ashe", ["fenton@example.com"])
    engine.assert_fact("not_same", gone, other_person_id=stranger)
    engine.assert_fact("not_same", gone, other_person_id=other)
    c = conn(engine)
    with c:  # two questions about the survivor that were already closed before the merge
        c.execute("DELETE FROM merge_candidates")
        for person in (stranger, other):
            merge_ops.queue_merge_candidate(c, keep, person, 0.6, {"why": "names"}, NOW_ISO)
        c.execute("UPDATE merge_candidates SET status = 'superseded'")

    def closed_questions():
        rows = c.execute("SELECT a_canonical_id, b_canonical_id, status, veto_reason FROM merge_candidates")
        return {next(p for p in row[:2] if p != keep): row[2:] for row in rows}

    event_id = merge(engine, keep, gone)["merge_event_id"]
    assert storage.is_pair_vetoed(c, keep, stranger) and storage.is_pair_vetoed(c, keep, other)
    assert {status for status, _reason in closed_questions().values()} == {"vetoed"}
    with c:  # the owner says it again, about the merged person, in their own words
        storage.veto_pair(c, keep, stranger, "Definitely different", LATER.isoformat())

    undo(engine, event_id)

    assert storage.get_veto_pair(c, keep, stranger)["reason"] == "Definitely different"
    assert not storage.is_pair_vetoed(c, keep, other)  # the untouched carried veto left
    assert storage.is_pair_vetoed(c, gone, stranger) and storage.is_pair_vetoed(c, gone, other)
    # The question the merge only relabelled is as it was; the restated veto keeps its own.
    assert closed_questions() == {
        other: ("superseded", None),
        stranger: ("vetoed", "Definitely different"),
    }


@pytest.mark.unit
def test_cli_history_refuses_a_name_shared_by_two_people(tmp_path):
    db = str(tmp_path / "people.db")
    engine = make_engine(db)
    add(engine, "Orla Vance", ["orla@example.com"])
    add(engine, "Orla Vance", ["second.orla@example.net"])

    result = CliRunner().invoke(cli, ["--db", db, "history", "Orla Vance"])

    assert result.exit_code != 0
    assert "Error: 2 people match this name." in result.output
