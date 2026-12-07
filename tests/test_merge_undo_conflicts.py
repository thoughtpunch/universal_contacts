"""Undo fails closed on drift; auto-merge undo holds; reset and legacy stores (plan 5, 7, 8)."""

from __future__ import annotations

import sqlite3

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

from universal_contacts import storage
from universal_contacts.errors import MergeConfirmationError, MergeError, UndoConflictError
from universal_contacts.same_person import confirm_merge, preview_merge
from universal_contacts.schemas.identity import ForgetScope, IdentifierType

NOW_ISO = NOW.isoformat()


def _merged(engine):
    keep = add(engine, "Fen Ashdown", ["fen@example.com"])
    gone = add(engine, "Fenwick Ashdown", ["fenwick@example.com"], ["+15550100155"])
    rows = identifier_rows(engine, gone)
    return keep, gone, rows, merge(engine, keep, gone)["merge_event_id"]


def _assert_blocked(engine, event_id, codes):
    """Preview reports the conflicts with no token; the write refuses and changes nothing."""
    before = state(engine)
    preview = engine.preview_undo(event_id)
    assert [conflict["code"] for conflict in preview["conflicts"]] == codes
    assert preview["blocked"] and preview["confirmation_token"] is None
    assert preview["veto_will_be_recorded"] is False
    assert all(c["message"] and c["user_action"] for c in preview["conflicts"])
    with pytest.raises(UndoConflictError) as error:
        engine.undo_merge(event_id, "anything", source="test")
    details = error.value.details
    assert details["codes"] == codes
    assert details["conflicts"] == preview["conflicts"]
    assert details["event_id"] == event_id and details["step"] == "undo_merge"
    assert details["user_action"] == preview["conflicts"][0]["user_action"]
    assert "Nothing was changed" in str(error.value)
    assert state(engine) == before
    return preview["conflicts"]


@pytest.mark.unit
def test_a_removed_identifier_blocks_the_undo():
    engine = make_engine()
    keep, _gone, rows, event_id = _merged(engine)
    engine.remove_identifier(keep, str(rows[0][0]), "wrong address", "test")

    (conflict,) = _assert_blocked(engine, event_id, ["identifier_removed"])
    assert conflict["identifier_seq"] == rows[0][0]
    assert conflict["identifier_type"] == "email"
    assert "split" in conflict["user_action"]


@pytest.mark.unit
def test_a_split_off_identifier_blocks_the_undo():
    engine = make_engine()
    keep, _gone, rows, event_id = _merged(engine)
    new_id, moved = engine.merge_persons_split_person(
        keep, [str(rows[1][0])], "not theirs", "test"
    )
    assert moved == 1

    (conflict,) = _assert_blocked(engine, event_id, ["identifier_reassigned"])
    assert conflict["current_holder"] == new_id
    assert conflict["identifier_seq"] == rows[1][0]


@pytest.mark.unit
def test_a_released_identifier_blocks_the_undo_and_conflicts_are_all_listed():
    engine = make_engine()
    keep, _gone, rows, event_id = _merged(engine)
    engine.record_identifier_release(IdentifierType.phone_e164, "+15550100155", NOW, NOW)
    engine.remove_identifier(keep, str(rows[0][0]), "wrong address", "test")

    removed, tenure = _assert_blocked(
        engine, event_id, ["identifier_removed", "identifier_tenure_changed"]
    )
    assert removed["identifier_seq"] == rows[0][0]
    assert tenure["valid_until"] == [None, NOW_ISO]
    assert tenure["valid_from"][0] == tenure["valid_from"][1]


@pytest.mark.unit
def test_survivor_that_is_not_an_active_record_blocks_the_undo():
    engine = make_engine()
    keep, _gone, _rows, event_id = _merged(engine)
    engine.demote_person(keep, NOW)
    _assert_blocked(engine, event_id, ["survivor_not_live"])

    engine = make_engine()
    keep, _gone, _rows, event_id = _merged(engine)
    engine.forget_person(
        engine.resolve_reference(keep).canonical_id, reason="gone",
        scope=ForgetScope.whole_person, now=NOW,
    )
    _assert_blocked(engine, event_id, ["survivor_not_live"])


@pytest.mark.unit
def test_store_inconsistencies_block_the_undo():
    # The merged-away row is gone.
    engine = make_engine()
    _keep, gone, _rows, event_id = _merged(engine)
    c = conn(engine)
    with c:
        c.execute("PRAGMA foreign_keys = OFF")
        c.execute("DELETE FROM persons WHERE id = ?", (gone,))
    _assert_blocked(engine, event_id, ["absorbed_missing"])

    # The merged-away row is not merged into this survivor.
    engine = make_engine()
    _keep, gone, _rows, event_id = _merged(engine)
    c = conn(engine)
    with c:
        c.execute(
            "UPDATE persons SET is_active = 1, merged_into_canonical_id = NULL WHERE id = ?",
            (gone,),
        )
    _assert_blocked(engine, event_id, ["absorbed_already_live"])

    # The survivor was merged away by a path that left no merge event (an old store).
    engine = make_engine()
    keep, _gone, _rows, event_id = _merged(engine)
    other = add(engine, "Fenella Ashby", ["fenella@example.com"])
    c = conn(engine)
    with c:
        storage.soft_delete_person(c, keep, other, NOW_ISO)
    (conflict,) = _assert_blocked(engine, event_id, ["survivor_merged_later"])
    assert conflict["blocking_event_id"] is None
    assert "Separate the later merge first" in conflict["user_action"]


@pytest.mark.unit
def test_one_undo_per_merge_is_enforced_by_the_database():
    engine = make_engine()
    keep, gone, _rows, event_id = _merged(engine)
    undo(engine, event_id)
    (conflict,) = _assert_blocked(engine, event_id, ["already_undone"])
    undo_event = merge_events(engine)[-1]
    assert conflict["undone_by_event_id"] == undo_event["event_id"]

    c = conn(engine)
    with pytest.raises(sqlite3.IntegrityError, match="undoes_seq"), c:
        storage.insert_merge_log_row(
            c, keep, gone, "again", NOW_ISO, "undo", None, None, undoes_seq=undo_event["undoes_seq"]
        )


@pytest.mark.unit
def test_a_change_between_preview_and_undo_voids_the_token():
    engine = make_engine()
    keep, gone, _rows, event_id = _merged(engine)
    token = engine.preview_undo(event_id)["confirmation_token"]
    engine.add_identifier(keep, "email", "fen.new@example.net", "new", "test")
    before = state(engine)

    with pytest.raises(MergeConfirmationError):
        engine.undo_merge(event_id, token, source="test")
    assert state(engine) == before and not live(engine, gone)


# ── automatic merges ─────────────────────────────────────────────────────────


@pytest.mark.unit
def test_undone_automatic_merge_is_not_redone_by_the_same_import():
    engine = make_engine()
    first = add(engine, "Zed Quill", ["zed@example.com"])
    second = add(engine, "Zedekiah Quill", [], ["+15550100199"])
    second_rows = identifier_rows(engine, second)
    linking = signal(
        "Zed Quill", emails=("zed@example.com",), phones=("+15550100199",), source="crm_export"
    )
    assert assert_one(engine, linking) == first
    assert not live(engine, second)
    (listed,) = engine.list_merges(first)
    assert (listed["merge_type"], listed["source"], listed["can_undo"]) == (
        "hard", "import:crm_export", True,
    )

    undo(engine, listed["event_id"])
    assert identifier_rows(engine, second) == second_rows

    # The exact same signal again: the projection cache must not serve the old merged answer.
    resolved = assert_one(engine, linking)
    assert live(engine, first) and live(engine, second)
    # The vetoed link names two claimants: the record joins neither, it stands alone.
    assert resolved not in (first, second) and live(engine, resolved)
    assert identifier_rows(engine, second) == second_rows
    assert [e["merge_type"] for e in merge_events(engine)] == ["hard", "undo"]
    assert engine.merges_since(0) == []
    assert fts_clean(engine)

    # Only the owner saying so merges them again, and that merge is a new undoable event.
    refused = preview_merge(engine, first, second)
    assert refused["blocked"] and refused["confirmation_token"] is None
    assert refused["veto_override"] is None
    with pytest.raises(MergeError, match="different people"):
        confirm_merge(engine, first, second, "0" * 16, source="test")
    preview = preview_merge(engine, first, second, override_veto=True)
    assert preview["blocked"] is None
    assert preview["veto_override"]["reasons"] == [
        f"Undo of merge {listed['event_id']}: They are two people"
    ]
    assert "overrides your earlier decision" in preview["summary"]
    # A token made with the override does not confirm a merge that does not ask for it.
    with pytest.raises(MergeError, match="different people"):
        confirm_merge(engine, first, second, preview["confirmation_token"], source="test")
    assert live(engine, second)
    again = confirm_merge(
        engine, first, second, preview["confirmation_token"], source="test", override_veto=True
    )
    assert not live(engine, second)
    newest = engine.list_merges(first)[0]
    assert newest["event_id"] == again["merge_event_id"] and newest["can_undo"]
    overrides = conn(engine).execute(
        "SELECT entity_canonical_id, entity_b_canonical_id, old_value FROM corrections "
        "WHERE correction_type = 'veto_override'"
    ).fetchall()
    assert overrides == [(first, second, preview["veto_override"]["reasons"][0])]
    undo(engine, again["merge_event_id"])
    assert live(engine, second) and identifier_rows(engine, second) == second_rows


@pytest.mark.unit
def test_override_flag_on_an_unvetoed_pair_changes_nothing():
    engine = make_engine()
    a = add(engine, "Lark Denby", ["lark@example.com"])
    b = add(engine, "Lark Denbigh", ["denbigh@example.com"])
    plain = preview_merge(engine, a, b)
    flagged = preview_merge(engine, a, b, override_veto=True)
    assert flagged == plain and flagged["veto_override"] is None
    confirm_merge(engine, a, b, flagged["confirmation_token"], source="test", override_veto=True)
    assert conn(engine).execute(
        "SELECT COUNT(*) FROM corrections WHERE correction_type = 'veto_override'"
    ).fetchone() == (0,)


# ── projection reset ─────────────────────────────────────────────────────────


@pytest.mark.unit
def test_projection_reset_keeps_every_merge_event_and_marks_the_rebuild():
    engine = make_engine()
    a = add(engine, "Hollis Tarn", ["hollis@example.com"])
    b = add(engine, "Hollis Tarne", ["tarne@example.com"])
    owner_event = merge(engine, a, b)["merge_event_id"]
    c_id = add(engine, "Sundra Pell", ["sundra@example.com"])
    d = add(engine, "S. Pell", [], ["+15550100166"])
    add(engine, "Sundra Pell", ["sundra@example.com"], ["+15550100166"])  # auto merge d -> c
    auto_event = engine.list_merges(c_id)[0]["event_id"]
    e = add(engine, "Orrin Vale", ["orrin@example.com"])
    f = add(engine, "O. Vale", [], ["+15550100177"])
    add(engine, "Orrin Vale", ["orrin@example.com"], ["+15550100177"])  # auto merge f -> e
    undone_auto = engine.list_merges(e)[0]["event_id"]
    undo(engine, undone_auto)
    g = add(engine, "Quenby Hollis", ["quenby@example.com"])
    h = add(engine, "Quenby Holliss", ["holliss@example.com"])
    c = conn(engine)
    (candidate_id,) = (
        row["id"] for row in engine.get_pending_candidates()
        if {row["a_canonical_id"], row["b_canonical_id"]} == {g, h}
    )
    engine.accept_merge(candidate_id, source="cli")
    with c:
        for merge_type, merged_from, source in (
            ("hard", d, None),            # legacy automatic merge
            (None, "incoming", None),     # legacy import placeholder
            ("soft", f, None),            # legacy soft merge between real records: kept
            ("soft", f, "auto"),          # deep-dive acceptance: re-derived
            ("split", d, None),
        ):
            storage.insert_merge_log_row(
                c, merged_from, a, "legacy row", NOW_ISO, merge_type or "", None, None,
                source=source,
            )
            if merge_type is None:
                c.execute("UPDATE merge_log SET merge_type = NULL WHERE seq = last_insert_rowid()")
    assert auto_event in {ev["event_id"] for ev in merge_events(engine)}

    before = [ev["event_id"] for ev in merge_events(engine)]

    engine.project_identities(reset=True)

    # Contract change (undo hardening, finding 8): a reset deletes NO merge event. It appends a
    # ``rebuild`` marker; everything before it is history, the replay's merges come after it.
    after = merge_events(engine)
    assert [ev["event_id"] for ev in after][: len(before)] == before
    marker, *rederived = after[len(before) :]
    assert (marker["merge_type"], marker["source"]) == ("rebuild", "rebuild")
    assert rederived and {(ev["merge_type"], ev["source"]) for ev in rederived} == {
        ("hard", "import:test")
    }
    by_id = {ev["event_id"]: ev for ev in after}
    assert by_id[owner_event]["pre_merge_snapshot_json"]
    assert by_id[undone_auto]["pre_merge_snapshot_json"]
    assert by_id[auto_event]["pre_merge_snapshot_json"]
    # The replay minted new records; the retained owner merge is history, not an undoable event.
    (conflict,) = engine.preview_undo(owner_event)["conflicts"]
    assert conflict["code"] == "superseded_by_rebuild"
    assert engine.merges_since(0)  # still reported to downstream readers


# ── legacy stores ────────────────────────────────────────────────────────────


@pytest.mark.unit
def test_legacy_store_migrates_additively_and_legacy_merges_fail_closed(tmp_path):
    db_path = str(tmp_path / "people.db")
    old = make_engine(db_path)
    keep = add(old, "Pell Arden", ["pell@example.com"])
    gone = add(old, "Pell Ardenne", ["ardenne@example.com"])
    c = conn(old)
    with c:
        storage.soft_delete_person(c, gone, keep, NOW_ISO)
        c.executescript(
            """
            DROP INDEX idx_merge_log_event_id; DROP INDEX idx_merge_log_undoes_seq;
            DROP INDEX idx_merge_log_into; DROP INDEX idx_merge_log_from;
            DROP TABLE merge_log;
            CREATE TABLE merge_log (
                seq INTEGER PRIMARY KEY AUTOINCREMENT,
                merged_from_canonical_id TEXT NOT NULL,
                merged_into_canonical_id TEXT NOT NULL,
                reason TEXT NOT NULL,
                merged_at TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL DEFAULT '',
                merge_type TEXT,
                confidence REAL,
                source_identifiers_snapshot TEXT
            );
            """
        )
        c.execute(
            "INSERT INTO merge_log (merged_from_canonical_id, merged_into_canonical_id, reason, "
            "merged_at, merge_type, confidence, source_identifiers_snapshot) "
            "VALUES (?, ?, 'old merge', ?, 'hard', 1.0, '[\"card-9\"]')",
            (gone, keep, NOW_ISO),
        )
    c.close()

    engine = make_engine(db_path)
    make_engine(db_path)  # the migration is idempotent

    (event,) = merge_events(engine)
    assert event["event_id"] == "legacy-1"
    assert (event["source"], event["snapshot_version"], event["pre_merge_snapshot_json"]) == (
        None, None, None,
    )
    indexes = {row[1] for row in conn(engine).execute("PRAGMA index_list(merge_log)")}
    assert {
        "idx_merge_log_event_id", "idx_merge_log_undoes_seq", "idx_merge_log_into",
        "idx_merge_log_from",
    } <= indexes

    (listed,) = engine.list_merges(keep)
    assert listed["event_id"] == "legacy-1"
    assert listed["identifiers_moved_count"] is None and listed["can_undo"] is False
    assert listed["absorbed"] == {"canonical_id": gone, "preferred_name": "Pell Ardenne"}
    (provenance,) = engine.get_person_merge_provenance(keep)
    assert provenance["summary"] == "Merged from 'Pell Ardenne' on 2026-01-15 (old merge)"
    (history,) = engine.get_merge_history_for_person(keep)
    assert history["contact_ids_snapshot"] == ["card-9"]
    assert (history["identifiers_moved"], history["can_undo"]) == (None, False)
    assert engine.merges_since(0) == [
        {"seq": 1, "event": "merge", "merged_from": gone, "merged_into": keep}
    ]
    (conflict,) = _assert_blocked(engine, "legacy-1", ["no_snapshot"])
    assert "split" in conflict["user_action"]

    # New merges on the migrated store are recorded in full and can be undone.
    other = add(engine, "P. Arden", ["p.arden@example.org"])
    event_id = merge(engine, keep, other)["merge_event_id"]
    undo(engine, event_id)
    assert live(engine, other)
