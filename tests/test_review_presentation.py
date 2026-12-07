"""Owner-language explanations, confidence words, grouping and error wording. Pure functions."""

from __future__ import annotations

import asyncio
import json

import pytest
from mcp.shared.memory import create_connected_server_and_client_session
from merge_undo_support import NOW, add, make_engine

from universal_contacts import matching, review
from universal_contacts.errors import PeopleError
from universal_contacts.file_contacts import import_contacts, preview_import
from universal_contacts.mcp_server import create_server
from universal_contacts.schemas.errors import OwnerNotSetError


def _line(family, level, weight, why="", **extra):
    return {"family": family, "level": level, "weight": weight, "why": why, **extra}


@pytest.mark.unit
@pytest.mark.parametrize(
    ("score", "expected"),
    [
        (0.97, {"percent": 97, "label": "very likely"}),
        (0.85, {"percent": 85, "label": "very likely"}),
        (0.849, {"percent": 85, "label": "likely"}),
        (0.6, {"percent": 60, "label": "likely"}),
        (0.2, {"percent": 20, "label": "unsure"}),
    ],
)
def test_confidence_is_a_percentage_and_a_word(score, expected):
    assert review.confidence(score) == expected


@pytest.mark.unit
def test_explanation_is_in_owner_language_strongest_first():
    base = matching.DEFAULT_MODEL.levels["name.exact_full_name"].weight
    reasons = {
        "evidence": [
            _line("city", "conflict", -0.4, "different cities"),
            _line("email", "same_small_domain", 2.6, "one mail domain held by 4 people"),
            _line("name", "exact_full_name", base + 3.0, "frequency adjustment"),
            _line("phone", "not_comparable", 0.0, "no number on both sides"),
            _line("title", "kinship_or_generation_mismatch", -6.0, "Jr. on one side"),
            _line("account", "same_handle", 3.0, "same handle", suppressed=True),
            "not a line",
        ]
    }
    explained = review.owner_explanation(reasons, 0.91)
    assert explained == {
        "confidence_percent": 91,
        "confidence_label": "very likely",
        "looks_like_owner": False,
        "headline": "Same full name, and it's a rare one; Same account on the same service.",
        "reasons_for": [
            "Same full name, and it's a rare one",
            "Same account on the same service",
            "Both at a 4-person company domain",
        ],
        "reasons_against": [
            "A family title such as Uncle or Jr. is on one record only — likely relatives",
            "Different cities",
        ],
        "notes": ["Some of this evidence repeats other evidence, so it is counted once."],
    }
    assert review.owner_explanation(reasons, 0.91) == explained  # deterministic
    assert "weight" not in json.dumps(explained) and "log" not in json.dumps(explained)


@pytest.mark.unit
def test_explanation_handles_common_names_unknown_levels_and_missing_evidence():
    base = matching.DEFAULT_MODEL.levels["name.exact_full_name"].weight
    common = review.owner_explanation(
        {"evidence": [_line("name", "exact_full_name", base - 2.0)], "looks_like_owner": True}, 0.5
    )
    assert common["reasons_for"] == [
        "This looks like you: your own name at a mail domain you already use",
        "Same full name, but it's a common one",
    ]
    assert common["looks_like_owner"] and common["confidence_label"] == "unsure"
    plain = review.owner_explanation({"evidence": [_line("name", "exact_full_name", base)]}, 0.9)
    assert plain["reasons_for"] == ["Same full name"]
    counted_without_a_count = review.owner_explanation(
        {"evidence": [_line("email", "same_large_domain", 0.5, "a shared mail domain")]}, 0.7
    )
    assert counted_without_a_count["reasons_for"] == [
        "Both at the same company domain, which many people share"
    ]
    # A level added to the scorer later keeps the scorer's words until it gets a sentence here.
    future = review.owner_explanation(
        {"evidence": [_line("school", "same_class", 1.0, "same graduating class"),
                      _line("school", "other", -1.0)]},
        0.7,
    )
    assert future["reasons_for"] == ["Same graduating class"]
    assert future["reasons_against"] == ["school.other"]
    legacy = review.owner_explanation({"name": 0.8}, 0.8)  # a row from before evidence lines
    assert legacy["reasons_for"] == [] and legacy["reasons_against"] == []
    assert legacy["headline"] == "No detailed evidence was recorded for this suggestion."


@pytest.mark.unit
def test_chained_pairs_group_in_queue_order():
    rows = [
        {"id": "1", "a_canonical_id": "a", "b_canonical_id": "b"},
        {"id": "2", "a_canonical_id": "x", "b_canonical_id": "y"},
        {"id": "3", "a_canonical_id": "c", "b_canonical_id": "b"},
        {"id": "4", "a_canonical_id": "c", "b_canonical_id": "d"},
    ]
    groups = review.cluster_candidates(rows)
    assert [[row["id"] for row in group] for group in groups] == [["1", "3", "4"], ["2"]]
    assert review.cluster_candidates([]) == []


@pytest.mark.unit
def test_candidate_ids_resolve_from_a_unique_prefix_and_cards_survive_a_missing_record():
    engine = make_engine()
    add(engine, "Ysolde Marrow", ["ysolde@example.com"])
    add(engine, "Ysolde Marow", ["ysa@example.com"])
    (row,) = engine.get_pending_candidates()
    assert review.resolve_candidate_id(engine, row["id"][:8]) == row["id"]
    assert review.resolve_candidate_id(engine, row["id"][:7]) == row["id"][:7]  # too short
    assert review.resolve_candidate_id(engine, "zzzzzzzz") == "zzzzzzzz"
    view = review.candidate_view(engine, {**row, "b_canonical_id": "gone", "reasons": None})
    assert view["person_b"]["preferred_name"] == "(record no longer available)"
    assert view["person_b"]["sources"] == [] and view["reasons"] == {}
    assert view["person_a"]["preferred_name"].startswith("Ysolde ")


@pytest.mark.unit
def test_errors_are_worded_for_the_surface_that_shows_them():
    error = OwnerNotSetError(
        "No owner is confirmed.",
        details={
            "user_action": "Run `universal-contacts whoami`, then "
            "`universal-contacts set-owner <id> --confirm`.",
            "fix_commands": ["universal-contacts whoami"],
            "conflicts": [{"code": "x", "user_action": "See `universal-contacts merges`."}],
        },
    )
    for_agent = review.error_payload(error, "mcp")
    assert for_agent["error"] == "OwnerNotSetError" and for_agent["code"] == "OWNER_NOT_SET"
    assert for_agent["details"]["user_action"] == "Run get_status, then set_owner(reference)."
    assert for_agent["details"]["conflicts"][0]["user_action"] == "See list_merges."
    assert "fix_commands" not in for_agent["details"]  # an MCP client has no shell
    for_owner = review.error_payload(error, "cli", "ucontacts")
    assert for_owner["details"]["user_action"] == (
        "Run `ucontacts whoami`, then `ucontacts set-owner <id> --yes`."
    )
    assert for_owner["details"]["fix_commands"] == ["universal-contacts whoami"]
    bare = review.error_payload(PeopleError("Something was wrong."), "mcp")
    assert bare["details"] == {"user_action": "Check the arguments and try again."}


@pytest.mark.unit
def test_import_refusals_name_the_row_and_the_fix_and_a_preview_writes_nothing():
    engine = make_engine()
    add(engine, "Ysolde Marrow", ["ysolde@example.com"])

    def refused(content, format="json"):
        with pytest.raises(PeopleError) as caught:
            import_contacts(
                engine, content, format, source="file", now=NOW, default_phone_region="US"
            )
        return caught.value

    phone = refused('[{"name": "Ok", "emails": ["ok@example.com"]}, {"phones": ["12"]}]')
    assert str(phone) == "Contact 2 has an unparseable phone number."
    assert phone.details["row"] == 2 and phone.details["step"] == "import"
    assert "international format" in phone.details["user_action"]
    assert "now US" in phone.details["user_action"] and "12" not in phone.details["user_action"]
    assert "--phone-region" not in review.error_payload(phone, "mcp")["details"]["user_action"]
    assert "--phone-region" in review.error_payload(phone, "cli")["details"]["user_action"]
    email = refused('[{"emails": ["nope"]}]')
    assert email.details["row"] == 1 and "name@domain" in email.details["user_action"]
    empty = refused('[{"name": "Nobody"}]')
    assert empty.details["row"] == 1 and "Add an email or phone" in empty.details["user_action"]
    assert refused("{}").details["user_action"].startswith("Check the file")
    assert refused("name\nOnly Name\n", "csv").details["row"] is None
    assert refused("{not json").details["user_action"].startswith("Check the file")
    with pytest.raises(PeopleError) as unnamed:
        import_contacts(engine, "[]", "json", source=" ", now=NOW, default_phone_region="US")
    assert unnamed.value.details["user_action"]
    assert engine.health()["person_count"] == 1  # nothing partial was written

    content = '[{"emails": ["ysolde@example.com"]}, {"emails": ["new@example.com"]}]'
    preview = preview_import(engine, content, "json", now=NOW, default_phone_region="US")
    assert preview == {"dry_run": True, "records": 2, "would_match_existing": 1, "would_create": 1}
    assert engine.health()["person_count"] == 1
    with pytest.raises(PeopleError):
        preview_import(engine, '[{"emails": ["nope"]}]', "json", now=NOW, default_phone_region="US")


@pytest.mark.unit
def test_mcp_agent_loop_find_explain_confirm_merge_undo():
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

            first = (await call("add_contact", name="Ysolde Marrow", emails=["y@example.com"]))[
                "canonical_id"
            ]
            await call("add_contact", name="Ysolde Marow", emails=["ysa@example.com"])
            assert (await call("get_status"))["pending_candidates"] == 1

            # find → explain → (owner confirms) → merge → undo, with no ID looked up elsewhere
            (candidate,) = (await call("list_candidates"))["candidates"]
            names = {candidate[side]["preferred_name"] for side in ("person_a", "person_b")}
            assert names == {"Ysolde Marrow", "Ysolde Marow"}
            explained = await call("explain_match", candidate_id=candidate["candidate_id"])
            assert explained["owner_explanation"]["reasons_for"][0].startswith("Same name apart")
            assert explained["reasons"]["evidence"]  # structured evidence beside it
            assert explained["candidate_id"] == explained["id"] == candidate["candidate_id"]
            receipt = await call(
                "accept_candidate",
                candidate_id=candidate["candidate_id"],
                confirmation_token=explained["merge_preview"]["confirmation_token"],
            )
            assert receipt["canonical_id"] == first
            undo = await call("preview_undo", merge_event_id=receipt["merge_event_id"])
            assert undo["can_proceed"] is True
            undone = await call(
                "undo_merge",
                merge_event_id=receipt["merge_event_id"],
                confirmation_token=undo["confirmation_token"],
            )
            assert undone["restored_canonical_id"] == receipt["merged_canonical_id"]

            # A decided candidate, an unknown one, and a refused merge each say what to do next.
            decided = await fails(
                "accept_candidate", candidate_id=candidate["candidate_id"], confirmation_token="x"
            )
            assert decided["error"] == "InvalidCandidateStateError"
            assert decided["details"]["user_action"] == "List the open suggestions."
            unknown = await fails("reject_candidate", candidate_id="no-such")
            assert unknown["error"] == "CandidateNotFoundError" and unknown["code"]
            refused = await call(
                "propose_merge", reference_a=first, reference_b=receipt["merged_canonical_id"]
            )
            assert refused["can_proceed"] is False and refused["veto_reasons"]
            same = await call("propose_merge", reference_a=first, reference_b=first)
            assert same["can_proceed"] is False and same["user_action"] == "Nothing to merge."

            # The owner overrides and names the merged person in the same step.
            override = await call(
                "propose_merge",
                reference_a=first,
                reference_b=receipt["merged_canonical_id"],
                override_veto=True,
            )
            assert override["can_proceed"] is True
            merged = await call(
                "merge_people",
                reference_a=first,
                reference_b=receipt["merged_canonical_id"],
                confirmation_token=override["confirmation_token"],
                override_veto=True,
                preferred_name="Ysolde A. Marrow",
            )
            assert merged["merge_event_id"]
            person = (await call("get_person", reference=first))["person"]
            assert person["preferred_name"] == "Ysolde A. Marrow"

    asyncio.run(exercise())
