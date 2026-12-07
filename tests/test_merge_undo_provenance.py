"""Every merge path records one soft-delete merge event with a complete snapshot (test plan 1)."""

from __future__ import annotations

import pytest
from merge_undo_support import (
    NOW,
    add,
    assert_one,
    conn,
    identifier_rows,
    live,
    make_engine,
    merge,
    merge_events,
    signal,
    snapshot_of,
)

import universal_contacts.merge as merge_ops
from universal_contacts import storage
from universal_contacts.errors import MergeError, PersonNotFoundError
from universal_contacts.merge import MergeSnapshot
from universal_contacts.normalization import normalize as normalize_identifier
from universal_contacts.same_person import confirm_merge, preview_merge
from universal_contacts.schemas.identity import IdentifierType

NOW_ISO = NOW.isoformat()


def _person_row(engine, canonical_id):
    return conn(engine).execute(
        "SELECT is_active, merged_into_canonical_id, merged_at FROM persons WHERE id = ?",
        (canonical_id,),
    ).fetchone()


def _assert_soft_deleted(engine, absorbed, survivor):
    assert _person_row(engine, absorbed) == (0, survivor, NOW_ISO)
    assert not live(engine, absorbed)
    assert identifier_rows(engine, absorbed) == []


def _only_event(engine):
    (event,) = merge_events(engine)
    return event


@pytest.mark.unit
def test_confirmed_same_person_merge_records_token_and_snapshot():
    engine = make_engine()
    keep = add(engine, "Tov Brindle", ["tov@example.com"])
    gone = add(engine, "Tovias Brindle", ["tovias@example.org"], ["+15550100123"])
    moving = identifier_rows(engine, gone)
    token = preview_merge(engine, keep, gone)["confirmation_token"]

    result = confirm_merge(engine, keep, gone, token, source="cli")

    _assert_soft_deleted(engine, gone, keep)
    event = _only_event(engine)
    assert result["merge_event_id"] == event["event_id"]
    assert event["merged_from_canonical_id"] == gone
    assert event["merged_into_canonical_id"] == keep
    assert event["merge_type"] == "owner_correction"
    assert event["source"] == "cli"
    assert event["reason"] == "Owner confirmed these are the same person"
    assert event["confirmation_token"] == token
    assert event["snapshot_version"] == 1
    assert event["undoes_seq"] is None
    assert event["merged_at"] == NOW_ISO

    snapshot = MergeSnapshot.model_validate_json(event["pre_merge_snapshot_json"])
    assert snapshot.snapshot_version == 1
    assert snapshot.absorbed_person.canonical_id == gone
    assert snapshot.absorbed_person.preferred_name == "Tovias Brindle"
    assert snapshot.absorbed_person.is_active is True
    assert snapshot.survivor_pre_merge.canonical_id == keep
    assert snapshot.survivor_pre_merge.preferred_name == "Tov Brindle"
    assert [(i.seq, i.identifier_type, i.value, i.valid_from, i.valid_until) for i in
            snapshot.moved_identifiers] == moving
    assert [v.variant for v in snapshot.absorbed_name_variants] == ["Tovias Brindle"]
    assert [(d.variant, d.delta) for d in snapshot.carried_name_variant_deltas] == [
        ("Tovias Brindle", 1)
    ]
    # The identifier rows themselves moved: same seq, new holder.
    assert [row[0] for row in identifier_rows(engine, keep)][-2:] == [row[0] for row in moving]
    # The merge correction points at the event, so an audit reader can follow it.
    correction = conn(engine).execute(
        "SELECT correction_type, new_value FROM corrections WHERE correction_id = ?",
        (result["correction_id"],),
    ).fetchone()
    assert correction == ("merge", event["event_id"])


@pytest.mark.unit
def test_direct_owner_merge_has_no_token_and_marks_the_pair_question_merged():
    engine = make_engine()
    keep = add(engine, "Orrin Vale", ["orrin@example.com"])
    gone = add(engine, "Orrin Valewood", ["valewood@example.com"])
    third = add(engine, "Orla Vance", ["orla@example.com"])
    c = conn(engine)
    with c:
        merge_ops.queue_merge_candidate(c, keep, gone, 0.8, {"why": "names"}, NOW_ISO)
        merge_ops.queue_merge_candidate(c, gone, third, 0.7, {"why": "names"}, NOW_ISO)
    pair_id, third_id = (row["id"] for row in sorted(
        engine.get_pending_candidates(), key=lambda row: -row["score"]
    ))

    engine.merge_persons(keep, gone, "Same person, two cards", "import:crm")

    event = _only_event(engine)
    assert (event["merge_type"], event["source"], event["confirmation_token"]) == (
        "owner_correction", "import:crm", None,
    )
    assert event["confidence"] == 1.0
    assert sorted(
        (t["candidate_id"], t["previous_status"], t["new_status"])
        for t in snapshot_of(event)["affected_candidates"]
    ) == sorted([(pair_id, "pending", "merged"), (third_id, "pending", "superseded")])
    _assert_soft_deleted(engine, gone, keep)


@pytest.mark.unit
@pytest.mark.parametrize(
    ("accept", "expected_source", "token"),
    [
        (lambda e, cid: e.accept_merge(cid), "owner", None),
        (lambda e, cid: e.accept_merge(cid, source="mcp", confirmation_token="abc123"),
         "mcp", "abc123"),
        (lambda e, cid: merge_ops.accept_merge(conn(e), cid, "deep_dive", NOW_ISO), "auto", None),
    ],
    ids=["owner-default", "mcp-with-token", "deep-dive-auto"],
)
def test_candidate_acceptance_soft_deletes_and_names_its_source(accept, expected_source, token):
    engine = make_engine()
    first = add(engine, "Ysolde Marrow", ["ysolde@example.com"])
    second = add(engine, "Ysa Marrow", ["ysa@example.com"])
    c = conn(engine)
    with c:
        merge_ops.queue_merge_candidate(c, first, second, 0.81, {"why": "names"}, NOW_ISO)
    (candidate,) = engine.get_pending_candidates()
    candidate_id, score = candidate["id"], candidate["score"]

    with c:
        accept(engine, candidate_id)

    event = _only_event(engine)
    assert event["merge_type"] == "soft"
    assert event["source"] == expected_source
    assert event["confirmation_token"] == token
    assert event["confidence"] == pytest.approx(score)
    assert event["reason"] == f"accepted merge candidate {candidate_id}"
    assert event["snapshot_version"] == 1
    _assert_soft_deleted(engine, second, first)  # the oldest record survives
    assert storage.get_merge_candidate(c, candidate_id)["status"] == "accepted"
    assert snapshot_of(event)["affected_candidates"] == [
        {"candidate_id": candidate_id, "previous_status": "pending", "new_status": "accepted"}
    ]


@pytest.mark.unit
def test_automatic_hard_key_merge_records_one_event_per_absorbed_person():
    engine = make_engine()
    first = add(engine, "Zed Quill", ["zed@example.com"])
    second = add(engine, "Zedekiah Quill", [], ["+15550100199"])
    third = add(engine, "Z. Quill", ["zq@example.org"])

    winner = add(
        engine, "Zed Quill", ["zed@example.com", "zq@example.org"], ["+15550100199"],
        source="crm_export",
    )

    assert winner == first
    events = merge_events(engine)
    assert [(e["merged_from_canonical_id"], e["merged_into_canonical_id"]) for e in events] == [
        (second, first), (third, first),
    ]  # deterministic: oldest absorbed first
    for event, absorbed in zip(events, (second, third), strict=True):
        assert event["merge_type"] == "hard"
        assert event["source"] == "import:crm_export"
        assert event["reason"] == "identifier co-occurrence via crm_export"
        assert event["confirmation_token"] is None
        assert event["snapshot_version"] == 1
        MergeSnapshot.model_validate_json(event["pre_merge_snapshot_json"])
        _assert_soft_deleted(engine, absorbed, first)
    assert len({e["event_id"] for e in events}) == 2
    assert [m["merged_from"] for m in engine.merges_since(0)] == [second, third]


@pytest.mark.unit
def test_automatic_merge_leaves_a_vetoed_person_alone():
    engine = make_engine()
    first = add(engine, "Pell Arden", ["pell@example.com"])
    second = add(engine, "Pell Ardenne", ["ardenne@example.com"])
    third = add(engine, "P. Arden", ["p.arden@example.org"])
    engine.assert_fact("not_same", first, other_person_id=third)
    sig = signal("Pell Arden", emails=("pell@example.com",))
    pairs = [(ident, normalize_identifier(ident)) for ident in sig.identifiers]

    c = conn(engine)
    with c:
        winner = merge_ops.merge_persons(c, [first, second, third], sig, pairs, NOW_ISO)

    assert winner == first
    assert [e["merged_from_canonical_id"] for e in merge_events(engine)] == [second]
    assert live(engine, third) and not live(engine, second)


@pytest.mark.unit
def test_owner_fold_checks_vetoes_and_records_a_merge_event():
    engine = make_engine()
    owner = assert_one(
        engine, signal("Quenby Hollis", emails=("quenby@example.com",), cards=("card-owner",))
    )
    engine.confirm_owner(engine.resolve_reference(owner).canonical_id)
    assert_one(engine, signal("Ysolde Marrow", phones=("+15550100188",), cards=("card-other",)))

    # A self-stamp carrying an address only the owner holds lands on its own record (two
    # incompatible cards block the link) and is then folded into the owner.
    resolved = assert_one(
        engine,
        signal("Q. Hollis", emails=("quenby@example.com",), phones=("+15550100188",),
               source="apple_contacts", is_self=True),
    )
    stray = _only_event(engine)["merged_from_canonical_id"]

    assert resolved == owner
    event = _only_event(engine)
    assert (event["merge_type"], event["source"]) == ("owner_fold", "import:apple_contacts")
    assert event["reason"] == "owner self-signal via apple_contacts"
    assert event["confirmation_token"] is None
    assert snapshot_of(event)["absorbed_person"]["canonical_id"] == stray
    _assert_soft_deleted(engine, stray, owner)
    assert engine.merges_since(0) == [
        {"seq": 1, "event": "merge", "merged_from": stray, "merged_into": owner}
    ]

    # The owner said this other record is NOT them: a later self-signal never folds it in.
    other = add(engine, "Quentin Hollis", ["quentin@example.net"])
    engine.assert_fact("not_same", owner, other_person_id=other)
    resolved = assert_one(
        engine,
        signal("Quentin Hollis", emails=("quentin@example.net",), source="apple_contacts",
               is_self=True),
    )
    assert resolved == other
    assert live(engine, other)
    assert len(merge_events(engine)) == 1


@pytest.mark.unit
def test_snapshot_captures_names_vetoes_owner_facts_entity_kind_and_closed_tenure():
    engine = make_engine()
    keep = add(engine, "Fen Ashdown", ["fen@example.com"])
    gone = add(engine, "Fenwick Ashdown", ["fenwick@example.com", "fenny@example.net"])
    stranger = add(engine, "Fenella Ashby", ["fenella@example.com"])
    add(engine, "Fenwick Ashdown", ["fenwick@example.com"])  # the same name seen twice
    veto_fact_id = engine.assert_fact("not_same", gone, other_person_id=stranger)
    fact_id = engine.assert_fact("alias", gone, value="Wick")
    engine.assert_entity_kind(gone, "organization", "It is a shop", "test")
    engine.record_identifier_release(IdentifierType.email, "fenny@example.net", NOW, NOW)

    merge(engine, keep, gone)

    snapshot = snapshot_of(_only_event(engine))
    assert snapshot["absorbed_person"]["entity_kind"] == "organization"
    assert snapshot["absorbed_person"]["entity_kind_assertion"]["entity_kind"] == "organization"
    assert snapshot["absorbed_name_variants"][0]["variant"] == "Fenwick Ashdown"
    assert snapshot["absorbed_name_variants"][0]["observed_count"] == 2
    # The preferred name is already a variant: carried once, with its real count.
    assert snapshot["carried_name_variant_deltas"] == [{"variant": "Fenwick Ashdown", "delta": 2}]
    assert [(v["other_canonical_id"], v["vetoed_at"]) for v in snapshot["carried_vetoes"]] == [
        (stranger, NOW_ISO)
    ]
    assert sorted(snapshot["absorbed_owner_fact_ids"]) == sorted([veto_fact_id, fact_id])
    closed = [i for i in snapshot["moved_identifiers"] if i["valid_until"] is not None]
    assert [i["value"] for i in closed] == ["fenny@example.net"]
    assert storage.is_pair_vetoed(conn(engine), keep, stranger)


@pytest.mark.unit
def test_a_name_that_is_only_an_address_is_not_carried_as_a_name():
    engine = make_engine()
    keep = add(engine, "Lark Denby", ["lark@example.com"])
    gone = add(engine, "", ["handle-only@example.org"])
    c = conn(engine)
    with c:
        c.execute("DELETE FROM name_variants WHERE canonical_id = ?", (gone,))
    assert storage.get_person(c, gone)["preferred_name"] == "handle-only@example.org"

    engine.merge_persons(keep, gone, "Same person", "test")

    assert snapshot_of(_only_event(engine))["carried_name_variant_deltas"] == []
    assert [v["variant"] for v in storage.get_name_variants(c, keep)] == ["Lark Denby"]


@pytest.mark.unit
def test_execute_merge_refuses_invalid_pairs_and_writes_nothing():
    engine = make_engine()
    owner = add(engine, "Sundra Pell", ["sundra@example.com"])
    engine.confirm_owner(engine.resolve_reference(owner).canonical_id)
    a = add(engine, "Hollis Tarn", ["hollis@example.com"])
    b = add(engine, "Hollis Tarne", ["tarne@example.com"])
    gone = add(engine, "Hollis T.", ["ht@example.com"])
    engine.merge_persons(a, gone, "Same person", "test")
    engine.assert_fact("not_same", a, other_person_id=b)
    c = conn(engine)
    before = len(merge_events(engine))

    def attempt(survivor, absorbed, **kw):
        return merge_ops.execute_merge(
            c, survivor_id=survivor, absorbed_id=absorbed, reason="test", now=NOW_ISO,
            merge_type="owner_correction", source="test", **kw,
        )

    with pytest.raises(MergeError, match="themselves") as same:
        attempt(a, a)
    assert same.value.details["step"] == "execute_merge" and same.value.details["user_action"]
    with pytest.raises(PersonNotFoundError) as dead:
        attempt(a, gone)  # already merged away
    assert dead.value.details["canonical_id"] == gone and dead.value.details["user_action"]
    with pytest.raises(PersonNotFoundError):
        attempt(a, "00000000-0000-4000-8000-000000000000")
    with pytest.raises(PersonNotFoundError):
        attempt(a, "00000000-0000-4000-8000-000000000000", require_live=False)
    with pytest.raises(MergeError, match="owner must be the surviving"):
        attempt(a, owner)
    with pytest.raises(MergeError, match="veto") as vetoed:
        attempt(a, b)
    assert "override" in vetoed.value.details["user_action"]
    assert len(merge_events(engine)) == before
    assert live(engine, a) and live(engine, b) and live(engine, owner)
