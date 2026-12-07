"""Hardening of merge provenance and undo: clock, tokens, vetoes, rebuilds, the downstream feed.

Synthetic data only; real engines throughout.
"""

from __future__ import annotations

from uuid import UUID

import pytest
from merge_undo_support import (
    LATER,
    NOW,
    add,
    assert_one,
    conn,
    make_engine,
    merge,
    merge_events,
    signal,
    undo,
)

from universal_contacts import storage
from universal_contacts.schemas.ids import CanonicalID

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


# ── Finding 8: no rebuild path deletes merge provenance ──────────────────────────


def _ledger(engine) -> dict[str, list[tuple]]:
    """Every provenance row a rebuild must keep, exactly as stored."""
    c = conn(engine)
    return {
        table: [tuple(row) for row in c.execute(f"SELECT * FROM {table} ORDER BY rowid")]
        for table in ("merge_log", "merge_veto", "veto_pairs", "corrections")
    }


def _history(engine) -> tuple[str, str, str]:
    """An owner merge, a standing automatic merge and an undone automatic merge."""
    a = assert_one(engine, signal("Hollis Tarn", emails=("hollis@example.com",), cards=("c-h1",)))
    b = assert_one(engine, signal("Hollis Tarne", emails=("tarne@example.com",), cards=("c-h2",)))
    owner_event = merge(engine, a, b)["merge_event_id"]
    c_id = add(engine, "Sundra Pell", ["sundra@example.com"])
    add(engine, "S. Pell", [], ["+15550100166"])
    add(engine, "Sundra Pell", ["sundra@example.com"], ["+15550100166"])  # automatic merge
    auto_event = engine.list_merges(c_id)[0]["event_id"]
    e = assert_one(engine, signal("Orrin Vale", emails=("orrin@example.com",), cards=("c-o1",)))
    assert_one(engine, signal("O. Vale", phones=("+15550100177",), cards=("c-o2",)))
    add(engine, "Orrin Vale", ["orrin@example.com"], ["+15550100177"])  # automatic merge
    undone_event = engine.list_merges(e)[0]["event_id"]
    undo(engine, undone_event)
    return owner_event, auto_event, undone_event


def _assert_ledger_kept(before: dict[str, list[tuple]], after: dict[str, list[tuple]]) -> None:
    for table, rows in before.items():
        assert after[table][: len(rows)] == rows, f"{table} lost or rewrote history"


@pytest.mark.unit
def test_projection_reset_keeps_every_merge_event_veto_and_snapshot():
    engine = make_engine()
    owner_event, auto_event, undone_event = _history(engine)
    before = _ledger(engine)
    assert before["merge_veto"], "the undo recorded a source-record veto"

    engine.project_identities(reset=True)

    after = _ledger(engine)
    _assert_ledger_kept(before, after)
    events = {m["event_id"]: m for m in engine.list_merges(limit=100)}
    # Every merge recorded before the rebuild is still listed, marked as belonging to the
    # store as it was before the rebuild; the replay's own merges come after the marker.
    for event_id in (owner_event, auto_event, undone_event):
        assert events[event_id]["superseded_by_rebuild"] is True
        assert events[event_id]["can_undo"] is False
        (conflict,) = engine.preview_undo(event_id)["conflicts"][:1]
        assert conflict["code"] in ("already_undone", "superseded_by_rebuild")
    assert engine.preview_undo(owner_event)["conflicts"][0]["code"] == "superseded_by_rebuild"
    rederived = [m for m in events.values() if not m["superseded_by_rebuild"]]
    assert rederived and {m["merge_type"] for m in rederived} == {"hard"}
    added = merge_events(engine)[len(before["merge_log"]) :]
    assert [e["merge_type"] for e in added][:1] == ["rebuild"]
    assert [e["merge_type"] for e in added].count("rebuild") == 1
    # A correction never points at a missing event.
    c = conn(engine)
    dangling = c.execute(
        "SELECT COUNT(*) FROM corrections WHERE correction_type = 'undo_merge' AND ("
        "old_value NOT IN (SELECT event_id FROM merge_log) "
        "OR new_value NOT IN (SELECT event_id FROM merge_log))"
    ).fetchone()[0]
    assert dangling == 0


@pytest.mark.unit
def test_cli_rebuild_keeps_merge_events_undos_and_vetoes(tmp_path):
    from click.testing import CliRunner

    from universal_contacts.cli import cli

    db = str(tmp_path / "people.db")
    engine = make_engine(db)
    _history(engine)
    before = _ledger(engine)
    conn(engine).commit()

    result = CliRunner().invoke(cli, ["rebuild", "--yes", "--db", db])

    assert result.exit_code == 0, result.output
    assert "Merge history, vetoes and corrections were kept." in result.output
    after = _ledger(engine)
    _assert_ledger_kept(before, after)
    assert after["merge_veto"] == before["merge_veto"]
    assert after["veto_pairs"] == before["veto_pairs"]
    assert after["corrections"] == before["corrections"]
    c = conn(engine)
    assert storage.count_persons(c) == 0
    assert c.execute("SELECT COUNT(*) FROM identity_projection_state").fetchone()[0] == 0
    assert c.execute("SELECT merge_type FROM merge_log ORDER BY seq DESC").fetchone()[0] == "rebuild"
    # Merges from before the rebuild are listed as history, never as merges still in force.
    listing = CliRunner().invoke(cli, ["merges", "--db", db]).output
    assert "  before rebuild" in listing
    assert "  active" not in listing


# ── Finding 7: vetoes and owner facts survive a projection rebuild ───────────────


def _holder(engine, email: str) -> str:
    holder = storage.open_identifier_holder(conn(engine), "email", email)
    assert holder is not None, email
    return holder


@pytest.mark.unit
def test_undo_veto_between_cardless_records_survives_a_projection_rebuild():
    engine = make_engine()
    first = add(engine, "Zed Quill", ["zed@example.com"])
    add(engine, "Zedekiah Quill", ["zedekiah@example.org"])
    linking = signal(
        "Zed Quill", emails=("zed@example.com", "zedekiah@example.org"), source="crm_export"
    )
    assert assert_one(engine, linking) == first  # automatic hard-key merge
    undo(engine, engine.list_merges(first)[0]["event_id"], reason="Cousins")

    engine.project_identities(reset=True)

    # The replay minted new records and met the same linking signal again.
    new_first, new_second = _holder(engine, "zed@example.com"), _holder(engine, "zedekiah@example.org")
    assert new_first != new_second, "the rebuild re-merged a pair the owner separated"
    c = conn(engine)
    assert storage.is_pair_vetoed(c, new_first, new_second)
    # The veto is bound to the rebuilt records, reason included.
    standing = storage.get_veto_pair(c, new_first, new_second)
    assert standing is not None and "Cousins" in standing["reason"]
    # The vetoed link names two claimants: the record joins neither, it stands alone.
    assert assert_one(engine, linking) not in (new_first, new_second)
    assert _holder(engine, "zed@example.com") != _holder(engine, "zedekiah@example.org")
    # A second rebuild is no different.
    engine.project_identities(reset=True)
    assert _holder(engine, "zed@example.com") != _holder(engine, "zedekiah@example.org")


@pytest.mark.unit
def test_owner_distinct_person_fact_survives_a_projection_rebuild():
    from universal_contacts.same_person import preview_merge

    engine = make_engine()
    a = add(engine, "Perrin Aldous", ["perrin@example.com"])
    b = add(engine, "Perrin Aldous", [], ["+15550100142"])
    engine.assert_fact("not_same", a, other_person_id=b, reason="Father and son")
    # A later source claims both the address and the number for one record.
    linking = signal("Perrin Aldous", emails=("perrin@example.com",), phones=("+15550100142",))
    assert_one(engine, linking)

    engine.project_identities(reset=True)

    c = conn(engine)
    new_a = _holder(engine, "perrin@example.com")
    new_b = storage.open_identifier_holder(c, "phone_e164", "+15550100142")
    assert new_b is not None and new_a != new_b
    assert storage.person_pair_blocked(c, new_a, new_b)
    refused = preview_merge(engine, new_a, new_b)
    assert refused["blocked"] and refused["confirmation_token"] is None
    assert "Father and son" in storage.pair_veto_reasons(c, new_a, new_b)


@pytest.mark.unit
def test_confirmed_owner_stays_confirmed_through_a_projection_rebuild():
    engine = make_engine()
    owner = assert_one(engine, signal("Ada Quorn", emails=("ada@example.com",)))
    engine.confirm_owner(CanonicalID(value=UUID(owner)), NOW)
    assert engine.get_owner_source() == "user_confirmed"

    engine.project_identities(reset=True)

    rebuilt = _holder(engine, "ada@example.com")
    assert rebuilt != owner
    assert str(engine.get_confirmed_owner()) == rebuilt
    assert storage.get_owner_confirmation(conn(engine)) == (rebuilt, NOW_ISO)


@pytest.mark.unit
def test_confirmed_owner_with_nothing_to_replay_is_reported_not_guessed(caplog):
    engine = make_engine()
    c = conn(engine)
    with c:
        storage.create_person(c, "11111111-1111-4111-8111-111111111111", "Solo Owner", NOW_ISO)
        storage.set_owner(
            c, "11111111-1111-4111-8111-111111111111", source="user_confirmed", confirmed_at=NOW_ISO
        )
    add(engine, "Someone Else", ["someone@example.com"])

    with caplog.at_level("WARNING", logger="universal_contacts"):
        engine.project_identities(reset=True)

    # No record holds the confirmed owner's keys, so nobody is silently promoted.
    assert engine.get_confirmed_owner() is None
    (record,) = [r for r in caplog.records if r.message == "owner_decisions_rebound_after_rebuild"]
    assert record.confirmed_owner_rebound is False


@pytest.mark.unit
def test_rebinding_key_vetoes_reports_what_it_could_not_bind():
    engine = make_engine()
    a = add(engine, "Linnea Vasko", ["linnea@example.com", "l.vasko@example.org"])
    b = add(engine, "Linnea Vaskó", ["linnea.v@example.net"])
    c = conn(engine)
    with c:
        storage.record_key_veto(c, a, b, "Namesakes", NOW_ISO)
        storage.insert_veto_pair(
            c, "key:email:linnea@example.com", "key:email:nobody@example.com", NOW_ISO, "gone"
        )
        storage.insert_veto_pair(
            c, "key:email:linnea@example.com", "key:email:l.vasko@example.org", NOW_ISO, "one"
        )
        assert storage.is_pair_vetoed(c, b, a) and not storage.get_veto_pair(c, a, b)
        counts = storage.rebind_key_vetoes(c, LATER.isoformat())

    # Two key pairs name the same two people: one canonical veto, written once.
    assert counts == {"bound": 1, "unbound": 1, "same_person": 1}
    assert storage.get_veto_pair(c, a, b) == {"reason": "Namesakes", "vetoed_at": NOW_ISO}
    assert storage.pair_veto_reasons(c, a, b) == ["Namesakes"]


# ── Finding 10: the downstream feed carries the reversal ─────────────────────────


class _Consumer:
    """A downstream store that keeps its own ``merged-away -> survivor`` redirects."""

    def __init__(self) -> None:
        self.redirects: dict[str, str] = {}
        self.watermark = 0

    def poll(self, engine) -> list[dict]:
        events = engine.merges_since(self.watermark)
        for event in events:
            assert event["seq"] > self.watermark  # strictly ascending
            if event["event"] == "merge":
                self.redirects[event["merged_from"]] = event["merged_into"]
            elif event["event"] == "undo":
                assert self.redirects.pop(event["restored"]) == event["survivor"]
            else:
                assert event == {"seq": event["seq"], "event": "rebuild"}
                self.redirects.clear()
            self.watermark = event["seq"]
        return events


@pytest.mark.unit
def test_merge_feed_emits_the_reversal_so_every_consumer_converges():
    engine = make_engine()
    incremental = _Consumer()
    a = add(engine, "Fenna Brightwater", ["fenna@example.com"])
    b = add(engine, "Fenna Brightwatter", ["fenna.b@example.org"])
    c_id = add(engine, "Osric Dunmere", ["osric@example.com"])
    d = add(engine, "Osric Dunmeer", ["osric.d@example.org"])
    first = merge(engine, a, b)
    incremental.poll(engine)
    merge(engine, c_id, d)
    incremental.poll(engine)
    assert incremental.redirects == {b: a, d: c_id}

    undone = undo(engine, first["merge_event_id"])

    (reversal,) = incremental.poll(engine)
    merge_seq = next(m["seq"] for m in engine.list_merges() if m["event_id"] == first["merge_event_id"])
    assert reversal == {
        "seq": reversal["seq"],
        "event": "undo",
        "undoes_seq": merge_seq,
        "restored": b,
        "survivor": a,
    }
    assert undone["restored_canonical_id"] == b
    assert incremental.redirects == {d: c_id}
    # A consumer starting from nothing never applies the undone merge, so needs no reversal.
    fresh = _Consumer()
    assert [e["event"] for e in fresh.poll(engine)] == ["merge"]
    assert fresh.redirects == incremental.redirects
    # One that had read the merge but polls from an older watermark sees neither half twice.
    assert engine.merges_since(reversal["seq"]) == []

    # A rebuild re-creates every record: both consumers are told to start over.
    add(engine, "Wyn Aldery", ["wyn@example.com"])
    add(engine, "W. Aldery", [], ["+15550100123"])
    add(engine, "Wyn Aldery", ["wyn@example.com"], ["+15550100123"])  # automatic merge
    engine.project_identities(reset=True)
    events = incremental.poll(engine)
    assert [e["event"] for e in events] == ["rebuild", "merge"]
    assert len(incremental.redirects) == 1
    late = _Consumer()
    late.poll(engine)
    assert late.redirects == incremental.redirects
    assert late.watermark == incremental.watermark


# ── Finding 13: the undo token binds to everything the preview shows ─────────────


@pytest.mark.unit
def test_undo_token_is_void_once_the_previewed_plan_changes():
    from universal_contacts.errors import MergeConfirmationError
    from universal_contacts.schemas.identity import IdentifierType

    engine = make_engine()
    keep = add(engine, "Calla Wren", ["calla@example.com", "calla.old@example.net"])
    gone = add(engine, "Calla Wrenn", ["wrenn@example.org"])
    event_id = merge(engine, keep, gone)["merge_event_id"]
    first = engine.preview_undo(event_id)
    assert "email:calla.old@example.net" in first["survivor_identifiers_remaining"]

    # The survivor gives up one of its own addresses: the preview now shows something else.
    engine.record_identifier_release(IdentifierType.email, "calla.old@example.net", LATER, LATER)
    second = engine.preview_undo(event_id)
    assert "email:calla.old@example.net" not in second["survivor_identifiers_remaining"]

    assert second["confirmation_token"] != first["confirmation_token"]
    with pytest.raises(MergeConfirmationError):
        engine.undo_merge(event_id, first["confirmation_token"], source="test")
    assert not storage.is_live_person(conn(engine), gone)
    engine.undo_merge(event_id, second["confirmation_token"], source="test")
    assert storage.is_live_person(conn(engine), gone)


@pytest.mark.unit
def test_undo_preview_reads_one_consistent_state():
    """The preview runs inside one read transaction, or inside the caller's own."""
    engine = make_engine()
    keep = add(engine, "Calla Wren", ["calla@example.com"])
    gone = add(engine, "Calla Wrenn", ["wrenn@example.org"])
    event_id = merge(engine, keep, gone)["merge_event_id"]
    c = conn(engine)
    statements: list[str] = []
    c.set_trace_callback(statements.append)
    outside = engine.preview_undo(event_id)
    c.set_trace_callback(None)
    assert statements[0] == "BEGIN" and statements[-1] == "ROLLBACK"
    assert not c.in_transaction

    c.execute("BEGIN")
    inside = engine.preview_undo(event_id)
    assert c.in_transaction  # the caller's transaction is left alone
    c.rollback()
    assert inside == outside


# ── Finding 14: the candidate-merge token is verified under the write lock ───────


def _mcp_merge(engine, candidate_id: str, token: str):
    import asyncio

    from mcp.shared.memory import create_connected_server_and_client_session

    from universal_contacts.mcp_server import create_server

    async def run():
        server = create_server(engine)
        async with create_connected_server_and_client_session(server._mcp_server) as session:
            return await session.call_tool(
                "merge", {"candidate_id": candidate_id, "confirmation_token": token}
            )

    return asyncio.run(run())


def _candidate_pair(engine) -> tuple[str, str, str]:
    a = add(engine, "Ysolde Marrow", ["ysolde@example.com"])
    b = add(engine, "Ysolde Marow", ["ysa@example.com"])
    (candidate,) = engine.get_pending_candidates()
    return a, b, str(candidate["id"])


@pytest.mark.unit
def test_mcp_candidate_merge_rechecks_its_token_under_the_write_lock(tmp_path):
    from universal_contacts.same_person import preview_merge

    db = str(tmp_path / "people.db")
    engine = make_engine(db)
    a, b, candidate_id = _candidate_pair(engine)
    token = preview_merge(engine, a, b)["confirmation_token"]
    other = make_engine(db)  # a second connection: another process using the same store
    c = conn(engine)
    raced: list[str] = []

    def race(statement: str) -> None:
        # The MCP tool has checked the token and is about to take its write lock.
        if statement == "BEGIN IMMEDIATE" and not raced:
            raced.append(statement)
            other.set_preferred_name(b, "Somebody Else Entirely")

    c.set_trace_callback(race)
    result = _mcp_merge(engine, candidate_id, token)
    c.set_trace_callback(None)

    assert raced, "the race was never staged"
    assert result.isError and "MergeConfirmationError" in result.content[0].text
    assert storage.is_live_person(c, a) and storage.is_live_person(c, b)
    assert engine.explain_match(candidate_id)["status"] == "pending"
    assert merge_events(engine) == []
    # With a fresh preview of the renamed record the same candidate merges.
    fresh = preview_merge(engine, a, b)["confirmation_token"]
    assert not _mcp_merge(engine, candidate_id, fresh).isError


@pytest.mark.unit
def test_candidate_merge_keeps_the_survivor_the_preview_named():
    from universal_contacts.same_person import preview_merge

    engine = make_engine()
    a, b, candidate_id = _candidate_pair(engine)
    c = conn(engine)
    with c:
        # ``b`` is the older record as an instant, though its timestamp sorts later as text.
        c.execute("UPDATE persons SET created_at = '2026-01-15T12:00:00+00:00' WHERE id = ?", (a,))
        c.execute("UPDATE persons SET created_at = '2026-01-15T13:30:00+02:00' WHERE id = ?", (b,))
    preview = preview_merge(engine, a, b)
    assert preview["keep"]["canonical_id"] == b

    result = _mcp_merge(engine, candidate_id, preview["confirmation_token"])

    assert not result.isError, result.content
    assert result.structuredContent["canonical_id"] == b
    assert storage.is_live_person(c, b) and not storage.is_live_person(c, a)


# ── Finding 15: the snapshot covers what the merging import itself changed ───────


def _import_merge(engine) -> tuple[str, str, str]:
    """A contact card that links two records, and renames the survivor in the same import."""
    keep = assert_one(engine, signal("Robin Tannery", emails=("robin@example.com",), source="ics"))
    gone = assert_one(engine, signal("Bob Tannery", emails=("bob.t@example.org",), source="ics"))
    card = signal(
        "Bob Tannery",
        emails=("robin@example.com", "bob.t@example.org"),
        phones=("+15550100177",),
        cards=("CARD-1",),
        source="apple_contacts",
    )
    assert assert_one(engine, card) == keep
    (event,) = merge_events(engine)
    return keep, gone, event["event_id"]


def _name(engine, canonical_id: str) -> str:
    return storage.get_person(conn(engine), canonical_id)["preferred_name"]


@pytest.mark.unit
def test_undo_reverses_the_rename_made_by_the_import_that_merged():
    engine = make_engine()
    keep, gone, event_id = _import_merge(engine)
    assert _name(engine, keep) == "Bob Tannery"  # the card's name landed on the survivor

    preview = engine.preview_undo(event_id)
    assert preview["survivor_name_after_undo"] == "Robin Tannery"
    assert preview["import_added_identifiers_staying"] == [
        "apple_contact_id:CARD-1",
        "phone_e164:+15550100177",
    ]
    engine.undo_merge(event_id, preview["confirmation_token"], source="test")

    assert _name(engine, keep) == "Robin Tannery"
    assert _name(engine, gone) == "Bob Tannery"
    assert [p.preferred_name for p in engine.search("Robin Tannery")] == ["Robin Tannery"]
    assert {p.preferred_name for p in engine.search("Tannery")} == {"Robin Tannery", "Bob Tannery"}


@pytest.mark.unit
def test_undo_keeps_a_survivor_name_chosen_after_the_merge():
    engine = make_engine()
    keep, gone, event_id = _import_merge(engine)
    engine.set_preferred_name(keep, "Robin T. (work)")

    preview = engine.preview_undo(event_id)
    assert preview["survivor_name_after_undo"] == "Robin T. (work)"
    engine.undo_merge(event_id, preview["confirmation_token"], source="test")

    assert _name(engine, keep) == "Robin T. (work)"
    assert _name(engine, gone) == "Bob Tannery"


@pytest.mark.unit
def test_undo_keeps_the_import_name_the_owner_then_confirmed():
    engine = make_engine()
    keep, _gone, event_id = _import_merge(engine)
    # The owner asserts the very same name: it is theirs now, not the import's.
    engine.correct_person(keep, "preferred_name", "Bob Tannery", "that is his name", "test")

    preview = engine.preview_undo(event_id)
    assert preview["survivor_name_after_undo"] == "Bob Tannery"
    engine.undo_merge(event_id, preview["confirmation_token"], source="test")
    assert _name(engine, keep) == "Bob Tannery"


@pytest.mark.unit
def test_owner_merge_records_no_import_effects():
    engine = make_engine()
    keep = add(engine, "Calla Wren", ["calla@example.com"])
    gone = add(engine, "Calla Wrenn", ["wrenn@example.org"])
    event_id = merge(engine, keep, gone)["merge_event_id"]
    preview = engine.preview_undo(event_id)
    assert preview["survivor_name_after_undo"] == "Calla Wren"
    assert preview["import_added_identifiers_staying"] == []


@pytest.mark.unit
def test_undo_checks_each_moved_identifier_still_says_what_the_snapshot_says():
    engine = make_engine()
    keep = add(engine, "Calla Wren", ["calla@example.com"])
    gone = add(engine, "Calla Wrenn", ["wrenn@example.org"], ["+15550100188"])
    event_id = merge(engine, keep, gone)["merge_event_id"]
    c = conn(engine)

    # Re-keying (a normalization fix of the same value) is not a different identifier.
    with c:
        c.execute(
            "UPDATE identifiers SET normalized_value = '15550100188' WHERE value = '+15550100188'"
        )
    preview = engine.preview_undo(event_id)
    assert preview["blocked"] is None and preview["identifiers_rekeyed"] == 1

    # A row that now holds another value is not what the merge moved: no exact undo.
    with c:
        c.execute("UPDATE identifiers SET value = '+15550100199' WHERE value = '+15550100188'")
    blocked = engine.preview_undo(event_id)
    assert [conflict["code"] for conflict in blocked["conflicts"]] == ["identifier_changed"]
    assert blocked["confirmation_token"] is None
