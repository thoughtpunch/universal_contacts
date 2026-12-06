"""Undo restores a merge exactly: round-trip, determinism, later edits, chains (plan 2, 3, 4, 6)."""

from __future__ import annotations

import itertools
import uuid as uuid_module

import pytest
from merge_undo_support import (
    NOW,
    add,
    assert_one,
    conn,
    fts_clean,
    identifier_rows,
    live,
    make_engine,
    merge,
    merge_events,
    signal,
    state,
    undo,
)

import universal_contacts.merge as merge_ops
from universal_contacts import storage
from universal_contacts.errors import (
    MergeConfirmationError,
    MergeEventNotFoundError,
    UndoConflictError,
)
from universal_contacts.schemas.identity import IdentifierType

NOW_ISO = NOW.isoformat()
#: Tables an undo must return to their exact pre-merge content.
_RESTORED = ("persons", "identifiers", "name_variants", "entity_kind_assertions", "directory_cards")


def _rich_pair(engine):
    """Two people with names, a closed tenure, a veto, an alias, an entity kind and a card."""
    keep = assert_one(engine, signal("Tov Brindle", emails=("tov@example.com",), cards=("card-1",)))
    gone = assert_one(
        engine,
        signal(
            "Tovias Brindle",
            emails=("tovias@example.org", "old.tovias@example.net"),
            phones=("+15550100123",),
            cards=("card-2",),
        ),
    )
    stranger = add(engine, "Tova Brindley", ["tova@example.com"])
    add(engine, "Tovias Brindle", ["tovias@example.org"])  # name seen twice
    engine.assert_fact("not_same", gone, other_person_id=stranger)
    engine.assert_fact("alias", gone, value="Tobes")
    engine.assert_entity_kind(gone, "organization", "It is a shop", "test")
    engine.record_identifier_release(IdentifierType.email, "old.tovias@example.net", NOW, NOW)
    return keep, gone, stranger


@pytest.mark.unit
def test_merge_then_undo_restores_both_people_exactly():
    engine = make_engine()
    keep, gone, stranger = _rich_pair(engine)
    before = state(engine)
    keep_rows, gone_rows = identifier_rows(engine, keep), identifier_rows(engine, gone)
    facts_before = (engine.get_owner_facts(keep), engine.get_owner_facts(gone))

    event_id = merge(engine, keep, gone)["merge_event_id"]
    assert not live(engine, gone)
    assert engine.get_owner_facts(keep) != facts_before[0]  # the alias followed the merge
    result = undo(engine, event_id, reason="Different shops")

    after = state(engine)
    for table in _RESTORED:
        assert after[table] == before[table], table
    # Review questions are as they were too; only the undone pair's own question stays closed.
    pair = {keep, gone}
    for rows in (before["merge_candidates"], after["merge_candidates"]):
        rows[:] = [r for r in rows if {r["a_canonical_id"], r["b_canonical_id"]} != pair]
    assert after["merge_candidates"] == before["merge_candidates"]
    assert identifier_rows(engine, keep) == keep_rows
    assert identifier_rows(engine, gone) == gone_rows  # same row IDs, same tenure
    assert (engine.get_owner_facts(keep), engine.get_owner_facts(gone)) == facts_before
    assert live(engine, keep) and live(engine, gone)
    assert fts_clean(engine)
    assert [p.preferred_name for p in engine.search("Tovias")] == ["Tovias Brindle"]

    c = conn(engine)
    # The carried veto left the survivor again; the original still stands on the restored person.
    assert not storage.is_pair_vetoed(c, keep, stranger)
    assert storage.is_pair_vetoed(c, gone, stranger)
    # The undo is a decision that these are different people.
    assert storage.is_pair_vetoed(c, keep, gone)
    assert storage.get_veto_pair(c, keep, gone) == {
        "reason": f"Undo of merge {event_id}: Different shops",
        "vetoed_at": NOW_ISO,
    }
    assert result == {
        "undo_event_id": result["undo_event_id"],
        "undone_event_id": event_id,
        "restored_canonical_id": gone,
        "survivor_canonical_id": keep,
        "identifiers_restored": len(gone_rows),
        "candidates_reopened": result["candidates_reopened"],
        "veto_recorded": True,
    }

    merge_event, undo_event = merge_events(engine)
    assert undo_event["event_id"] == result["undo_event_id"]
    assert undo_event["merge_type"] == "undo"
    assert undo_event["undoes_seq"] == merge_event["seq"]
    assert undo_event["source"] == "test"
    assert undo_event["reason"] == "Different shops"
    assert undo_event["confirmation_token"]
    assert undo_event["pre_merge_snapshot_json"] is None
    # The merge event itself is untouched: history is appended to, never rewritten.
    assert merge_event["event_id"] == event_id and merge_event["pre_merge_snapshot_json"]
    correction = c.execute(
        "SELECT entity_canonical_id, entity_b_canonical_id, old_value, new_value, reason, source "
        "FROM corrections WHERE correction_type = 'undo_merge'"
    ).fetchall()
    assert correction == [
        (keep, gone, event_id, result["undo_event_id"], "Different shops", "test")
    ]


@pytest.mark.unit
def test_undo_restores_a_non_active_record_and_blank_reason_defaults():
    engine = make_engine()
    keep = add(engine, "Pell Arden", ["pell@example.com"])
    gone = add(engine, "Pell Ardenne", ["ardenne@example.com"])
    engine.demote_person(gone, NOW)
    c = conn(engine)
    with c:
        event = merge_ops.execute_merge(
            c, survivor_id=keep, absorbed_id=gone, reason="auto", now=NOW_ISO,
            merge_type="hard", source="import:test", require_live=False,
        )
    preview = engine.preview_undo(event.event_id)
    engine.undo_merge(event.event_id, preview["confirmation_token"], source="test", reason="  ")

    row = c.execute(
        "SELECT is_active, merged_into_canonical_id, merged_at FROM persons WHERE id = ?", (gone,)
    ).fetchone()
    assert row == (0, None, None)  # back as it was: demoted, not merged
    assert identifier_rows(engine, gone)
    assert merge_events(engine)[-1]["reason"] == "Owner undid merge"


def _script(engine):
    keep, gone, _ = _rich_pair(engine)
    event_id = merge(engine, keep, gone)["merge_event_id"]
    return undo(engine, event_id)


@pytest.mark.unit
def test_merge_and_undo_are_deterministic(monkeypatch):
    def run():
        counter = itertools.count(1)

        def fake_uuid4():
            return uuid_module.UUID(int=next(counter), version=4)

        monkeypatch.setattr(uuid_module, "uuid4", fake_uuid4)
        for module in ("merge", "resolution", "schemas.ids"):
            monkeypatch.setattr(f"universal_contacts.{module}.uuid4", fake_uuid4)
        engine = make_engine()
        return _script(engine), state(engine), engine.list_merges()

    first, second = run(), run()
    assert first == second
    assert first[1]["merge_log"][0]["pre_merge_snapshot_json"]["snapshot_version"] == 1


@pytest.mark.unit
def test_undo_after_later_edits_keeps_everything_the_survivor_gained():
    engine = make_engine()
    keep = add(engine, "Orrin Vale", ["orrin@example.com"])
    gone = add(engine, "Orrin Valewood", ["valewood@example.com"], ["+15550100140"])
    gone_rows = identifier_rows(engine, gone)
    event_id = merge(engine, keep, gone)["merge_event_id"]
    stale_token = engine.preview_undo(event_id)["confirmation_token"]

    # Life goes on: the merged person gains an address, a name, an alias and a new sighting.
    engine.add_identifier(keep, "email", "orrin.new@example.net", "new address", "test")
    engine.correct_person(keep, "preferred_name", "Orrin J. Vale", "full name", "test")
    engine.assert_fact("alias", keep, value="OJ")
    add(engine, "Orrin Valewood", ["valewood@example.com"])  # the absorbed name seen again

    with pytest.raises(MergeConfirmationError) as stale:
        engine.undo_merge(event_id, stale_token, source="test")
    assert stale.value.details["user_action"]
    assert not live(engine, gone)

    preview = engine.preview_undo(event_id)
    assert preview["blocked"] is None
    assert preview["identifiers_returning"] == [
        "email:valewood@example.com", "phone_e164:+15550100140",
    ]
    assert preview["survivor_identifiers_remaining"] == [
        "email:orrin.new@example.net", "email:orrin@example.com",
    ]
    assert preview["restore_person"] == {
        "canonical_id": gone, "preferred_name": "Orrin Valewood", "entity_kind": "person",
        "name_variants": ["Orrin Valewood"],
    }
    engine.undo_merge(event_id, preview["confirmation_token"], source="test")

    assert identifier_rows(engine, gone) == gone_rows
    assert [row[2] for row in identifier_rows(engine, keep)] == [
        "orrin@example.com", "orrin.new@example.net",
    ]
    c = conn(engine)
    assert storage.get_person(c, keep)["preferred_name"] == "Orrin J. Vale"  # later rename stays
    assert storage.get_person(c, gone)["preferred_name"] == "Orrin Valewood"
    keep_names = {v["variant"]: v["observed_count"] for v in storage.get_name_variants(c, keep)}
    # Only the count the merge carried leaves; the sighting after the merge stays.
    assert keep_names == {"Orrin Vale": 1, "Orrin Valewood": 1}
    assert [f["value"] for f in engine.get_owner_facts(keep) if f["kind"] == "alias"] == ["OJ"]
    assert fts_clean(engine)


@pytest.mark.unit
def test_wrong_token_and_unknown_event_change_nothing():
    engine = make_engine()
    keep = add(engine, "Lark Denby", ["lark@example.com"])
    gone = add(engine, "Lark Denbigh", ["denbigh@example.com"])
    event_id = merge(engine, keep, gone)["merge_event_id"]
    before = state(engine)

    with pytest.raises(MergeConfirmationError):
        engine.undo_merge(event_id, "0" * 16, source="test")
    for call in (engine.preview_undo, lambda e: engine.undo_merge(e, "x", source="test")):
        with pytest.raises(MergeEventNotFoundError) as missing:
            call("no-such-event")
        assert missing.value.details["event_id"] == "no-such-event"
        assert "merges" in missing.value.details["user_action"]
    assert state(engine) == before


@pytest.mark.unit
def test_a_chain_of_merges_is_undone_newest_first():
    engine = make_engine()
    a = add(engine, "Hollis Tarn", ["hollis@example.com"])
    b = add(engine, "Hollis Tarne", ["tarne@example.com"])
    c_id = add(engine, "H. Tarn", ["ht@example.com"])
    before = state(engine)
    first = merge(engine, b, c_id)["merge_event_id"]   # C -> B
    second = merge(engine, a, b)["merge_event_id"]     # B -> A

    # Lineage follows the chain while both merges stand.
    assert [m["event_id"] for m in engine.list_merges(a)] == [second, first]
    assert [m["merged_from"] for m in engine.merges_since(0)] == [c_id, b]

    blocked = engine.preview_undo(first)
    assert blocked["confirmation_token"] is None
    assert blocked["restore_person"] is None
    assert [conflict["code"] for conflict in blocked["conflicts"]] == ["survivor_merged_later"]
    assert blocked["conflicts"][0]["blocking_event_id"] == second
    assert second in blocked["conflicts"][0]["user_action"]
    with pytest.raises(UndoConflictError) as error:
        engine.undo_merge(first, "anything", source="test")
    assert error.value.details["codes"] == ["survivor_merged_later"]
    assert error.value.details["blocking_event_id"] == second
    assert error.value.details["step"] == "undo_merge"

    undo(engine, second)
    assert live(engine, a) and live(engine, b) and not live(engine, c_id)
    assert [m["event_id"] for m in engine.list_merges(a)] == [second]  # lineage ends at the undo
    assert [m["merged_from"] for m in engine.merges_since(0)] == [c_id]
    undo(engine, first)

    after = state(engine)
    for table in _RESTORED:
        assert after[table] == before[table], table
    assert engine.merges_since(0) == []
    assert fts_clean(engine)
    for event_id in (first, second):
        with pytest.raises(UndoConflictError) as again:
            engine.undo_merge(event_id, "anything", source="test")
        assert again.value.details["codes"] == ["already_undone"]
        assert again.value.details["undone_by_event_id"]
    undo_event_id = merge_events(engine)[-1]["event_id"]
    assert engine.preview_undo(undo_event_id)["conflicts"][0]["code"] == "not_a_merge"


@pytest.mark.unit
def test_independent_merges_into_one_person_undo_in_any_order():
    engine = make_engine()
    a = add(engine, "Sundra Pell", ["sundra@example.com"])
    b = add(engine, "Sundra Pelling", ["pelling@example.com"])
    c_id = add(engine, "S. Pell", ["sp@example.com"])
    b_rows, c_rows = identifier_rows(engine, b), identifier_rows(engine, c_id)
    first = merge(engine, a, b)["merge_event_id"]
    merge(engine, a, c_id)

    undo(engine, first)  # the OLDER merge, while the newer one still stands

    assert live(engine, b) and not live(engine, c_id)
    assert identifier_rows(engine, b) == b_rows
    assert [row[0] for row in identifier_rows(engine, a)][-len(c_rows):] == [r[0] for r in c_rows]
    statuses = {m["absorbed"]["canonical_id"]: m["can_undo"] for m in engine.list_merges(a)}
    assert statuses == {b: False, c_id: True}
    assert fts_clean(engine)


@pytest.mark.unit
def test_review_questions_retired_by_the_merge_reopen_on_undo():
    engine = make_engine()
    keep = add(engine, "Quenby Hollis", ["quenby@example.com"])
    gone = add(engine, "Quenby Holliss", ["holliss@example.com"])
    third = add(engine, "Quentin Hollister", ["hollister@example.com"])
    fourth = add(engine, "Quinn Holland", ["holland@example.com"])
    fifth = add(engine, "Quill Holt", ["holt@example.com"])
    c = conn(engine)
    with c:
        c.execute("DELETE FROM merge_candidates")
        for pair, status in (
            ((keep, gone), "pending"),
            ((gone, third), "asked"),
            ((gone, fourth), "pending"),
            ((gone, fifth), "pending"),
            ((keep, fifth), "rejected"),
        ):
            merge_ops.queue_merge_candidate(c, *pair, 0.7, {"why": "names"}, NOW_ISO)
            c.execute(
                "UPDATE merge_candidates SET status = ? WHERE a_canonical_id IN (?, ?) "
                "AND b_canonical_id IN (?, ?)",
                (status, *pair, *pair),
            )

    def statuses():
        return {
            frozenset((row[0], row[1])): row[2]
            for row in c.execute("SELECT a_canonical_id, b_canonical_id, status FROM merge_candidates")
        }

    event_id = merge(engine, keep, gone)["merge_event_id"]
    assert statuses()[frozenset((gone, third))] == "superseded"
    # Decisions made after the merge are the newer word and are left alone by the undo.
    with c:
        storage.veto_pair(c, gone, fourth, "replayed owner veto", NOW_ISO)
    engine.demote_person(fifth, NOW)

    preview = engine.preview_undo(event_id)
    assert len(preview["candidates_reopening"]) == 1
    result = engine.undo_merge(event_id, preview["confirmation_token"], source="test")

    assert result["candidates_reopened"] == 1
    assert statuses() == {
        frozenset((keep, gone)): "vetoed",        # the undone pair is a veto now, not a question
        frozenset((gone, third)): "asked",        # askable again, as it was
        frozenset((gone, fourth)): "vetoed",      # vetoed since
        frozenset((gone, fifth)): "superseded",   # the other person is not live any more
        frozenset((keep, fifth)): "rejected",     # never touched by the merge
    }
    assert engine.get_pending_candidates() == []  # the vetoed pair is never asked again
