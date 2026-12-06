"""Candidate blocking through a real in-memory engine (review #22).

A corroborated pair must be found however crowded its block is, the work stays bounded and
deterministic, and every pair scored while one batch is ingested sees the same frequency
snapshot. All names are invented; mailboxes use reserved example domains.
"""

from __future__ import annotations

from datetime import UTC, datetime
from itertools import combinations

import pytest

from universal_contacts import matching, resolution, storage
from universal_contacts.engine import PeopleEngine
from universal_contacts.schemas.evidence import IdentitySignal
from universal_contacts.schemas.identity import IdentifierType as T
from universal_contacts.schemas.identity import IdentityName, RawIdentifier

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)
NOW_S = NOW.isoformat()

GIVEN = [
    head + tail
    for head in ("Zor", "Mar", "Tob", "Lio", "Bran", "Elu", "Cald", "Vesp")
    for tail in ("van", "en", "in", "ora", "noch", "ned", "ric")
]


def make_engine() -> PeopleEngine:
    engine = PeopleEngine(db_path=":memory:", now=NOW)
    engine.initialize()
    return engine


def pid(number: int) -> str:
    return f"00000000-0000-4000-8000-{number:012d}"


def add(engine: PeopleEngine, number: int, name: str, *identifiers: tuple[str, str]) -> str:
    """A live person with a chosen id, so block order is known to the test."""
    conn = engine._conn_or_raise()
    with conn:
        storage.create_person(conn, pid(number), name, NOW_S)
        storage.upsert_name_variant(conn, pid(number), name, "contacts")
        for identifier_type, value in identifiers:
            storage.insert_identifier(conn, pid(number), identifier_type, value, value, "t", NOW_S)
    return pid(number)


def sig(name: str, *idents: tuple[T, str]) -> IdentitySignal:
    return IdentitySignal(
        identifiers=[
            RawIdentifier(identifier_type=t, value=v, source="test", observed_at=NOW)
            for t, v in idents
        ],
        co_occurrence_context="blocking test",
        display_name=IdentityName(value=name, source="test", confidence=0.9),
        source="test",
        observed_at=NOW,
    )


def queued_pairs(engine: PeopleEngine) -> set[frozenset[str]]:
    return {
        frozenset((str(c["a_canonical_id"]), str(c["b_canonical_id"])))
        for c in engine.get_pending_candidates()
    }


# ── Every exact pair, uncapped ────────────────────────────────────────────────


def test_six_records_under_one_common_name_queue_every_pair() -> None:
    engine = make_engine()
    ids = [add(engine, n, "John Smith", ("email", f"js{n}@example.com")) for n in range(1, 7)]
    summary = engine.generate_merge_candidates()
    assert summary["inserted"] == 15 and summary["blocks_truncated"] == 0
    assert queued_pairs(engine) == {frozenset(pair) for pair in combinations(ids, 2)}


# ── A crowded block must not strand a corroborated pair ───────────────────────


def test_corroborated_common_name_pair_survives_block_truncation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Six records share a common full name; the block is capped at three. The two that also
    share a small company's mail domain sort LAST by id, and used to be cut off unseen."""
    engine = make_engine()
    for n in range(1, 5):
        add(engine, n, "John Smith", ("email", f"js{n}@host{n}.example"))
    a = add(engine, 5, "John Smith", ("email", "u5@quillworks.example"))
    b = add(engine, 6, "John Smith", ("email", "u6@quillworks.example"))
    monkeypatch.setattr(resolution, "MAX_BLOCK_MEMBERS", 3)

    summary = engine.generate_merge_candidates()

    assert summary["blocks_truncated"] >= 1
    assert frozenset((a, b)) in queued_pairs(engine)
    [candidate] = [
        c
        for c in engine.get_pending_candidates()
        if {c["a_canonical_id"], c["b_canonical_id"]} == {a, b}
    ]
    levels = {line["family"]: line["level"] for line in candidate["reasons"]["evidence"]}
    # In a small context the shared name weighs at least what the given name alone would.
    assert levels["name"] in {"exact_full_name", "given_only_small_context"}
    assert levels["email"] == "same_small_domain"
    assert matching.EXACT_FULL_NAME_FLAG in candidate["reasons"]["flags"]
    # The corroborated pair outranks every uncorroborated namesake pair.
    assert engine.get_pending_candidates()[0]["id"] == candidate["id"]
    # Bounded: three members' worth of pairs, not all fifteen.
    assert summary["pairs_evaluated"] == 3


def test_relatives_no_longer_crowd_a_nickname_pair_out_of_its_block(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Eight relatives share a surname. The nickname pair among them sorts last by id; a
    surname-wide block capped at three never reached it, and scored the relatives' pairs instead."""
    engine = make_engine()
    relatives = ("Zorvan", "Maren", "Tobin", "Liora", "Brannoch", "Eluned", "Caldric", "Vespen")
    for n, given in enumerate(relatives, start=1):
        add(engine, n, f"{given} Quillabrook", ("email", f"p{n}@host{n}.example"))
    a = add(engine, 11, "Robert Quillabrook", ("email", "rq@example.com"))
    b = add(engine, 12, "Bob Quillabrook", ("phone_e164", "+15550100150"))
    monkeypatch.setattr(resolution, "MAX_BLOCK_MEMBERS", 3)

    conn = engine._conn_or_raise()
    context = resolution.match_context(conn)
    # Relatives are not even paired: the only pair blocked is the nickname pair.
    assert resolution._blocked_pairs(context.evidence, context.tables) == ([(a, b)], 0)
    summary = engine.generate_merge_candidates()
    assert summary["pairs_evaluated"] == 1 and summary["blocks_truncated"] == 0


def test_given_name_spelling_variant_under_one_surname_is_still_blocked() -> None:
    engine = make_engine()
    add(engine, 1, "Lioren Vantrask", ("email", "l1@example.com"))
    add(engine, 2, "Lyoren Vantrask", ("email", "l2@example.org"))
    add(engine, 3, "Maren Vantrask", ("email", "m@example.net"))
    conn = engine._conn_or_raise()
    context = resolution.match_context(conn)
    pairs, truncated = resolution._blocked_pairs(context.evidence, context.tables)
    assert pairs == [(pid(1), pid(2))] and truncated == 0


def test_activation_keeps_the_corroborated_namesake_when_its_block_is_cut(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = make_engine()
    for n in range(1, 5):
        add(engine, n, "John Smith", ("email", f"js{n}@host{n}.example"))
    partner = add(engine, 5, "John Smith", ("email", "john@quillworks.example"))
    activated = add(engine, 6, "John Smith", ("email", "j.smith@quillworks.example"))
    monkeypatch.setattr(resolution, "MAX_BLOCK_MEMBERS", 3)
    conn = engine._conn_or_raise()
    with conn:
        assert resolution.queue_activation_name_review(conn, activated, "John Smith", NOW_S)
    pairs = queued_pairs(engine)
    assert frozenset((activated, partner)) in pairs
    assert len(pairs) == 2 and all(activated in pair for pair in pairs)


def test_truncation_is_deterministic(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(resolution, "MAX_BLOCK_MEMBERS", 3)

    def run() -> tuple[dict[str, int], set[frozenset[str]]]:
        engine = make_engine()
        for n in range(1, 8):
            add(engine, n, "John Smith", ("email", f"js{n}@host{n % 3}.example"))
        return engine.generate_merge_candidates(), queued_pairs(engine)

    assert run() == run()


# ── One frequency snapshot per batch ──────────────────────────────────────────


def company_batch(size: int) -> list[IdentitySignal]:
    """A bare given name and a full name at one company (sharing its org soft key), then the
    rest of the company. Five families, so the surname rule for public domains stays out."""
    first = [
        sig("Zorvan", (T.email, "zorvan@quillworks.example"), (T.org, "Quillworks")),
        sig("Zorvan Elowen", (T.email, "ze@quillworks.example"), (T.org, "Quillworks")),
    ]
    surnames = ("Vantrask", "Marrindel", "Tobumber", "Caldashe", "Branorwick")
    rest = [
        sig(f"{GIVEN[i + 1]} {surnames[i % 5]}", (T.email, f"p{i}@quillworks.example"))
        for i in range(size - 2)
    ]
    return first + rest


def test_small_company_given_name_pair_queues() -> None:
    engine = make_engine()
    engine.assert_identities(company_batch(12))
    [candidate] = engine.get_pending_candidates()
    assert candidate["reasons"]["match_type"] == "given_only_small_context"


def test_batch_that_outgrows_the_small_context_is_scored_against_the_whole_batch() -> None:
    """One batch brings in 55 people at one domain. A soft-key pair met early, when the
    domain looked like a 2-person company, used to be queued against that stale picture."""
    limit = matching.DEFAULT_MODEL.small_context_max
    batch = company_batch(limit + 5)

    forward = make_engine()
    forward.assert_identities(batch)
    backward = make_engine()
    backward.assert_identities(list(reversed(batch)))

    assert forward.get_pending_candidates() == []
    assert backward.get_pending_candidates() == []
    conn = forward._conn_or_raise()
    assert resolution.match_context(conn).tables.people_at("quillworks.example") == limit + 5


def test_soft_key_pair_is_dropped_when_its_new_person_is_gone_by_the_end_of_the_batch() -> None:
    engine = make_engine()
    conn = engine._conn_or_raise()
    existing = add(engine, 1, "Zorvan Quillabrook", ("url", "https://zq.example"))
    deferred = resolution.DeferredSoftPairs()
    signal = sig("Zorvan Quillabrook", (T.url, "https://zq.example"), (T.org, "Quillworks"))
    with conn:
        created = resolution.process_signal(conn, signal, NOW_S, deferred=deferred)
        assert created != existing and len(deferred.pairs) == 1
        assert engine.get_pending_candidates() == []  # nothing is scored mid-batch
        conn.execute("UPDATE persons SET is_active = 0 WHERE id = ?", (created,))
        summary = resolution.generate_name_collision_merge_candidates(
            conn, NOW_S, deferred=deferred
        )
    assert summary["inserted"] == 0 and engine.get_pending_candidates() == []


def test_scoring_reads_a_record_the_snapshot_does_not_hold() -> None:
    """A pair can name a record that is no longer live (a candidate decided long ago and
    re-scored): its evidence is read from storage instead of the live snapshot."""
    engine = make_engine()
    a = add(engine, 1, "Zorvan Quillabrook", ("email", "zq1@example.com"))
    b = add(engine, 2, "Zorvan Quillabrook", ("email", "zq2@example.org"))
    conn = engine._conn_or_raise()
    with conn:
        conn.execute("UPDATE persons SET is_active = 0 WHERE id = ?", (b,))
    context = resolution.match_context(conn)
    assert b not in context.evidence
    result, like_owner = resolution._score_candidate(conn, context, a, b)
    assert result.line("name").level == "exact_full_name"  # type: ignore[union-attr]
    assert like_owner is False
