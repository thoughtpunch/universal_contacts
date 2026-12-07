"""Behavioural coverage for ``resolution.py`` branches the scenario suites do not reach.

Every test drives real resolution code against an in-memory ``PeopleEngine`` store with
synthetic records (invented rare names, ``*.example`` domains) and asserts the persisted
outcome: which canonical a signal lands on, merge-log rows, review candidates, vetoes.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from uuid import uuid4

import pytest

from universal_contacts import matching, resolution, storage
from universal_contacts.engine import PeopleEngine
from universal_contacts.schemas.evidence import IdentitySignal
from universal_contacts.schemas.identity import (
    IdentifierType,
    IdentityName,
    IdentityNameKind,
    PersonSummary,
)
from universal_contacts.schemas.ids import CanonicalID
from universal_contacts.testing.factories import make_identifier, make_identity_signal
from universal_contacts.testing.mocks import FakeLLM

pytestmark = pytest.mark.unit

NOW = datetime(2026, 8, 26, 12, 0, 0, tzinfo=UTC)
NOW_S = NOW.isoformat()
JUNE = datetime(2026, 6, 1, tzinfo=UTC)
JULY = datetime(2026, 7, 1, tzinfo=UTC)
AUGUST = datetime(2026, 8, 1, tzinfo=UTC)

E = IdentifierType.email
CE = IdentifierType.calendar_email
P = IdentifierType.phone_e164
URL = IdentifierType.url
CN = IdentifierType.apple_contact_id
ORG = IdentifierType.org
DEPT = IdentifierType.department

RARE = "Zephyrine Quillfeather"
RARE_NEAR = "Zephyrine Quillfeathers"  # soft score 0.40 + ~0.44 → review band, below 0.85


def _engine() -> PeopleEngine:
    engine = PeopleEngine(db_path=":memory:", now=NOW)
    engine.initialize()
    return engine


def _sig(
    idents: list[tuple[IdentifierType, str]],
    name: str | None = None,
    *,
    source: str = "test_source",
    observed_at: datetime = NOW,
    name_source: str | None = None,
    kind: IdentityNameKind = IdentityNameKind.display_name,
) -> IdentitySignal:
    identifiers = [
        make_identifier(v, identifier_type=t, source=source, observed_at=observed_at)
        for t, v in idents
    ]
    display = (
        IdentityName(value=name, source=name_source or source, confidence=0.9, kind=kind)
        if name is not None
        else None
    )
    return make_identity_signal(
        identifiers,
        display_name=display,
        source=source,
        co_occurrence_context="coverage",
        observed_at=observed_at,
    )


def _process(engine: PeopleEngine, signal: IdentitySignal) -> str:
    conn = engine._conn_or_raise()
    with conn:
        return resolution.process_signal(conn, signal, NOW_S, fts_available=engine._fts_available)


def _live_ids(engine: PeopleEngine) -> set[str]:
    conn = engine._conn_or_raise()
    return {
        str(r[0]) for r in conn.execute("SELECT id FROM persons WHERE COALESCE(is_active, 1) = 1")
    }


def _candidates(engine: PeopleEngine) -> list[dict[str, object]]:
    conn = engine._conn_or_raise()
    rows = conn.execute(
        "SELECT a_canonical_id, b_canonical_id, status, reasons, evidence_log "
        "FROM merge_candidates ORDER BY created_at, rowid"
    ).fetchall()
    return [
        {
            "a": str(r[0]),
            "b": str(r[1]),
            "status": str(r[2]),
            "reasons": json.loads(r[3]) if r[3] else {},
            "evidence": json.loads(r[4]) if r[4] else [],
        }
        for r in rows
    ]


def _merge_events(engine: PeopleEngine) -> int:
    """Merge provenance rows written so far: a soft path must never add one."""
    conn = engine._conn_or_raise()
    return int(conn.execute("SELECT COUNT(*) FROM merge_log").fetchone()[0])


def _veto_cards(engine: PeopleEngine, a: str, b: str) -> None:
    conn = engine._conn_or_raise()
    with conn:
        storage.insert_veto_pair(conn, a, b, NOW_S, "distinct cards")


# ── pure helpers ──────────────────────────────────────────────────────────────


def test_deep_dive_backoff_ignores_other_kinds_and_unparseable_timestamps() -> None:
    noise = [
        {"kind": "soft_rescore", "ts": NOW_S},
        {"kind": "deep_dive", "ts": "not-a-timestamp"},
        {"kind": "deep_dive"},
    ]
    assert resolution._has_recent_deep_dive(noise, NOW_S) is False
    assert resolution._has_recent_deep_dive([*noise, {"kind": "deep_dive", "ts": NOW_S}], NOW_S)


def test_deep_dive_skips_unknown_and_decided_candidates() -> None:
    engine = _engine()
    conn = engine._conn_or_raise()
    assert resolution.run_deep_dive(conn, "no-such-candidate", NOW_S) == "skipped"
    a = _process(engine, _sig([(E, "a@quill.example")], RARE))
    b = _process(engine, _sig([(E, "b@quill.example")], "Orlantha Brevik"))
    with conn:
        storage.insert_merge_candidate(conn, "cand-1", a, b, 0.7, {}, NOW_S)
        storage.update_candidate_status(conn, "cand-1", "rejected")
    with conn:
        assert resolution.run_deep_dive(conn, "cand-1", NOW_S) == "skipped"
    assert {a, b} <= _live_ids(engine)


@pytest.mark.parametrize(("score", "expected"), [(0.8, True), (0.5, False)])
def test_disambiguation_falls_back_to_score_when_model_fails(score: float, expected: bool) -> None:
    a = PersonSummary(canonical_id=_new_cid(), preferred_name=RARE, identifiers=[])
    b = PersonSummary(canonical_id=_new_cid(), preferred_name=RARE_NEAR, identifiers=[])
    llm = FakeLLM()  # no structured payload configured → the call raises → fallback
    judgment = resolution.disambiguate_with_fm(a, b, score, llm)
    assert judgment.fallback_used is True
    assert judgment.result is expected
    assert judgment.reasoning == "llm_timeout_or_error"
    assert len(llm.calls) == 1


def _new_cid() -> CanonicalID:
    return CanonicalID(value=uuid4())


@pytest.mark.parametrize("placeholder", ["Unknown", "Unknown Contact"])
def test_placeholder_display_name_is_not_used_as_a_name(placeholder: str) -> None:
    signal = _sig([(P, "+15550100777")], placeholder)
    assert resolution.preferred_name_from_signal(signal) == "+15550100777"


@pytest.mark.parametrize(
    ("value", "valid"),
    [("J", False), ("+1 (555) 010-0123", False), ("ada@quill.example", False), ("Ada Q", True)],
)
def test_name_variant_validity(value: str, valid: bool) -> None:
    assert resolution._is_valid_name_variant(value) is valid


def test_name_without_any_latin_letters_is_excluded_from_name_merge() -> None:
    assert resolution._is_excluded_from_name_merge("\U0001f600\U0001f600\U0001f600\U0001f600")


@pytest.mark.parametrize(
    ("candidate", "existing", "expected"),
    [
        ("ada", "Ada Lovelace", True),  # exact token
        ("kat", "Katherine", False),  # too short for fuzzy corroboration
        ("cathy", "Kathy", False),  # different first letter
        ("katherine", "Katharine", True),  # fuzzy ≥ 0.66
        ("katherine", "Kqqqqqqqqq", False),  # same initial, too dissimilar
    ],
)
def test_first_name_corroboration(candidate: str, existing: str, expected: bool) -> None:
    assert resolution._first_name_corrob(candidate, existing) is expected


def test_greeting_corroboration_requires_a_name_token_and_a_person() -> None:
    engine = _engine()
    conn = engine._conn_or_raise()
    pid = _process(engine, _sig([(E, "ada@quill.example")], "Ada Quorn"))
    assert resolution._greeting_candidate_is_corroborated(conn, pid, "J 5") is False
    assert resolution._greeting_candidate_is_corroborated(conn, "no-such-person", "Ada") is False
    assert resolution._greeting_candidate_is_corroborated(conn, pid, "Ada") is True


def test_names_card_ambiguous_never_blocks_on_derived_names() -> None:
    assert resolution._names_card_ambiguous("kim@example.com", "Lee Poe") is False
    assert resolution._names_card_ambiguous("Kim Doe", "U08SD2RDWNS") is False
    assert resolution._names_card_ambiguous("", "Lee Poe") is False
    assert resolution._names_card_ambiguous("Kim Doe", "Lee Poe") is True


# ── name-only path ────────────────────────────────────────────────────────────


def test_rare_name_only_signal_creates_a_person_and_never_attaches() -> None:
    # Contract change (probabilistic-matching): a rare name used to attach the signal and
    # write a ``name_only`` merge event. Now it is a separate person; the bulk pass queues it.
    engine = _engine()
    existing = _process(engine, _sig([(E, "zq@quill.example")], RARE))
    created = _process(engine, _sig([(URL, "https://quill.example/zq")], RARE))
    assert created != existing
    assert _live_ids(engine) == {existing, created}
    conn = engine._conn_or_raise()
    assert conn.execute("SELECT COUNT(*) FROM merge_log").fetchone()[0] == 0
    assert _collide(engine)["inserted"] == 1
    [cand] = _candidates(engine)
    assert {cand["a"], cand["b"]} == {existing, created}


def test_name_only_low_similarity_is_neither_logged_nor_queued() -> None:
    engine = _engine()
    existing = _process(
        engine, _sig([(E, "bi@quill.example")], "Bartholomew-Ignatius Quillfeather")
    )
    created = _process(engine, _sig([(URL, "https://quill.example/zq")], RARE))
    assert created != existing
    assert _merge_events(engine) == 0
    assert _collide(engine)["inserted"] == 0
    assert _candidates(engine) == []


def test_name_only_candidate_with_card_veto_is_skipped() -> None:
    engine = _engine()
    existing = _process(engine, _sig([(CN, "cn-old")], RARE))
    _veto_cards(engine, "cn-old", "cn-new")
    created = _process(engine, _sig([(CN, "cn-new")], RARE))
    assert created != existing
    assert _candidates(engine) == []  # vetoed pair is never even proposed


def test_name_without_phonetic_key_still_resolves() -> None:
    engine = _engine()
    first = _process(engine, _sig([(URL, "https://quill.example/a")], "12 34"))
    second = _process(engine, _sig([(URL, "https://quill.example/b")], "12 34"))
    # No phonetic key and a non-rare token pair: two distinct records, never merged by name.
    assert first in _live_ids(engine) and second in _live_ids(engine)


def test_name_only_determinism() -> None:
    def run() -> tuple[int, list[str]]:
        engine = _engine()
        _process(engine, _sig([(E, "zq@quill.example")], RARE))
        _process(engine, _sig([(URL, "https://quill.example/zq")], RARE))
        _process(
            engine, _sig([(URL, "https://quill.example/bi")], "Bartholomew-Ignatius Quillfeather")
        )
        conn = engine._conn_or_raise()
        names = sorted(
            str(r[0])
            for r in conn.execute("SELECT preferred_name FROM persons WHERE is_active = 1")
        )
        return _collide(engine)["inserted"], names

    assert run() == run()


# ── soft-key path ─────────────────────────────────────────────────────────────


def test_single_soft_match_with_card_veto_creates_new_person() -> None:
    engine = _engine()
    existing = _process(engine, _sig([(URL, "https://quill.example/x"), (CN, "cn-old")], RARE))
    _veto_cards(engine, "cn-old", "cn-new")
    created = _process(engine, _sig([(URL, "https://quill.example/x"), (CN, "cn-new")], RARE))
    assert created != existing
    assert _candidates(engine) == []


def test_repeat_soft_match_with_new_evidence_is_another_person_not_an_attach() -> None:
    engine = _engine()
    existing = _process(engine, _sig([(URL, "https://quill.example/x")], RARE))
    newcomer = _process(
        engine, _sig([(URL, "https://quill.example/x"), (ORG, "Quorbex Labs")], RARE_NEAR)
    )
    assert newcomer != existing
    [cand] = _candidates(engine)
    assert ({cand["a"], cand["b"]}, cand["status"]) == ({existing, newcomer}, "pending")
    assert cand["reasons"]["producer"] == "soft_key"

    # Contract change (probabilistic-matching): the same ambiguity re-observed with a NEW
    # identifier used to resolve to the incumbent. It brings new evidence, so it is its own
    # record with its own question; nothing is attached.
    again = _process(
        engine, _sig([(URL, "https://quill.example/x"), (DEPT, "Quorbex Labs")], RARE_NEAR)
    )
    assert again not in {existing, newcomer}
    assert _live_ids(engine) == {existing, newcomer, again}

    # A hard-key observation of the incumbent that also carries the newcomer's value does NOT
    # close their question: nothing was merged, so the candidate stays for the owner.
    engine_conn = engine._conn_or_raise()
    with engine_conn:
        storage.insert_identifier(
            engine_conn, existing, "email", "zq@quill.example", "zq@quill.example", "t", NOW_S
        )
        engine_conn.execute(
            "UPDATE merge_candidates SET a_canonical_id = ?, b_canonical_id = ? "
            "WHERE canonical_pair_key = ?",
            (existing, newcomer, storage.canonical_pair_key(existing, newcomer)),
        )
    confirmed = _process(engine, _sig([(E, "zq@quill.example"), (ORG, "Quorbex Labs")], RARE))
    assert confirmed == existing
    cand = next(c for c in _candidates(engine) if {c["a"], c["b"]} == {existing, newcomer})
    assert cand["status"] == "pending"
    assert all(entry["kind"] != "hard_key_confirm" for entry in cand["evidence"])
    assert _live_ids(engine) >= {existing, newcomer}


def _two_soft_holders(engine: PeopleEngine, name_a: str, name_b: str) -> tuple[str, str]:
    a = _process(engine, _sig([(URL, "https://quill.example/a"), (CN, "cn-a")], name_a))
    b = _process(engine, _sig([(URL, "https://quill.example/b"), (CN, "cn-b")], name_b))
    assert a != b
    return a, b


BOTH_URLS = [(URL, "https://quill.example/a"), (URL, "https://quill.example/b")]


def test_multiple_soft_matches_with_identical_names_never_merge() -> None:
    # Contract change (probabilistic-matching): the holders used to be merged together.
    engine = _engine()
    a, b = _two_soft_holders(engine, RARE, "Zephyrine Quillfeather")
    created = _process(engine, _sig(BOTH_URLS, RARE))
    assert created not in {a, b}
    assert {a, b, created} == _live_ids(engine)
    pairs = {frozenset((c["a"], c["b"])) for c in _candidates(engine)}
    assert pairs == {frozenset((created, a)), frozenset((created, b))}


def test_multiple_soft_matches_with_a_near_name_queue_each_holder() -> None:
    # Contract change (probabilistic-matching): the signal used to attach to the first holder.
    engine = _engine()
    a, b = _two_soft_holders(engine, RARE, RARE_NEAR)
    created = _process(engine, _sig(BOTH_URLS, RARE))
    assert created not in {a, b}
    levels = {
        next(p for p in (c["a"], c["b"]) if p != created): c["reasons"]["match_type"]
        for c in _candidates(engine)
    }
    assert levels == {a: "exact_full_name", b: "typo_one_component"}
    assert _merge_events(engine) == 0


def test_multiple_soft_matches_with_unrelated_names_queue_only_the_match() -> None:
    engine = _engine()
    a, b = _two_soft_holders(engine, RARE, "Orlantha Brevik")
    created = _process(engine, _sig(BOTH_URLS, RARE))
    assert created not in {a, b}
    [cand] = _candidates(engine)
    assert {cand["a"], cand["b"]} == {created, a}


def test_multiple_soft_matches_all_vetoed_create_new_person() -> None:
    engine = _engine()
    a, b = _two_soft_holders(engine, RARE, RARE)
    _veto_cards(engine, "cn-a", "cn-new")
    _veto_cards(engine, "cn-b", "cn-new")
    created = _process(engine, _sig([*BOTH_URLS, (CN, "cn-new")], RARE))
    assert created not in {a, b}
    assert {a, b} <= _live_ids(engine)


def test_multiple_soft_matches_one_vetoed_queue_only_the_other() -> None:
    engine = _engine()
    a, b = _two_soft_holders(engine, RARE, RARE)
    _veto_cards(engine, "cn-a", "cn-new")
    created = _process(engine, _sig([*BOTH_URLS, (CN, "cn-new")], RARE))
    assert created not in {a, b}
    [cand] = _candidates(engine)
    assert {cand["a"], cand["b"]} == {created, b}


def test_soft_scoring_tolerates_a_vanished_candidate() -> None:
    engine = _engine()
    a = _process(engine, _sig([(URL, "https://quill.example/a")], RARE))
    signal = _sig([(URL, "https://quill.example/a"), (ORG, "Quorbex Labs")], RARE)
    pairs = [(i, resolution.normalize_identifier(i)) for i in signal.identifiers]
    conn = engine._conn_or_raise()
    with conn:
        created = resolution.resolve_soft_matches(
            conn, ["00000000-0000-4000-8000-00000000dead", a], signal, pairs, RARE, NOW_S
        )
    assert created != a
    [cand] = _candidates(engine)
    assert {cand["a"], cand["b"]} == {created, a}


# ── hard-key path: time-sliced ownership ─────────────────────────────────────


def test_sliced_value_attributes_to_the_holder_as_of_the_observation() -> None:
    engine = _engine()
    addr = "handover@quill.example"
    alex = _process(engine, _sig([(E, addr)], "Alex Quorn", observed_at=JUNE))
    jordan = _process(engine, _sig([(E, "jordan@quill.example")], "Jordan Brevik"))
    engine.record_identifier_transfer(E, addr, jordan, boundary_at=JULY, now=NOW)

    assert _process(engine, _sig([(E, addr)], observed_at=JUNE)) == alex
    assert _process(engine, _sig([(E, addr)], observed_at=AUGUST)) == jordan
    assert {alex, jordan} <= _live_ids(engine)
    assert len(_live_ids(engine)) == 2


def test_two_sliced_values_with_different_holders_do_not_bridge() -> None:
    engine = _engine()
    a_addr, b_addr = "a-old@quill.example", "b-old@quill.example"
    alex = _process(engine, _sig([(E, a_addr)], "Alex Quorn"))
    jordan = _process(engine, _sig([(E, b_addr)], "Jordan Brevik"))
    sam = _process(engine, _sig([(E, "sam@quill.example")], "Sam Ostrava"))
    engine.record_identifier_transfer(E, a_addr, sam, boundary_at=JULY, now=NOW)
    engine.record_identifier_transfer(E, b_addr, sam, boundary_at=JULY, now=NOW)

    target = _process(engine, _sig([(E, a_addr), (E, b_addr)], observed_at=JUNE))
    assert target not in {alex, jordan, sam}  # no merge authority: a fresh record
    assert {alex, jordan, sam} <= _live_ids(engine)


def test_released_value_observed_after_release_has_no_holder() -> None:
    engine = _engine()
    addr = "gone@quill.example"
    alex = _process(engine, _sig([(E, addr)], "Alex Quorn"))
    engine.record_identifier_release(E, addr, JULY, NOW)
    target = _process(engine, _sig([(E, addr)], observed_at=AUGUST))
    assert target != alex


# ── hard-key path: blocked links ──────────────────────────────────────────────


def test_signal_card_vetoed_against_holder_card_creates_new_person() -> None:
    engine = _engine()
    kim = _process(engine, _sig([(CN, "cn-kim"), (E, "shared@quill.example")], "Kim Doe"))
    _veto_cards(engine, "cn-kim", "cn-new")
    created = _process(engine, _sig([(CN, "cn-new"), (E, "shared@quill.example")], "Kim Doe"))
    assert created != kim
    assert _candidates(engine) == []  # an explicit veto is never re-proposed


def test_own_card_resync_claiming_another_cards_phone_is_quarantined() -> None:
    engine = _engine()
    kim = _process(engine, _sig([(CN, "cn-kim"), (E, "kim@quill.example")], "Kim Doe"))
    lee = _process(engine, _sig([(CN, "cn-lee"), (P, "+15550100411")], "Lee Poe"))
    target = _process(
        engine,
        _sig([(CN, "cn-kim"), (E, "kim@quill.example"), (P, "+15550100411")], "Kim Doe"),
    )
    assert target == kim  # the signal's own card wins
    assert {kim, lee} <= _live_ids(engine)
    pairs = {frozenset((c["a"], c["b"])) for c in _candidates(engine)}
    assert frozenset((kim, lee)) in pairs
    holder = engine.resolve(make_identifier("+15550100411", identifier_type=P, observed_at=NOW))
    assert holder is not None and str(holder) not in {kim, lee}


def test_bare_signal_bridging_two_incompatible_cards_creates_new_person() -> None:
    engine = _engine()
    kim = _process(engine, _sig([(CN, "cn-kim"), (E, "kim@quill.example")], "Kim Doe"))
    lee = _process(engine, _sig([(CN, "cn-lee"), (P, "+15550100412")], "Lee Poe"))
    target = _process(engine, _sig([(E, "kim@quill.example"), (P, "+15550100412")]))
    assert target not in {kim, lee}
    [cand] = _candidates(engine)
    assert {cand["a"], cand["b"]} == {kim, lee}
    assert cand["reasons"]["match_type"] == "card_ambiguous"


def test_ambiguous_attribution_holding_only_closed_rows_quarantines_nothing() -> None:
    engine = _engine()
    addr = "past@quill.example"
    kim = _process(engine, _sig([(CN, "cn-kim"), (E, addr)], "Kim Doe", observed_at=JUNE))
    engine.record_identifier_release(E, addr, JULY, NOW)
    target = _process(engine, _sig([(CN, "cn-lee"), (E, addr)], "Lee Poe", observed_at=JUNE))
    assert target != kim
    # No neutral stub was created: the claimant holds the value only as closed history.
    assert _live_ids(engine) == {kim, target}


def test_quarantine_collects_same_address_under_two_email_types() -> None:
    engine = _engine()
    addr = "family@quill.example"
    kim = _process(engine, _sig([(CN, "cn-kim"), (E, addr)], "Kim Doe"))
    lee = _process(engine, _sig([(CN, "cn-lee"), (E, addr), (CE, addr)], "Lee Poe"))
    assert lee != kim
    stubs = _live_ids(engine) - {kim, lee}
    assert len(stubs) == 1
    [stub] = stubs
    conn = engine._conn_or_raise()
    holders = {
        str(r[0])
        for r in conn.execute(
            "SELECT DISTINCT canonical_id FROM identifiers WHERE normalized_value = ?", (addr,)
        )
    }
    assert holders == {stub}
    assert storage.is_pair_vetoed(conn, stub, kim) and storage.is_pair_vetoed(conn, stub, lee)


# ── name variants ─────────────────────────────────────────────────────────────


def test_variant_tied_with_current_name_does_not_take_over() -> None:
    engine = _engine()
    pid = ""
    for _ in range(3):
        pid = _process(engine, _sig([(E, "ada@quill.example")], "Ada Quorn", source="slack"))
    for _ in range(3):
        _process(engine, _sig([(E, "ada@quill.example")], "Ada Q. Quorn", source="slack"))
    assert storage.get_person(engine._conn_or_raise(), pid)["preferred_name"] == "Ada Quorn"
    # One more observation breaks the tie.
    _process(engine, _sig([(E, "ada@quill.example")], "Ada Q. Quorn", source="slack"))
    assert storage.get_person(engine._conn_or_raise(), pid)["preferred_name"] == "Ada Q. Quorn"


def test_activation_review_skips_vetoed_pair() -> None:
    engine = _engine()
    a = _process(engine, _sig([(E, "a@quill.example")], RARE))
    b = _process(engine, _sig([(E, "b@quill.example")], "Zefirine Quilfether"))
    conn = engine._conn_or_raise()
    with conn:
        storage.veto_pair(conn, a, b, "distinct", NOW_S)
    with conn:
        assert resolution.queue_activation_name_review(conn, a, RARE, NOW_S) is False
    assert [c for c in _candidates(engine) if c["status"] == "pending"] == []


# ── deterministic name-collision producer ─────────────────────────────────────


def _bare_person(engine: PeopleEngine, pid: str, name: str, *idents: tuple[str, str]) -> str:
    conn = engine._conn_or_raise()
    with conn:
        storage.create_person(conn, pid, name, NOW_S)
        for itype, value in idents:
            storage.insert_identifier(conn, pid, itype, value, value, "t", NOW_S)
    return pid


def _collide(engine: PeopleEngine) -> dict[str, int]:
    conn = engine._conn_or_raise()
    with conn:
        return resolution.generate_name_collision_merge_candidates(conn, NOW_S)


def test_name_collision_skips_pair_linked_by_a_case_variant_identifier() -> None:
    engine = _engine()
    # Case-preserving keys that differ only in case are one review key: the pair is already
    # linked by an identifier, so it is not a name-only question.
    _bare_person(engine, "00000000-0000-4000-8000-0000000000a1", RARE, ("slack_uid", "UQ7ZEPH01"))
    _bare_person(engine, "00000000-0000-4000-8000-0000000000a2", RARE, ("slack_uid", "uq7zeph01"))
    summary = _collide(engine)
    assert summary["skipped_shared_identifier"] == 1
    assert summary["inserted"] == 0
    assert _candidates(engine) == []


def test_name_collision_skips_pair_scoring_below_review() -> None:
    engine = _engine()
    # A nickname under a very common surname is not worth a question on its own.
    _bare_person(engine, "00000000-0000-4000-8000-0000000000b1", "John Smith")
    _bare_person(engine, "00000000-0000-4000-8000-0000000000b2", "Jack Q. SMITH")
    summary = _collide(engine)
    assert summary["pairs_evaluated"] == 1
    assert summary["skipped_below_review"] == 1
    assert _candidates(engine) == []


def test_name_collision_queues_a_common_exact_full_name_below_the_threshold() -> None:
    # Owner decision: the same full name always reaches review, however common.
    engine = _engine()
    _bare_person(engine, "00000000-0000-4000-8000-0000000000b1", "John Smith")
    _bare_person(engine, "00000000-0000-4000-8000-0000000000b2", "John Q. SMITH")
    summary = _collide(engine)
    assert summary["pairs_evaluated"] == 1 and summary["inserted"] == 1
    [cand] = _candidates(engine)
    assert cand["reasons"]["posterior"] < resolution.REVIEW_THRESHOLD
    assert matching.EXACT_FULL_NAME_FLAG in cand["reasons"]["flags"]


def test_name_collision_counts_an_already_queued_pair_as_existing() -> None:
    engine = _engine()
    a = _bare_person(engine, "00000000-0000-4000-8000-0000000000c1", RARE, ("email", "a@q.example"))
    b = _bare_person(engine, "00000000-0000-4000-8000-0000000000c2", RARE, ("email", "b@q.example"))
    first = _collide(engine)
    assert first["inserted"] == 1
    second = _collide(engine)
    assert second["inserted"] == 0 and second["skipped_existing"] == 1
    [cand] = _candidates(engine)
    assert {cand["a"], cand["b"]} == {a, b}


def test_name_only_signal_with_two_equal_candidates_attaches_to_neither() -> None:
    engine = _engine()
    a = _bare_person(engine, "00000000-0000-4000-8000-0000000000d1", RARE, ("email", "a@q.example"))
    b = _bare_person(engine, "00000000-0000-4000-8000-0000000000d2", RARE, ("email", "b@q.example"))
    created = _process(engine, _sig([(URL, "https://quill.example/zq")], RARE))
    assert created not in {a, b}
    assert _live_ids(engine) == {a, b, created}


def test_name_only_candidate_far_below_review_is_not_logged() -> None:
    engine = _engine()
    other = _process(engine, _sig([(E, "bq@quill.example")], "Bill QUILLFEATHER"))
    created = _process(engine, _sig([(URL, "https://quill.example/zq")], RARE))
    assert created != other
    assert _merge_events(engine) == 0
    assert _candidates(engine) == []


def test_every_email_family_type_is_a_hard_key() -> None:
    """Soft lookups need no email-family path: every email type merges as a hard key."""
    from universal_contacts.schemas.identity import MERGE_TIER

    assert {MERGE_TIER[IdentifierType(t)] for t in storage._EMAIL_IDENTIFIER_TYPES} == {"hard"}
