"""The interactive `review` loop and the commands around it. Synthetic data only."""

from __future__ import annotations

import json

import click
import pytest
from click.testing import CliRunner
from merge_undo_support import NOW, add, conn, live, make_engine

from universal_contacts import storage
from universal_contacts.cli import _fail, _prog, cli
from universal_contacts.errors import (
    CandidateNotFoundError,
    InvalidCandidateStateError,
    MergeConfirmationError,
    UndoConflictError,
)

_EVIDENCE = {
    "evidence": [
        {"family": "name", "level": "typo_one_component", "weight": 5.3, "why": "close names"},
        {"family": "phone", "level": "conflict", "weight": -1.2, "why": "numbers differ"},
    ]
}


def _cli(db, *args, keys=None):
    return CliRunner().invoke(cli, ["--db", db, *args], input=keys)


def _candidate(engine, candidate_id, a, b, score, reasons=None):
    with conn(engine) as connection:
        storage.insert_merge_candidate(
            connection,
            candidate_id,
            a,
            b,
            score,
            _EVIDENCE if reasons is None else reasons,
            NOW.isoformat(),
        )
    return candidate_id


def _status(db, candidate_id):
    return make_engine(db).explain_match(candidate_id)["status"]


@pytest.fixture
def store(tmp_path):
    """Two unrelated pairs: Ysolde (0.90) and Quenby (0.70)."""
    db = str(tmp_path / "people.db")
    engine = make_engine(db)
    ids = {
        "ysolde": add(engine, "Ysolde Marrow", ["ysolde@example.com"], ["+15550100141"]),
        "ysa": add(engine, "Ysa Marrow", ["ysa@example.org"], source="mail"),
        "quenby": add(engine, "Quenby Hollis", ["quenby@example.com"]),
        "quen": add(engine, "Quenby Holliss", ["holliss@example.org"]),
    }
    for row in engine.get_pending_candidates():  # only the hand-made suggestions below
        engine.reject_merge(row["id"])
    _candidate(engine, "cand-ysolde-0001", ids["ysolde"], ids["ysa"], 0.9)
    _candidate(engine, "cand-quenby-0001", ids["quenby"], ids["quen"], 0.7)
    return db, ids


# ── the loop ─────────────────────────────────────────────────────────────────


@pytest.mark.unit
def test_review_shows_both_records_explains_and_merges_with_one_key(store):
    db, ids = store
    result = _cli(db, "review", keys="x?mq")
    assert result.exit_code == 0, result.output
    out = result.output
    assert "── 2 records, 1 more suggestion(s) after this ──" in out
    # Both records side by side: names, identifiers with their source, sources, short IDs.
    assert "  Ysolde Marrow                       Ysa Marrow" in out
    assert "email: ysolde@example.com (test)" in out and "email: ysa@example.org (mail)" in out
    assert "sources: test" in out and f"id: {ids['ysa'][:8]}" in out
    assert "Confidence: 90% very likely" in out
    assert "  + Same name apart from a small spelling difference" in out
    assert "  - Different phone numbers" in out
    assert "Merge 'Ysa Marrow' into 'Ysolde Marrow': 1 identifier(s) move" in out
    assert "[m] same person, merge  [d] not the same  [s] skip" in out
    assert '[n] merge, name it "Ysa Marrow"  [?] details  [q] quit: ' in out
    assert "Press one of: m d s n ? q" in out  # 'x' is not a choice
    assert "name.typo_one_component  weight +5.30  close names" in out  # '?' shows the evidence
    assert "Merged into Ysolde Marrow [" in out
    event_id = make_engine(db).list_merges(ids["ysolde"])[0]["event_id"]
    assert f"To undo: universal-contacts undo-merge {event_id}" in out
    assert "[u] undo last merge" in out  # offered at the next question
    assert "Merged 1, marked 0 as different, skipped 0. 1 suggestion(s) left." in out
    assert "See or undo merges: universal-contacts merges" in out
    fresh = make_engine(db)
    assert not live(fresh, ids["ysa"])
    (event,) = fresh.list_merges(ids["ysolde"])
    assert (event["merge_type"], event["source"], event["can_undo"]) == ("soft", "cli", True)
    assert _status(db, "cand-quenby-0001") == "pending"


@pytest.mark.unit
def test_review_reject_skip_and_the_other_name(store):
    db, ids = store
    result = _cli(db, "review", keys="ns")
    assert result.exit_code == 0, result.output
    assert "Merged into Ysa Marrow [" in result.output
    assert "Skipped. It comes back after the suggestions you have not seen." in result.output
    assert "Merged 1, marked 0 as different, skipped 1. 1 suggestion(s) left." in result.output
    fresh = make_engine(db)
    assert fresh.resolve_reference(ids["ysolde"]).preferred_name == "Ysa Marrow"
    assert _status(db, "cand-quenby-0001") == "asked"  # skipped: still open, asked again later
    assert [row["id"] for row in fresh.get_deferred_candidates()] == ["cand-quenby-0001"]

    listed = _cli(db, "candidates")
    assert "[cand-que]  70% likely  Quenby Hollis ↔ Quenby Holliss" in listed.output
    assert "(skipped earlier)" in listed.output

    again = _cli(db, "review", keys="d")
    assert "Marked as different people. They will not be suggested again." in again.output
    assert "Merged 0, marked 1 as different, skipped 0. 0 suggestion(s) left." in again.output
    assert _status(db, "cand-quenby-0001") == "rejected"
    assert _cli(db, "review").output.strip() == "Nothing to review."


@pytest.mark.unit
def test_review_quit_end_of_input_and_undo(store):
    db, ids = store
    quit_now = _cli(db, "review", keys="q")
    assert "Merged 0, marked 0 as different, skipped 0. 2 suggestion(s) left." in quit_now.output
    assert _cli(db, "review", keys="").exit_code == 0  # no input: stops, never spins
    assert _status(db, "cand-ysolde-0001") == "pending"

    undone = _cli(db, "review", keys="muq")
    assert undone.exit_code == 0, undone.output
    assert "Undone. Those two are now marked as different people;" in undone.output
    assert "`universal-contacts same-person A B --override-veto`" in undone.output
    assert "Merged 0, marked 0 as different, skipped 0. 1 suggestion(s) left." in undone.output
    assert undone.output.count("Quenby Hollis") >= 2  # the question comes back after the undo
    assert live(make_engine(db), ids["ysa"])


@pytest.mark.unit
def test_review_groups_chained_records_into_one_decision(tmp_path):
    db = str(tmp_path / "people.db")
    engine = make_engine(db)
    owner = add(engine, "Calla Pryce", ["calla@example.com"])
    second = add(engine, "Calla Price", ["callap@example.org"], source="mail")
    third = add(engine, "C. Pryce", [f"calla{n}@example.net" for n in range(7)])
    for row in engine.get_pending_candidates():
        engine.reject_merge(row["id"])
    engine.confirm_owner(engine.resolve_reference(owner).canonical_id)
    _candidate(engine, "cand-chain-0001", owner, second, 0.8, {"looks_like_owner": True})
    _candidate(engine, "cand-chain-0002", second, third, 0.5, {})

    listing = json.loads(_cli(db, "review", "--json").output)
    assert [[view["candidate_id"] for view in group] for group in listing] == [
        ["cand-chain-0001", "cand-chain-0002"]
    ]
    assert listing[0][0]["person_a"]["is_owner"] and listing[0][0]["looks_like_owner"]
    assert "[cand-cha]  80% likely  [you?]  Calla Pryce" in _cli(db, "candidates").output
    assert len(json.loads(_cli(db, "candidates", "--owner-only", "--json").output)) == 1
    assert len(json.loads(_cli(db, "candidates", "--min-score", "0.6", "--json").output)) == 1
    assert len(json.loads(_cli(db, "candidates", "--limit", "1", "--json").output)) == 1

    result = _cli(db, "review", keys="?m")
    assert result.exit_code == 0, result.output
    out = result.output
    assert "── 3 records, 0 more suggestion(s) after this ──" in out
    assert "  1. Calla Pryce  [you]" in out and "  3. C. Pryce" in out
    assert "     ... and 1 more" in out  # a long record is cut, not dumped
    assert "  Calla Pryce ↔ Calla Price: 80% likely — This looks like you" in out
    assert (
        "  Calla Price ↔ C. Pryce: 50% unsure — "
        "No detailed evidence was recorded for this suggestion.\n"
    ) in out
    assert "[m] all one person, merge  [d] all different  [p] pair by pair  [s] skip" in out
    assert "Confidence: 80% likely  (this looks like you)" in out  # '?'
    assert "  note: No detailed evidence was recorded for this suggestion." in out
    assert out.count("To undo: universal-contacts undo-merge ") == 2  # one undoable step each
    assert "Merged Calla Price into Calla Pryce." in out
    assert "Merged 1, marked 0 as different, skipped 0. 0 suggestion(s) left." in out
    fresh = make_engine(db)
    assert live(fresh, owner) and not live(fresh, second) and not live(fresh, third)
    assert len(fresh.resolve_reference(owner).identifiers) == 9


@pytest.mark.unit
@pytest.mark.parametrize(
    ("keys", "statuses", "summary"),
    [
        ("d", ["rejected", "rejected"], "Merged 0, marked 1 as different, skipped 0."),
        ("s", ["asked", "asked"], "Merged 0, marked 0 as different, skipped 1."),
        # Pair by pair: merging the first retires the second, which is then not asked.
        ("pm", ["accepted", "superseded"], "Merged 1, marked 0 as different, skipped 0."),
    ],
)
def test_review_group_other_decisions(tmp_path, keys, statuses, summary):
    db = str(tmp_path / "people.db")
    engine = make_engine(db)
    first = add(engine, "Dorrin Vale", ["dorrin@example.com"])
    second = add(engine, "Dorin Vale", ["dorin@example.org"])
    third = add(engine, "Dorrinn Vale", ["dorrinn@example.net"])
    for row in engine.get_pending_candidates():
        engine.reject_merge(row["id"])
    _candidate(engine, "cand-group-0001", second, first, 0.8)
    _candidate(engine, "cand-group-0002", second, third, 0.6)
    result = _cli(db, "review", keys=keys)
    assert result.exit_code == 0, result.output
    assert summary in result.output
    assert [_status(db, f"cand-group-000{n}") for n in (1, 2)] == statuses


@pytest.mark.unit
def test_review_never_half_merges_a_group_with_a_vetoed_pair(tmp_path):
    db = str(tmp_path / "people.db")
    engine = make_engine(db)
    first = add(engine, "Dorrin Vale", ["dorrin@example.com"])
    second = add(engine, "Dorin Vale", ["dorin@example.org"])
    third = add(engine, "Dorrinn Vale", ["dorrinn@example.net"])
    for row in engine.get_pending_candidates():
        engine.reject_merge(row["id"])
    # The owner already said the first and third are different people.
    engine.assert_fact("not_same", first, other_person_id=third, source="test")
    _candidate(engine, "cand-group-0001", second, first, 0.8)
    _candidate(engine, "cand-group-0002", second, third, 0.6)
    result = _cli(db, "review", keys="mq")
    assert result.exit_code == 0, result.output
    assert "You marked two of these as different people earlier" in result.output
    assert "[m] all one person" not in result.output
    assert "Press one of: d p s ? q" in result.output  # 'm' is not offered
    fresh = make_engine(db)
    assert all(live(fresh, person) for person in (first, second, third))


@pytest.mark.unit
def test_review_reports_a_refused_merge_and_carries_on(store, monkeypatch):
    db, ids = store

    def changed_meanwhile(*_args, **_kwargs):
        # Another process changed a record between the question and the answer.
        raise MergeConfirmationError(
            "This candidate changed since the preview. Nothing was merged.",
            details={"user_action": "Call explain_match again."},
        )

    monkeypatch.setattr("universal_contacts.review.accept_candidate", changed_meanwhile)
    result = _cli(db, "review", keys="md")
    assert result.exit_code == 0, result.output
    assert "Not done: This candidate changed since the preview. Nothing was merged. Try again." in (
        result.output
    )
    assert "Merged 0, marked 1 as different, skipped 0. 1 suggestion(s) left." in result.output
    assert live(make_engine(db), ids["ysa"])


# ── candidates / explain / merge / veto ──────────────────────────────────────


@pytest.mark.unit
def test_explain_shows_records_reasons_and_next_commands(store):
    db, ids = store
    text = _cli(db, "explain", "cand-yso")  # a short ID
    assert text.exit_code == 0, text.output
    assert "Ysolde Marrow" in text.output and "Confidence: 90% very likely" in text.output
    assert "Scorer evidence:" not in text.output
    assert "Same person: universal-contacts merge cand-yso" in text.output
    assert "Not the same: universal-contacts veto cand-yso" in text.output
    assert "Scorer evidence:" in _cli(db, "explain", "cand-ysolde-0001", "--verbose").output

    view = json.loads(_cli(db, "explain", "cand-ysolde-0001", "--json").output)
    assert view["owner_explanation"] == {
        "confidence_percent": 90,
        "confidence_label": "very likely",
        "looks_like_owner": False,
        "headline": "Same name apart from a small spelling difference.",
        "reasons_for": ["Same name apart from a small spelling difference"],
        "reasons_against": ["Different phone numbers"],
        "notes": [],
    }
    assert view["reasons"] == _EVIDENCE  # the structured evidence stays beside it
    assert view["person_b"]["canonical_id"] == ids["ysa"]

    assert _cli(db, "veto", "cand-ysolde-0001").exit_code == 0
    assert "Already decided: rejected." in _cli(db, "explain", "cand-ysolde-0001").output
    missing = _cli(db, "explain", "nope", "--json")
    assert missing.exit_code == 1
    assert json.loads(missing.output)["error"] == "CandidateNotFoundError"


@pytest.mark.unit
def test_merge_asks_first_and_supports_dry_run_and_a_name(store):
    db, ids = store
    dry = _cli(db, "merge", "cand-ysolde-0001", "--dry-run")
    assert dry.output.strip().startswith("Merge 'Ysa Marrow' into 'Ysolde Marrow':")
    as_json = json.loads(_cli(db, "merge", "cand-ysolde-0001", "--dry-run", "--json").output)
    assert as_json["dry_run"] is True and as_json["confirmation_token"]
    unconfirmed = _cli(db, "merge", "cand-ysolde-0001", "--json")
    assert unconfirmed.exit_code == 1
    assert json.loads(unconfirmed.output)["code"] == "CONFIRMATION_REQUIRED"

    declined = _cli(db, "merge", "cand-ysolde-0001", keys="n\n")
    assert declined.exit_code == 1 and "Not merged." in declined.output
    assert "Confidence: 90% very likely" in declined.output  # shown before the question
    assert live(make_engine(db), ids["ysa"])

    merged = _cli(db, "merge", "cand-ysolde-0001", "--name", "Ysolde A. Marrow", keys="y\n")
    assert merged.exit_code == 0, merged.output
    assert "Merged into Ysolde A. Marrow [" in merged.output
    assert make_engine(db).resolve_reference(ids["ysolde"]).preferred_name == "Ysolde A. Marrow"


@pytest.mark.unit
def test_veto_many_and_below_a_score(store):
    db, _ids = store
    preview = _cli(db, "veto", "--below", "0.8", "--dry-run")
    assert "  Quenby Hollis ↔ Quenby Holliss  [cand-que]  70% likely" in preview.output
    assert "Would mark 1 pair(s) as different people." in preview.output
    assert json.loads(_cli(db, "veto", "--below", "0.8", "--dry-run", "--json").output) == {
        "dry_run": True,
        "candidate_ids": ["cand-quenby-0001"],
    }
    declined = _cli(db, "veto", "--below", "0.8", keys="n\n")
    assert declined.exit_code == 1 and "Nothing rejected." in declined.output
    assert _status(db, "cand-quenby-0001") == "pending"
    nothing = _cli(db, "veto", "--below", "0.1")
    assert nothing.exit_code == 0 and "Marked 0 pair(s) as different people." in nothing.output

    both = _cli(db, "veto", "cand-ysolde-0001", "--below", "0.95", "--yes", "--json")
    assert json.loads(both.output) == {
        "status": "rejected",
        "candidate_ids": ["cand-ysolde-0001", "cand-quenby-0001"],
    }
    assert _status(db, "cand-quenby-0001") == "rejected"


# ── help, shared options, engine ─────────────────────────────────────────────


@pytest.mark.unit
def test_help_lists_everyday_commands_by_task_and_maintenance_lists_the_rest():
    out = CliRunner().invoke(cli, ["--help"]).output
    for heading in (
        "Bring contacts in and out:",
        "Find people:",
        "Review duplicates:",
        "Undo and correct:",
        "Housekeeping:",
    ):
        assert heading in out
    listed = {
        line.split()[0] for line in out.splitlines() if line.startswith("  ") and line[2] != " "
    }
    assert {"review", "merge", "veto", "undo-merge", "import", "whois", "maintenance"} <= listed
    assert not {"reclaim", "rescore-candidates", "review-queue", "accept", "resolve"} & listed
    assert "Other:" not in out

    upkeep = CliRunner().invoke(cli, ["maintenance"])
    assert upkeep.exit_code == 0
    for name in ("reclaim", "rescore-candidates", "review-queue", "accept", "reject", "resolve"):
        assert f"  {name} " in upkeep.output
    assert "Run one as: universal-contacts COMMAND --help" in upkeep.output
    for name in ("reclaim", "accept", "resolve"):  # hidden, never removed
        assert CliRunner().invoke(cli, [name, "--help"]).exit_code == 0

    @cli.command("host-extra")
    def host_extra() -> None:
        """A command a host application adds."""

    try:
        extended = CliRunner().invoke(cli, ["--help"]).output
        assert "Other:\n  host-extra  A command a host application adds." in extended
    finally:
        del cli.commands["host-extra"]
    assert _prog() == "ucontacts"  # outside a command


@pytest.mark.unit
def test_every_command_takes_db_before_or_after_its_name(store):
    db, _ids = store
    for name, command in cli.commands.items():
        assert any(param.name in ("db_path", "db") for param in command.params), name
    for args in (["health", "--db", db, "--json"], ["--db", db, "health", "--json"]):
        result = CliRunner().invoke(cli, args)
        assert result.exit_code == 0, result.output
        assert json.loads(result.output)["person_count"] == 4


@pytest.mark.unit
def test_engine_defers_only_open_candidates(store):
    db, _ids = store
    engine = make_engine(db)
    engine.defer_candidate("cand-quenby-0001")
    assert [row["id"] for row in engine.get_pending_candidates()] == ["cand-ysolde-0001"]
    assert [row["id"] for row in engine.get_deferred_candidates()] == ["cand-quenby-0001"]
    engine.defer_candidate("cand-quenby-0001")  # skipping twice is fine
    engine.reject_merge("cand-quenby-0001")  # a skipped suggestion can still be decided
    with pytest.raises(InvalidCandidateStateError) as caught:
        engine.defer_candidate("cand-quenby-0001")
    assert caught.value.details["user_action"]
    with pytest.raises(CandidateNotFoundError):
        engine.defer_candidate("no-such-candidate")


# ── previews, confirmations and errors on the other commands ─────────────────


@pytest.mark.unit
def test_pair_with_one_name_has_no_rename_key_and_notes_are_shown(tmp_path):
    db = str(tmp_path / "people.db")
    engine = make_engine(db)
    add(engine, "Merrit Lowe", ["merrit@example.com"])
    add(engine, "Merrit Lowe", ["lowe@example.org"])
    (suggested,) = engine.get_pending_candidates()  # the scorer's own suggestion
    out = _cli(db, "review", keys="q").output
    assert "[n] merge" not in out and "  + Same full name" in out
    first = add(engine, "Corwin Thale", ["corwin@example.com"])
    second = add(engine, "Kerwin Dale", ["kerwin@example.org"])
    _candidate(engine, "cand-corwin-0001", first, second, 0.4, {})
    explained = _cli(db, "explain", "cand-corwin-0001").output
    assert "Confidence: 40% unsure" in explained
    assert "  note: No detailed evidence was recorded for this suggestion." in explained
    assert suggested["id"] in _cli(db, "candidates", "--json").output


@pytest.mark.unit
def test_same_person_previews_names_and_explains_an_earlier_veto(store):
    db, ids = store
    dry = _cli(db, "same-person", ids["quenby"], ids["quen"], "--dry-run")
    assert dry.exit_code == 0 and "Merge 'Quenby Holliss' into 'Quenby Hollis'" in dry.output
    assert "moves: email:holliss@example.org" in dry.output
    as_json = json.loads(
        _cli(db, "same-person", ids["quenby"], ids["quen"], "--dry-run", "--json").output
    )
    assert as_json["dry_run"] is True and live(make_engine(db), ids["quen"])

    merged = _cli(db, "same-person", ids["quenby"], ids["quen"], "--yes", "--name", "Q. Hollis")
    assert merged.exit_code == 0, merged.output
    assert "Merged into Q. Hollis [" in merged.output
    assert "To undo: universal-contacts undo-merge " in merged.output
    event_id = merged.output.strip().rsplit(" ", 1)[1]

    preview = _cli(db, "undo-merge", event_id, "--dry-run")
    assert preview.exit_code == 0 and "returns: email:holliss@example.org" in preview.output
    assert json.loads(_cli(db, "undo-merge", event_id, "--dry-run", "--json").output)["dry_run"]
    assert not live(make_engine(db), ids["quen"])  # a dry run undoes nothing
    assert _cli(db, "undo-merge", event_id, "--yes").exit_code == 0
    blocked = _cli(db, "undo-merge", event_id, "--yes", "--json")
    assert blocked.exit_code == 1
    assert json.loads(blocked.output)["blocked"] == "This merge was already undone."

    # The un-merged pair is now vetoed: the refusal says why and how to go on.
    refused = _cli(db, "same-person", ids["quenby"], ids["quen"], "--yes")
    assert refused.exit_code == 1
    assert "Not merged: " in refused.output and "Earlier decision: " in refused.output
    assert "Next step: Re-run with --override-veto to merge them anyway." in refused.output
    error = json.loads(
        _cli(db, "same-person", ids["quenby"], ids["quen"], "--yes", "--json").output
    )
    assert error["error"] == "MergeError" and error["details"]["veto_reasons"]
    same = _cli(db, "same-person", ids["quenby"], ids["quenby"], "--yes")
    assert same.exit_code == 1 and "Next step: Nothing to merge." in same.output


@pytest.mark.unit
def test_rebuild_previews_and_confirms(store):
    db, _ids = store
    dry = _cli(db, "rebuild", "--dry-run")
    assert dry.output.strip() == (
        "Dry run. This will delete 4 persons and 5 identifiers. "
        "Merge history, vetoes and corrections are kept."
    )
    assert json.loads(_cli(db, "rebuild", "--dry-run", "--json").output) == {
        "dry_run": True,
        "persons": 4,
        "identifiers": 5,
    }
    asked = _cli(db, "rebuild", keys="n\n")
    assert "Tip: snapshot first with: sqlite3 " in asked.output and "Aborted." in asked.output
    assert json.loads(_cli(db, "rebuild", "--json").output)["code"] == "CONFIRMATION_REQUIRED"
    assert make_engine(db).health()["person_count"] == 4
    done = json.loads(_cli(db, "rebuild", "--yes", "--json").output)
    assert done == {"deleted": {"persons": 4, "identifiers": 5}}
    assert make_engine(db).health()["person_count"] == 0


@pytest.mark.unit
def test_errors_name_the_next_step(store, tmp_path):
    db, ids = store
    unknown = _cli(db, "correct", "nobody@example.com", "preferred_name", "Anyone")
    assert unknown.exit_code == 1 and "Next step: Search for the person" in unknown.output
    garbled = tmp_path / "contacts.csv"
    garbled.write_bytes(b"name,email\n\xff\xfe\xff,broken\n")
    unreadable = _cli(db, "import", str(garbled))
    assert unreadable.exit_code == 1 and "Error: " in unreadable.output

    conflict = UndoConflictError(
        "This merge cannot be undone.",
        details={
            "user_action": "Run `universal-contacts merges`.",
            "conflicts": [
                {"code": "later_merge", "message": "A later merge.", "user_action": "Undo it."}
            ],
        },
    )
    with pytest.raises(click.ClickException) as shown:
        _fail(conflict)
    assert shown.value.message == (
        "This merge cannot be undone.\n"
        "  later_merge: A later merge. Undo it.\n"
        "Next step: Run `ucontacts merges`."  # worded for the program the owner runs
    )
    bare = make_engine(db)
    with conn(bare) as connection:
        connection.execute(
            "INSERT INTO persons (id, preferred_name, created_at, updated_at) VALUES (?, ?, ?, ?)",
            ("dddddddd-4444-4444-8444-dddddddddddd", "Bare Record", *[NOW.isoformat()] * 2),
        )
    shown_bare = _cli(db, "show", "dddddddd")
    assert shown_bare.exit_code == 0 and "Identifier rows" not in shown_bare.output
    assert "Identifier rows (for `split --identifier-rows`):" in _cli(db, "show", ids["ysa"]).output


@pytest.mark.unit
def test_whois_with_nothing_to_look_up_finds_nobody(store):
    db, _ids = store
    blank = _cli(db, "whois", "  ")
    assert blank.exit_code == 1 and "No person found for:" in blank.output
    accent_only = _cli(db, "whois", "́", "--json")  # folds to nothing
    assert accent_only.exit_code == 1
    assert json.loads(accent_only.output) == {"error": "No person found for: ́"}
    assert storage._lookup_first_name(None) == "" and storage._lookup_fold(None) == ""
