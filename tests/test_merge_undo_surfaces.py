"""Merge provenance and undo over the engine API, MCP and the CLI (test plan 9)."""

from __future__ import annotations

import asyncio
import json

import pytest
from click.testing import CliRunner
from mcp.shared.memory import create_connected_server_and_client_session
from merge_undo_support import add, live, make_engine, merge, undo

from universal_contacts.cli import cli
from universal_contacts.errors import AmbiguousReferenceError, PersonNotFoundError
from universal_contacts.mcp_server import create_server

# ── engine ───────────────────────────────────────────────────────────────────


@pytest.mark.unit
def test_engine_lists_merges_and_person_provenance():
    engine = make_engine()
    a = add(engine, "Tov Brindle", ["tov@example.com"])
    b = add(engine, "Tovias Brindle", ["tovias@example.org"])
    c = add(engine, "T. Brindle", ["tb@example.com"])
    unrelated = add(engine, "Orla Vance", ["orla@example.com"])
    other = add(engine, "Orla Vanse", ["vanse@example.com"])
    first = merge(engine, b, c, source="cli")["merge_event_id"]      # C -> B
    second = merge(engine, a, b, source="mcp")["merge_event_id"]     # B -> A
    third = merge(engine, unrelated, other)["merge_event_id"]

    everything = engine.list_merges()
    assert [m["event_id"] for m in everything] == [third, second, first]  # newest first
    assert [m["event_id"] for m in engine.list_merges(limit=1)] == [third]
    lineage = engine.list_merges("tov@example.com")
    assert [m["event_id"] for m in lineage] == [second, first]
    assert lineage[0] == {
        "event_id": second,
        "seq": 2,
        "merge_type": "owner_correction",
        "source": "mcp",
        "reason": "Owner confirmed these are the same person",
        "merged_at": lineage[0]["merged_at"],
        "survivor": {"canonical_id": a, "preferred_name": "Tov Brindle"},
        "absorbed": {"canonical_id": b, "preferred_name": "Tovias Brindle"},
        "identifiers_moved_count": 2,
        "undone_by_event_id": None,
        "superseded_by_rebuild": False,
        "can_undo": True,
    }
    assert lineage[1]["can_undo"] is False  # blocked behind the later merge

    # Provenance on a person: only merges they were directly party to, in plain words.
    (direct,) = engine.get_person_merge_provenance(a)
    assert direct["direction"] == "absorbed"
    assert (direct["other_canonical_id"], direct["other_name"]) == (b, "Tovias Brindle")
    assert direct["summary"] == (
        "Merged from 'Tovias Brindle' on 2026-01-15 via mcp "
        "(Owner confirmed these are the same person)"
    )
    assert (direct["undone"], direct["can_undo"]) == (False, True)
    both = engine.get_person_merge_provenance(b)  # a merged-away person has provenance too
    assert [(p["direction"], p["other_name"]) for p in both] == [
        ("merged_into", "Tov Brindle"), ("absorbed", "T. Brindle"),
    ]
    assert both[0]["summary"].startswith("Merged into 'Tov Brindle' on 2026-01-15 via mcp")
    assert engine.get_person_merge_provenance(c)[0]["direction"] == "merged_into"

    undo(engine, second)
    (undone,) = engine.get_person_merge_provenance(a)
    assert undone["undone"] and not undone["can_undo"]
    assert undone["summary"].endswith("— undone")

    history = engine.get_merge_history_for_person(a)
    assert [(row["merge_type"], row["can_undo"]) for row in history] == [
        ("undo", False), ("owner_correction", False),
    ]
    assert history[1]["undone_by_event_id"] == history[0]["event_id"]
    assert history[1]["identifiers_moved"] == 2 and history[0]["identifiers_moved"] is None

    with pytest.raises(PersonNotFoundError):
        engine.list_merges("nobody@example.com")
    add(engine, "Orla Vance", ["second.orla@example.net"])
    with pytest.raises(AmbiguousReferenceError):
        engine.list_merges("Orla Vance")
    assert len(engine.list_merges(limit=0)) == 1  # the limit is clamped to 1..500
    assert len(engine.list_merges(limit=10_000)) == 3


# ── MCP ──────────────────────────────────────────────────────────────────────


@pytest.mark.unit
def test_mcp_provenance_preview_and_undo_with_typed_conflicts():
    async def exercise():
        engine = make_engine()
        server = create_server(engine)
        async with create_connected_server_and_client_session(server._mcp_server) as session:

            async def call(tool, **arguments):
                result = await session.call_tool(tool, arguments)
                assert not result.isError, result.content
                return result.structuredContent

            async def fails(tool, **arguments):
                result = await session.call_tool(tool, arguments)
                assert result.isError
                return json.loads(result.content[0].text.split(": ", 1)[1])

            a = (await call("add_contact", name="Dav Orlen", emails=["dav@example.com"]))[
                "canonical_id"
            ]
            b = (await call("add_contact", name="Davin Orlen", emails=["davin@example.org"]))[
                "canonical_id"
            ]
            proposal = await call("propose_merge", reference_a=a, reference_b=b)
            merged = await call(
                "merge_people", reference_a=a, reference_b=b,
                confirmation_token=proposal["confirmation_token"],
            )
            event_id = merged["merge_event_id"]

            person = await call("get_person", reference="dav@example.com")
            (provenance,) = person["merge_provenance"]
            assert provenance["event_id"] == event_id
            assert provenance["source"] == "mcp" and provenance["can_undo"]
            assert "Merged from 'Davin Orlen'" in provenance["summary"]

            listed = (await call("list_merges"))["result"]
            assert [m["event_id"] for m in listed] == [event_id]
            assert (await call("list_merges", reference=a, limit=5))["result"] == listed

            preview = await call("preview_undo", merge_event_id=event_id)
            assert preview["blocked"] is None
            assert preview["identifiers_returning"] == ["email:davin@example.org"]
            assert preview["restore_person"]["preferred_name"] == "Davin Orlen"

            stale = await fails("undo_merge", merge_event_id=event_id, confirmation_token="nope")
            assert stale["error"] == "MergeConfirmationError"
            assert stale["details"]["user_action"]
            missing = await fails("preview_undo", merge_event_id="no-such-event")
            assert missing["error"] == "MergeEventNotFoundError"
            assert missing["details"]["event_id"] == "no-such-event"
            assert missing["code"] == "MERGE_EVENT_NOT_FOUND_ERROR"
            # Next steps are in tool terms: an MCP client has no shell.
            assert "list_merges" in missing["details"]["user_action"]
            assert "universal-contacts" not in json.dumps(missing)

            result = await call(
                "undo_merge", merge_event_id=event_id,
                confirmation_token=preview["confirmation_token"], reason="Two people",
            )
            assert result["restored_canonical_id"] == b and result["veto_recorded"]
            assert live(engine, b)
            undo_event = engine.get_merge_history_for_person(a)[0]
            assert (undo_event["source"], undo_event["reason"]) == ("mcp", "Two people")

            # A refused undo reaches the agent with its codes and the blocking event.
            conflict = await fails("undo_merge", merge_event_id=event_id, confirmation_token="x")
            assert conflict["error"] == "UndoConflictError"
            assert conflict["details"]["codes"] == ["already_undone"]
            assert conflict["details"]["undone_by_event_id"] == result["undo_event_id"]
            assert conflict["details"]["conflicts"][0]["code"] == "already_undone"
            blocked = await call("preview_undo", merge_event_id=event_id)
            assert blocked["confirmation_token"] is None and blocked["blocked"]
            assert blocked["can_proceed"] is False

            # The undone pair is merged again only on an explicit override.
            refused = await call("propose_merge", reference_a=a, reference_b=b)
            assert refused["blocked"] and refused["confirmation_token"] is None
            assert refused["can_proceed"] is False and refused["veto_reasons"]
            assert "override_veto=true" in refused["user_action"]
            override = await call("propose_merge", reference_a=a, reference_b=b, override_veto=True)
            assert override["veto_override"]["reasons"]
            again = await call(
                "merge_people", reference_a=a, reference_b=b, override_veto=True,
                confirmation_token=override["confirmation_token"],
            )
            assert again["merge_event_id"] != event_id and not live(engine, b)

            # Accepting a review candidate over MCP names MCP as the source.
            c = (await call("add_contact", name="Ysolde Marrow", emails=["ysolde@example.com"]))[
                "canonical_id"
            ]
            await call("add_contact", name="Ysolde Marow", emails=["ysa@example.com"])
            (candidate,) = (await call("list_candidates"))["candidates"]
            candidate_id = candidate["candidate_id"]
            token = (await call("explain_match", candidate_id=candidate_id))["merge_preview"][
                "confirmation_token"
            ]
            receipt = await call(
                "accept_candidate", candidate_id=candidate_id, confirmation_token=token
            )
            assert receipt["canonical_id"] == c
            # The receipt carries what an undo needs: no second lookup.
            assert receipt["merge_event_id"] == engine.list_merges(c)[0]["event_id"]
            assert (await call("preview_undo", merge_event_id=receipt["merge_event_id"]))[
                "can_proceed"
            ]
            (accepted,) = engine.list_merges(c)
            assert (accepted["merge_type"], accepted["source"]) == ("soft", "mcp")

    asyncio.run(exercise())


# ── CLI ──────────────────────────────────────────────────────────────────────


def _cli(db, *args, user_input=None):
    return CliRunner().invoke(cli, ["--db", db, *args], input=user_input)


@pytest.mark.unit
def test_cli_merges_history_show_and_undo_merge(tmp_path):
    db = str(tmp_path / "people.db")
    engine = make_engine(db)
    assert "No merges recorded." in _cli(db, "merges").output
    a = add(engine, "Sorrel Wynn", ["sorrel@example.com"])
    b = add(engine, "Sorrel Wynne", ["wynne@example.com"], ["+15550100188"])
    event_id = merge(engine, a, b, source="cli")["merge_event_id"]

    listing = _cli(db, "merges")
    assert listing.exit_code == 0, listing.output
    assert f"{event_id}  2026-01-15  owner_correction  cli" in listing.output
    assert "active  [undoable]" in listing.output
    assert "Sorrel Wynne -> Sorrel Wynn  (Owner confirmed these are the same person)" in (
        listing.output
    )
    as_json = json.loads(_cli(db, "merges", "--person", "sorrel@example.com", "--json").output)
    assert [m["event_id"] for m in as_json] == [event_id]
    unknown = _cli(db, "merges", "--person", "nobody@example.com")
    assert unknown.exit_code != 0 and "Error" in unknown.output

    history = _cli(db, "history", "sorrel@example.com")  # by email, not only by ID
    assert history.exit_code == 0, history.output
    assert f"event: {event_id}  source: cli  [undoable]" in history.output
    assert "identifiers_moved: 2" in history.output
    absorbed_history = _cli(db, "history", b[:8])  # a merged-away person, by ID prefix
    assert absorbed_history.exit_code == 0 and "absorbed into" in absorbed_history.output
    history_json = json.loads(_cli(db, "history", a, "--json").output)
    assert history_json[0]["event_id"] == event_id and history_json[0]["can_undo"] is True

    shown = _cli(db, "show", a)
    assert "Merge provenance:" in shown.output
    assert "Merged from 'Sorrel Wynne' on 2026-01-15 via cli" in shown.output
    assert f"[{event_id}]" in shown.output
    shown_json = json.loads(_cli(db, "show", a, "--json").output)
    assert shown_json["merge_provenance"][0]["event_id"] == event_id

    declined = _cli(db, "undo-merge", event_id, user_input="n\n")
    assert declined.exit_code != 0 and "Not undone." in declined.output
    assert "Undo the merge of 'Sorrel Wynne' into 'Sorrel Wynn'" in declined.output
    assert "returns: email:wynne@example.com" in declined.output
    assert not live(make_engine(db), b)

    accepted = _cli(db, "undo-merge", event_id, "--reason", "Two people", user_input="y\n")
    assert accepted.exit_code == 0, accepted.output
    assert f"Undone. Restored {b} (2 identifier(s)); undo event " in accepted.output
    fresh = make_engine(db)
    assert live(fresh, b)
    undo_event = fresh.get_merge_history_for_person(a)[0]
    assert (undo_event["source"], undo_event["reason"]) == ("cli", "Two people")

    assert "undone" in _cli(db, "merges").output and "[undoable]" not in _cli(db, "merges").output
    undone_history = _cli(db, "history", a).output
    assert "[undone]" in undone_history and "source: cli\n" in undone_history
    assert "Merge provenance:" not in _cli(db, "show", b, "--json").output
    plain = add(make_engine(db), "Teo Ashby", ["teo@example.com"])
    assert "Merge provenance:" not in _cli(db, "show", plain).output

    again = _cli(db, "undo-merge", event_id, "--yes")
    assert again.exit_code != 0
    assert "Not undone: This merge was already undone." in again.output
    assert "already_undone: Nothing to do." in again.output
    missing = _cli(db, "undo-merge", "no-such-event", "--yes")
    assert missing.exit_code != 0 and "No merge event has this ID." in missing.output

    # The undone pair needs --override-veto to merge again; scripts get JSON back.
    refused = _cli(db, "same-person", a, b, "--yes")
    assert refused.exit_code != 0 and "different people" in refused.output
    remerged = _cli(db, "same-person", a, b, "--yes", "--json", "--override-veto")
    assert remerged.exit_code == 0, remerged.output
    second_event = json.loads(remerged.output)["merge_event_id"]
    scripted = _cli(db, "undo-merge", second_event, "--yes", "--json")
    assert scripted.exit_code == 0, scripted.output
    assert json.loads(scripted.output)["undone_event_id"] == second_event


@pytest.mark.unit
def test_cli_candidate_acceptance_names_the_cli_as_source(tmp_path):
    db = str(tmp_path / "people.db")
    engine = make_engine(db)
    first = add(engine, "Ysolde Marrow", ["ysolde@example.com"])
    add(engine, "Ysolde Marow", ["ysa@example.com"])
    third = add(engine, "Quenby Hollis", ["quenby@example.com"])
    add(engine, "Quenby Holliss", ["holliss@example.com"])
    by_person = {
        frozenset((c["a_canonical_id"], c["b_canonical_id"])): c["id"]
        for c in engine.get_pending_candidates()
    }
    ysolde = next(cid for pair, cid in by_person.items() if first in pair)
    quenby = next(cid for pair, cid in by_person.items() if third in pair)

    assert _cli(db, "accept", ysolde).exit_code == 0
    assert _cli(db, "merge", quenby, "--yes").exit_code == 0

    fresh = make_engine(db)
    for survivor in (first, third):
        (event,) = fresh.list_merges(survivor)
        assert (event["merge_type"], event["source"], event["can_undo"]) == ("soft", "cli", True)
