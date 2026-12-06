"""Probabilistic matching through a real in-memory engine.

Each field-evidence shape from the research is a behaviour here: what reaches the owner's
review queue, what never does, and that no soft path changes who a record belongs to.
All names are invented; mailboxes use reserved example domains.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from uuid import UUID

import pytest

from universal_contacts import matching, resolution, storage
from universal_contacts.engine import PeopleEngine
from universal_contacts.llm_suggestion import ProposedPair, suggest_llm_candidates
from universal_contacts.schemas.evidence import IdentitySignal
from universal_contacts.schemas.identity import IdentifierType as T
from universal_contacts.schemas.identity import IdentityName, RawIdentifier
from universal_contacts.schemas.ids import CanonicalID

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)
NOW_S = NOW.isoformat()


def make_engine() -> PeopleEngine:
    engine = PeopleEngine(db_path=":memory:", now=NOW)
    engine.initialize()
    return engine


def sig(name: str | None, *idents: tuple[T, str], source: str = "test") -> IdentitySignal:
    return IdentitySignal(
        identifiers=[
            RawIdentifier(identifier_type=t, value=v, source=source, observed_at=NOW)
            for t, v in idents
        ],
        co_occurrence_context="matching test",
        display_name=(
            IdentityName(value=name, source=source, confidence=0.9) if name is not None else None
        ),
        source=source,
        observed_at=NOW,
    )


def ingest(engine: PeopleEngine, *signals: IdentitySignal) -> list[str]:
    """One signal per call, so later signals see earlier people (the import shape)."""
    return [str(engine.assert_identities([s])[0].value) for s in signals]


def queue(engine: PeopleEngine) -> list[dict[str, object]]:
    return engine.get_pending_candidates()


def levels(candidate: dict[str, object]) -> dict[str, str]:
    reasons = candidate["reasons"]
    assert isinstance(reasons, dict)
    return {line["family"]: line["level"] for line in reasons["evidence"]}


def no_merge_happened(engine: PeopleEngine) -> bool:
    return engine.merges_since(0) == []


# ── What must never reach the queue ───────────────────────────────────────────


def test_relatives_never_queue() -> None:
    engine = make_engine()
    ids = ingest(
        engine,
        sig("Zorvan Quillabrook", (T.email, "zorvan@example.com")),
        sig("Maren Quillabrook", (T.email, "maren@example.org")),
        sig("Tobin Quillabrook", (T.email, "tobin@example.net")),
    )
    assert len(set(ids)) == 3
    assert queue(engine) == []


def test_relatives_at_one_small_company_never_queue() -> None:
    engine = make_engine()
    ingest(
        engine,
        sig("Zorvan Quillabrook", (T.email, "zorvan@quillworks.example")),
        sig("Maren Quillabrook", (T.email, "maren@quillworks.example")),
    )
    assert queue(engine) == []


def test_first_name_only_never_queues() -> None:
    engine = make_engine()
    ids = ingest(
        engine,
        sig("Zorvan", (T.email, "z1@example.com")),
        sig("Zorvan", (T.email, "z2@example.org")),
        sig("Zorvan Quillabrook", (T.email, "zq@example.net")),
        sig("Zorvan Vantrask", (T.phone_e164, "+15550100101")),
    )
    assert len(set(ids)) == 4
    assert queue(engine) == []


def test_phonetic_resemblance_alone_never_queues() -> None:
    engine = make_engine()
    ingest(
        engine,
        sig("Tim Vantrask", (T.email, "tim@example.com")),
        sig("Tom Vantrask", (T.email, "tom@example.org")),
        sig("Jon Quillabrook", (T.email, "jon@example.com")),
        sig("Jan Quillabrook", (T.email, "jan@example.org")),
    )
    assert queue(engine) == []


def test_kinship_title_pair_scores_low() -> None:
    engine = make_engine()
    a, b = ingest(
        engine,
        sig("Uncle Nick Quillabrook", (T.email, "uncle@example.com")),
        sig("Nick Quillabrook", (T.email, "nick@example.org")),
    )
    assert a != b
    assert queue(engine) == []
    conn = engine._conn_or_raise()
    context = resolution.match_context(conn)
    result, like_owner = resolution._score_candidate(conn, context, a, b)
    assert result.posterior < matching.REVIEW_THRESHOLD
    title = result.line("title")
    assert title is not None and title.level == "kinship_or_generation_mismatch"
    assert like_owner is False


def test_nickname_under_a_common_surname_does_not_queue() -> None:
    engine = make_engine()
    ingest(
        engine,
        sig("John Smith", (T.email, "js1@example.com")),
        sig("Jack Smith", (T.email, "js2@example.org")),
    )
    assert queue(engine) == []


# ── What should reach the queue ───────────────────────────────────────────────


def test_exact_rare_full_name_queues_with_full_explanation() -> None:
    engine = make_engine()
    a, b = ingest(
        engine,
        sig("Zorvan Quillabrook", (T.email, "zq@example.com")),
        sig("Zorvan Quillabrook", (T.phone_e164, "+15550100102")),
    )
    assert a != b and no_merge_happened(engine)
    [candidate] = queue(engine)
    reasons = candidate["reasons"]
    assert isinstance(reasons, dict)
    assert reasons["model_version"] == matching.MODEL_VERSION
    assert reasons["prior"] == 0.0001
    assert reasons["producer"] == "name_block"
    assert candidate["score"] == reasons["posterior"] >= matching.REVIEW_THRESHOLD
    assert levels(candidate)["name"] == "exact_full_name"
    for line in reasons["evidence"]:
        assert {"family", "level", "weight", "why"} <= set(line)


def test_every_exact_full_name_pair_queues_and_a_common_one_ranks_last() -> None:
    """Owner decision: the same full name on two live people always reaches review. A very
    common name is ranked by its (low) posterior — below the threshold, but not dropped."""
    engine = make_engine()
    ingest(
        engine,
        sig("John Smith", (T.email, "js1@example.com")),
        sig("John Smith", (T.email, "js2@example.org")),
        sig("Zorvan Quillabrook", (T.email, "zq1@example.com")),
        sig("Zorvan Quillabrook", (T.email, "zq2@example.org")),
        # Never queued, whatever the rule for exact names: relatives, a bare given name,
        # names that only sound alike.
        sig("Mary Smith", (T.email, "ms@example.net")),
        sig("John", (T.email, "j@example.net")),
        sig("Jon Smyth", (T.email, "jsm@example.net")),
    )
    assert no_merge_happened(engine)
    rare, common = queue(engine)
    assert rare["reasons"]["normalized_name"] == "zorvan quillabrook"  # type: ignore[index]
    assert common["reasons"]["normalized_name"] == "john smith"  # type: ignore[index]
    assert common["score"] < matching.REVIEW_THRESHOLD <= rare["score"]  # type: ignore[operator]
    assert matching.EXACT_FULL_NAME_FLAG in common["reasons"]["flags"]  # type: ignore[index]
    assert levels(common)["name"] == "exact_full_name"


def test_rejected_common_full_name_pair_is_not_queued_again() -> None:
    engine = make_engine()
    ingest(
        engine,
        sig("John Smith", (T.email, "js1@example.com")),
        sig("John Smith", (T.email, "js2@example.org")),
    )
    [candidate] = queue(engine)
    engine.reject_merge(str(candidate["id"]))
    summary = engine.generate_merge_candidates()
    assert summary["inserted"] == 0 and queue(engine) == []
    conn = engine._conn_or_raise()
    with conn:
        conn.execute("DELETE FROM merge_candidates")
    # Even with the candidate row gone, the veto alone keeps the pair out.
    summary = engine.generate_merge_candidates()
    assert summary["skipped_vetoed"] == 1 and queue(engine) == []


def test_exact_full_names_rank_by_rarity() -> None:
    engine = make_engine()
    ingest(
        engine,
        sig("Zorvan Quillabrook", (T.email, "zq1@example.com")),
        sig("Zorvan Quillabrook", (T.email, "zq2@example.org")),
        sig("Anna Quillabrook", (T.email, "aq1@example.com")),
        sig("Anna Quillabrook", (T.email, "aq2@example.org")),
    )
    ranked = [str(c["reasons"]["normalized_name"]) for c in queue(engine)]  # type: ignore[index]
    assert ranked == ["zorvan quillabrook", "anna quillabrook"]


def test_small_context_given_name_queues() -> None:
    engine = make_engine()
    a, b = ingest(
        engine,
        sig("Zorvan", (T.email, "zorvan@quillworks.example")),
        sig("Zorvan Quillabrook", (T.email, "zq@quillworks.example")),
    )
    assert a != b and no_merge_happened(engine)
    [candidate] = queue(engine)
    assert levels(candidate) == {
        "name": "given_only_small_context",
        "email": "same_small_domain",
        "phone": "not_comparable",
        "account": "not_comparable",
        "city": "not_comparable",
    }


def test_given_name_at_a_public_mail_provider_does_not_queue() -> None:
    engine = make_engine()
    ingest(
        engine,
        sig("Zorvan", (T.email, "zorvan1@gmail.com")),
        sig("Zorvan Quillabrook", (T.email, "zorvan2@gmail.com")),
    )
    assert queue(engine) == []


def test_squashed_name_matches_and_is_flagged() -> None:
    engine = make_engine()
    ingest(
        engine,
        sig("electratalbot", (T.email, "electratalbot@example.com")),
        sig("Electra Talbot", (T.phone_e164, "+15550100103")),
    )
    [candidate] = queue(engine)
    assert levels(candidate)["name"] == "exact_full_name"
    assert "mailbox_derived_name" in candidate["reasons"]["flags"]  # type: ignore[index]


def test_nickname_with_a_rare_surname_queues_below_an_exact_match() -> None:
    engine = make_engine()
    ingest(
        engine,
        sig("Robert Quillabrook", (T.email, "rq1@example.com")),
        sig("Bob Quillabrook", (T.phone_e164, "+15550100104")),
        sig("Maren Vantrask", (T.email, "mv1@example.com")),
        sig("Maren Vantrask", (T.phone_e164, "+15550100105")),
    )
    exact, nickname = queue(engine)
    assert levels(exact)["name"] == "exact_full_name"
    assert levels(nickname)["name"] == "nickname_exact_surname"
    assert exact["score"] > nickname["score"]  # type: ignore[operator]


# ── "This looks like you" ─────────────────────────────────────────────────────


def test_owner_name_at_owner_domain_queues_first_and_never_merges() -> None:
    engine = make_engine()
    [owner] = ingest(engine, sig("Anna Smith", (T.email, "anna@quillworks.example")))
    engine.confirm_owner(CanonicalID(value=UUID(owner)), NOW)
    # A far stronger ordinary pair, to prove the owner's pair still lists first.
    ingest(
        engine,
        sig("Zorvan Quillabrook", (T.email, "zq1@example.com"), (T.url, "https://zq.example")),
        sig("Zorvan Quillabrook", (T.email, "zq2@example.com"), (T.url, "https://zq.example")),
    )
    [other] = ingest(engine, sig("Anna Smith", (T.email, "a.smith@quillworks.example")))

    assert other != owner and no_merge_happened(engine)
    first, second = queue(engine)
    assert first["reasons"]["looks_like_owner"] is True  # type: ignore[index]
    assert {first["a_canonical_id"], first["b_canonical_id"]} == {owner, other}
    assert second["reasons"]["looks_like_owner"] is False  # type: ignore[index]
    assert second["score"] > first["score"]  # type: ignore[operator]


def test_owner_name_elsewhere_is_an_ordinary_pair() -> None:
    engine = make_engine()
    [owner] = ingest(engine, sig("John Smith", (T.email, "john@quillworks.example")))
    engine.confirm_owner(CanonicalID(value=UUID(owner)), NOW)
    ingest(engine, sig("John Smith", (T.email, "john@elsewhere.example")))
    # Contract change (owner decision): the common exact name is queued like any other
    # exact pair — low-ranked, and not as "this looks like you".
    [candidate] = queue(engine)
    assert candidate["reasons"]["looks_like_owner"] is False  # type: ignore[index]
    assert candidate["score"] < matching.REVIEW_THRESHOLD  # type: ignore[operator]


# ── Former soft write paths: a candidate, not a merge ─────────────────────────


def test_path1_rare_name_without_hard_key_no_longer_attaches() -> None:
    engine = make_engine()
    [existing] = ingest(engine, sig("Zorvan Quillabrook", (T.email, "zq@example.com")))
    [incoming] = ingest(engine, sig("Zorvan Quillabrook", (T.job_title, "Cartographer")))
    assert incoming != existing and no_merge_happened(engine)
    [candidate] = queue(engine)
    assert {candidate["a_canonical_id"], candidate["b_canonical_id"]} == {existing, incoming}


def test_path2_one_soft_key_with_matching_first_names_no_longer_attaches() -> None:
    engine = make_engine()
    [existing] = ingest(engine, sig("Zorvan", (T.email, "z1@example.com"), (T.org, "Quillworks")))
    [incoming] = ingest(engine, sig("Zorvan", (T.email, "z2@example.org"), (T.org, "Quillworks")))
    assert incoming != existing and no_merge_happened(engine)
    assert queue(engine) == []


def test_path3_several_soft_key_holders_are_never_merged_together() -> None:
    engine = make_engine()
    first, second = ingest(
        engine,
        sig("Zorvan Quillabrook", (T.email, "zq1@example.com"), (T.url, "https://one.example")),
        sig("Zorvan Quillabrook", (T.email, "zq2@example.org"), (T.imessage_handle, "zorvanq")),
    )
    [incoming] = ingest(
        engine,
        sig(
            "Zorvan Quillabrook",
            (T.email, "zq3@example.net"),
            (T.url, "https://one.example"),
            (T.imessage_handle, "zorvanq"),
        ),
    )
    assert len({first, second, incoming}) == 3 and no_merge_happened(engine)
    pairs = {frozenset((c["a_canonical_id"], c["b_canonical_id"])) for c in queue(engine)}
    assert pairs == {
        frozenset((first, second)),
        frozenset((first, incoming)),
        frozenset((second, incoming)),
    }
    producers = {c["reasons"]["producer"] for c in queue(engine)}  # type: ignore[index]
    assert producers == {"name_block", "soft_key"}


def test_path4_shared_sphere_in_the_drain_no_longer_merges() -> None:
    engine = make_engine()
    a, b = ingest(
        engine,
        sig("Zorvan Quillabrook", (T.email, "zq1@example.com")),
        sig("Zorvan Quillabrook", (T.email, "zq2@example.org")),
    )
    [candidate] = queue(engine)

    class SameSphere:
        def get_sphere(self, _canonical_id: CanonicalID) -> str:
            return "work"

        def share_thread(self, _a: CanonicalID, _b: CanonicalID) -> bool:
            return False

    conn = engine._conn_or_raise()
    with conn:
        outcome = resolution.run_deep_dive(conn, str(candidate["id"]), NOW_S, reader=SameSphere())
    assert outcome == "queued" and no_merge_happened(engine)
    assert engine.health()["person_count"] == 2
    assert {a, b} == {candidate["a_canonical_id"], candidate["b_canonical_id"]}


def test_path5_similar_sounding_names_do_not_clear_a_hard_link_block() -> None:
    engine = make_engine()
    tim, tom = ingest(
        engine,
        sig(
            "Tim Vantrask",
            (T.apple_contact_id, "card-tim"),
            (T.email, "household@example.com"),
            source="apple_contacts",
        ),
        sig(
            "Tom Vantrask",
            (T.apple_contact_id, "card-tom"),
            (T.email, "household@example.com"),
            source="apple_contacts",
        ),
    )
    assert tim != tom and no_merge_happened(engine)
    [candidate] = queue(engine)
    reasons = candidate["reasons"]
    assert isinstance(reasons, dict)
    # A policy exception: queued whatever its score, with the scorer's explanation attached.
    assert reasons["source"] == "ambiguous_hard_link"
    assert reasons["model_version"] == matching.MODEL_VERSION
    assert candidate["score"] < matching.REVIEW_THRESHOLD  # type: ignore[operator]


def test_hard_identifier_still_merges_automatically() -> None:
    engine = make_engine()
    a, b = ingest(
        engine,
        sig("Zorvan Quillabrook", (T.email, "zq@example.com")),
        sig("Zorvan Q", (T.email, "zq@example.com"), (T.phone_e164, "+15550100106")),
    )
    assert a == b
    assert engine.health()["person_count"] == 1


# ── Vetoes ────────────────────────────────────────────────────────────────────


def test_vetoed_pair_is_never_queued_again() -> None:
    engine = make_engine()
    ingest(
        engine,
        sig("Zorvan Quillabrook", (T.email, "zq1@example.com"), (T.url, "https://zq.example")),
        sig("Zorvan Quillabrook", (T.email, "zq2@example.org"), (T.url, "https://zq.example")),
    )
    [candidate] = queue(engine)
    engine.reject_merge(str(candidate["id"]))
    assert queue(engine) == []

    summary = engine.generate_merge_candidates()
    assert summary["inserted"] == 0 and summary["skipped_vetoed"] == 1
    # The same soft-key evidence arriving again for a third record does not reopen the pair.
    ingest(
        engine,
        sig("Zorvan Quillabrook", (T.email, "zq2@example.org"), (T.url, "https://zq.example")),
    )
    conn = engine._conn_or_raise()
    statuses = [r[0] for r in conn.execute("SELECT status FROM merge_candidates").fetchall()]
    assert "pending" not in statuses


def test_veto_without_a_candidate_row_blocks_every_producer() -> None:
    engine = make_engine()
    conn = engine._conn_or_raise()
    a, b = ingest(
        engine,
        sig("Zorvan", (T.email, "zorvan@quillworks.example")),
        sig("Maren Vantrask", (T.email, "maren@quillworks.example")),
    )
    with conn:
        storage.veto_pair(conn, a, b, "owner said no", NOW_S)
        conn.execute("DELETE FROM merge_candidates")
        conn.execute("UPDATE persons SET preferred_name = 'Zorvan Quillabrook' WHERE id = ?", (b,))
        conn.execute("DELETE FROM name_variants WHERE canonical_id = ?", (b,))
    context = resolution.match_context(conn)
    assert resolution.queue_scored_pair(conn, context, a, b, NOW_S, producer="t") == "vetoed"
    summary = engine.generate_merge_candidates()
    assert summary["skipped_vetoed"] == 1 and summary["inserted"] == 0


# ── The one producer ──────────────────────────────────────────────────────────


def test_bulk_pass_skips_pairs_that_already_share_an_identifier() -> None:
    engine = make_engine()
    conn = engine._conn_or_raise()
    a, b = ingest(
        engine,
        sig("Zorvan Quillabrook", (T.email, "zq1@example.com")),
        sig("Zorvan Quillabrook", (T.email, "zq2@example.org")),
    )
    with conn:
        conn.execute("DELETE FROM merge_candidates")
    assert engine.generate_merge_candidates()["inserted"] == 1
    again = engine.generate_merge_candidates()
    assert again["inserted"] == 0 and again["skipped_existing"] == 1

    context = resolution.match_context(conn)
    assert resolution.queue_scored_pair(conn, context, a, b, NOW_S, producer="t") == "existing"
    with conn:
        conn.execute("DELETE FROM merge_candidates")
        # A legacy cross-family row: the second person holds the first one's address as a
        # calendar address. The real lookup has to see through the email family.
        conn.execute(
            "INSERT INTO identifiers (canonical_id, identifier_type, value, normalized_value, "
            "source, observed_at) VALUES (?, 'calendar_email', ?, ?, 'legacy', ?)",
            (b, "zq1@example.com", "zq1@example.com", NOW_S),
        )
    summary = engine.generate_merge_candidates()
    assert summary["skipped_shared_identifier"] == 1 and summary["inserted"] == 0
    assert queue(engine) == []


def test_oversized_blocks_are_truncated_and_counted(monkeypatch: pytest.MonkeyPatch) -> None:
    engine = make_engine()
    ingest(
        engine,
        *(sig("Zorvan Quillabrook", (T.email, f"zq{i}@example.com")) for i in range(4)),
    )
    conn = engine._conn_or_raise()
    with conn:
        conn.execute("DELETE FROM merge_candidates")
    monkeypatch.setattr(resolution, "MAX_BLOCK_MEMBERS", 3)
    summary = engine.generate_merge_candidates()
    assert summary["blocks_truncated"] >= 1
    assert summary["pairs_evaluated"] == 3  # 3 of the 4 people, pairwise


def test_activation_review_scores_only_the_activated_person() -> None:
    engine = make_engine()
    conn = engine._conn_or_raise()
    ids = ingest(
        engine,
        sig("Zorvan Quillabrook", (T.email, "zq1@example.com")),
        sig("Zorvan Quillabrook", (T.email, "zq2@example.org")),
        sig("Maren Vantrask", (T.email, "mv1@example.com")),
        sig("Maren Vantrask", (T.email, "mv2@example.org")),
        sig("U0ABC123XYZ", (T.slack_uid, "U0ABC123XYZ")),
    )
    with conn:
        conn.execute("DELETE FROM merge_candidates")
        assert resolution.queue_activation_name_review(conn, ids[0], "Zorvan Quillabrook", NOW_S)
        assert not resolution.queue_activation_name_review(
            conn, ids[0], "Zorvan Quillabrook", NOW_S
        )
        # A record with no human name is in no block at all.
        assert not resolution.queue_activation_name_review(conn, ids[4], "U0ABC123XYZ", NOW_S)
    [candidate] = queue(engine)
    assert {candidate["a_canonical_id"], candidate["b_canonical_id"]} == set(ids[:2])


def test_candidate_generation_is_deterministic() -> None:
    def run() -> list[tuple[float, str]]:
        engine = make_engine()
        ingest(
            engine,
            sig("Zorvan Quillabrook", (T.email, "zq1@example.com")),
            sig("Zorvan Quillabrook", (T.email, "zq2@example.org")),
            sig("Robert Vantrask", (T.email, "rv@example.com")),
            sig("Bob Vantrask", (T.phone_e164, "+15550100107")),
            sig("Zorvan", (T.email, "z@quillworks.example")),
            sig("Zorvan Elowen", (T.email, "ze@quillworks.example")),
        )
        return [
            (float(c["score"]), json.dumps(levels(c), sort_keys=True))  # type: ignore[arg-type]
            for c in queue(engine)
        ]

    first = run()
    assert first == run() and len(first) >= 2


def test_evidence_builder_groups_identifiers_into_families() -> None:
    evidence = resolution._evidence_from_rows(
        "Zorvan Quillabrook",
        [("zorvanq", "email_local_part"), ("Zorvan Quillabrook", "apple_contacts"), ("  ", "x")],
        [
            ("email", "zorvanq@example.com"),
            ("calendar_email", "zq@example.org"),
            ("phone_e164", "+15550100108"),
            ("whatsapp_jid", "15550100108@s.whatsapp.net"),
            ("imessage_id", "zq@example.net"),
            ("imessage_id", "+15550100109"),
            ("org", "Quillworks"),
            ("slack_uid", "U1"),
            ("apple_contact_id", "card-1"),
        ],
    )
    assert evidence.emails == ("zorvanq@example.com", "zq@example.net", "zq@example.org")
    assert evidence.phones == ("+15550100108", "+15550100109", "15550100108@s.whatsapp.net")
    assert evidence.orgs == ("Quillworks",)
    assert evidence.accounts == (("slack_uid", "U1"),)
    by_name = {n.value: (n.derived_from, n.origins) for n in evidence.names}
    # A single word that is just the record's own mailbox local part is mailbox-derived, and
    # the mailbox it came from is kept so a shared origin can be counted once.
    assert by_name == {
        "Zorvan Quillabrook": ("", ()),
        "zorvanq": ("mailbox", ("zorvanq@example.com",)),
    }


def test_evidence_builder_keeps_whatsapp_privacy_ids_out_of_the_phone_family() -> None:
    evidence = resolution._evidence_from_rows(
        "Zorvan Quillabrook",
        [],
        [
            ("whatsapp_phone", "+15550100108"),
            ("whatsapp_user_jid", "15550100109@s.whatsapp.net"),
            ("whatsapp_jid", "15550100110@c.us"),
            ("whatsapp_jid", "15550100111@lid"),
            ("whatsapp_user_jid", "group-chat@g.us"),
        ],
    )
    assert evidence.phones == ("+15550100108", "15550100109@s.whatsapp.net", "15550100110@c.us")
    assert evidence.accounts == (
        ("whatsapp_account", "15550100111@lid"),
        ("whatsapp_account", "group-chat@g.us"),
    )


def bare_person(
    engine: PeopleEngine,
    person_id: str,
    name: str,
    name_source: str,
    *identifiers: tuple[str, str],
) -> str:
    """A person written straight to storage: the legacy shapes ingest can no longer produce."""
    conn = engine._conn_or_raise()
    with conn:
        storage.create_person(conn, person_id, name, NOW_S)
        storage.upsert_name_variant(conn, person_id, name, name_source)
        for identifier_type, value in identifiers:
            # Raw rows: ``storage.insert_identifier`` now refuses a second open holder of one
            # address across the email family, but stores written before that guard have them.
            conn.execute(
                "INSERT INTO identifiers (canonical_id, identifier_type, value, "
                "normalized_value, source, observed_at) VALUES (?, ?, ?, ?, 'legacy', ?)",
                (person_id, identifier_type, value, value, NOW_S),
            )
    return person_id


def test_name_parsed_from_one_shared_mailbox_scores_as_the_mailbox_alone() -> None:
    """Review #20, through storage: two legacy records hold one mailbox under different
    email-family types, and each got its only name by parsing that mailbox."""
    engine = make_engine()
    mailbox = "zorvan.quillabrook@quillworks.example"
    a = bare_person(
        engine,
        "00000000-0000-4000-8000-0000000000a1",
        "Zorvan Quillabrook",
        "email_local_part",
        ("email", mailbox),
    )
    b = bare_person(
        engine,
        "00000000-0000-4000-8000-0000000000a2",
        "Zorvan Quillabrook",
        "email_local_part",
        ("calendar_email", mailbox),
    )
    conn = engine._conn_or_raise()
    result, _ = resolution._score_candidate(conn, resolution.match_context(conn), a, b)
    name_line, email_line = result.line("name"), result.line("email")
    assert name_line is not None and email_line is not None
    assert email_line.level == "exact_mailbox"
    assert name_line.weight == 0.0 and name_line.suppressed
    assert result.posterior == pytest.approx(
        matching.posterior_from_weights(matching.DEFAULT_MODEL.prior, [email_line.weight])
    )
    assert not matching.reaches_review(result)


def test_same_mailbox_scores_at_least_as_high_as_two_mailboxes_at_its_domain() -> None:
    """Review #21, through storage: a full name and a bare given name, independently written
    down, at one small company. Sharing the mailbox itself must not score below sharing only
    the domain. (Neither name is the mailbox's local part, so neither is mailbox-derived.)"""

    def score(second_type: str, second_mailbox: str) -> matching.MatchResult:
        engine = make_engine()
        a = bare_person(
            engine,
            "00000000-0000-4000-8000-0000000000b1",
            "Liora Quillmere",
            "contacts",
            ("email", "lq@quillworks.example"),
        )
        b = bare_person(
            engine,
            "00000000-0000-4000-8000-0000000000b2",
            "Liora",
            "chat",
            (second_type, second_mailbox),
        )
        conn = engine._conn_or_raise()
        return resolution._score_candidate(conn, resolution.match_context(conn), a, b)[0]

    domain_only = score("email", "frontdesk@quillworks.example")
    same_mailbox = score("calendar_email", "lq@quillworks.example")
    assert domain_only.line("email").level == "same_small_domain"  # type: ignore[union-attr]
    assert same_mailbox.line("email").level == "exact_mailbox"  # type: ignore[union-attr]
    assert same_mailbox.line("name").level == "given_only_small_context"  # type: ignore[union-attr]
    assert same_mailbox.posterior > domain_only.posterior >= matching.REVIEW_THRESHOLD


def test_whatsapp_privacy_id_with_a_phone_numbers_digits_is_not_that_phone() -> None:
    """Review #20: an ``@lid`` account id is not a telephone number, whatever its digits."""
    engine = make_engine()
    ingest(
        engine,
        sig("Zorvan", (T.phone_e164, "+15550100123")),
        sig("Zorvan", (T.whatsapp_jid, "15550100123@lid")),
        sig("Maren", (T.phone_e164, "+15550100124")),
        sig("Maren", (T.whatsapp_jid, "15550100124@s.whatsapp.net")),
    )
    conn = engine._conn_or_raise()
    context = resolution.match_context(conn)
    by_name: dict[str, list[str]] = {}
    for person_id, evidence in context.evidence.items():
        by_name.setdefault(evidence.names[0].value, []).append(person_id)
    privacy, _ = resolution._score_candidate(conn, context, *by_name["Zorvan"])
    phone_based, _ = resolution._score_candidate(conn, context, *by_name["Maren"])
    assert privacy.line("phone").level == "not_comparable"  # type: ignore[union-attr]
    assert phone_based.line("phone").level == "same_number"  # type: ignore[union-attr]
    assert phone_based.posterior > privacy.posterior


def test_frequency_cache_rebuilds_only_after_the_store_has_drifted() -> None:
    engine = make_engine()
    conn = engine._conn_or_raise()
    ingest(engine, sig("Zorvan Quillabrook", (T.email, "zq@example.com")))
    cache = resolution.FrequencyCache()
    first = cache.current(conn)
    ingest(engine, sig("Maren Vantrask", (T.email, "mv@example.com")))
    assert cache.current(conn) is first
    ingest(
        engine,
        *(
            sig(f"Person{chr(97 + i)} Elowen", (T.email, f"p{i}@example.com"))
            for i in range(resolution.FREQUENCY_CACHE_SLACK + 1)
        ),
    )
    rebuilt = cache.current(conn)
    assert rebuilt is not first and rebuilt.population > first.population


# ── LLM proposals go through the same scorer ──────────────────────────────────


def test_llm_proposal_without_supporting_evidence_is_not_queued() -> None:
    engine = make_engine()
    conn = engine._conn_or_raise()
    a, b, c = ingest(
        engine,
        sig("Zorvan", (T.email, "z1@example.com")),
        sig("Zorvan Quillabrook", (T.email, "zq@example.org")),
        sig("Zorvan Quillabrook", (T.phone_e164, "+15550100110")),
    )
    with conn:
        conn.execute("DELETE FROM merge_candidates")
        storage.veto_pair(conn, b, c, "owner said no", NOW_S)
        queued = suggest_llm_candidates(
            conn,
            NOW_S,
            enabled=True,
            proposer=lambda _conn: [
                ProposedPair(a, b, 0.99, "same first name"),  # weak: a model's opinion only
                ProposedPair(b, c, 0.99, "same full name"),  # strong, but vetoed
            ],
        )
    assert queued == []
    assert conn.execute("SELECT COUNT(*) FROM merge_candidates").fetchone()[0] == 0


def test_llm_proposal_with_supporting_evidence_records_both_explanations() -> None:
    engine = make_engine()
    conn = engine._conn_or_raise()
    a, b = ingest(
        engine,
        sig("Zorvan Quillabrook", (T.email, "zq@example.com")),
        sig("Zorvan Quillabrook", (T.phone_e164, "+15550100111")),
    )
    with conn:
        conn.execute("DELETE FROM merge_candidates")
        [candidate_id] = suggest_llm_candidates(
            conn,
            NOW_S,
            enabled=True,
            proposer=lambda _conn: [ProposedPair(a, b, 0.4, "same person")],
        )
    candidate = storage.get_merge_candidate(conn, candidate_id)
    reasons = candidate["reasons"]
    assert reasons["source"] == "llm" and reasons["llm_confidence"] == 0.4
    assert "source_run_id" not in reasons
    # The score is the scorer's posterior — the model's confidence never enters it.
    assert candidate["score"] == reasons["posterior"] != 0.4


def test_relationship_gate_allows_a_first_name_pair_in_one_sphere_but_the_drain_still_queues() -> (
    None
):
    """The gate's answer is context for the owner; without a hard link nothing merges."""
    engine = make_engine()
    a, b = ingest(
        engine,
        sig("Zorvan", (T.email, "zorvan@quillworks.example")),
        sig("Zorvan Quillabrook", (T.email, "zq@quillworks.example")),
    )
    [candidate] = queue(engine)

    class SameSphere:
        def get_sphere(self, _canonical_id: CanonicalID) -> str:
            return "work"

        def share_thread(self, _a: CanonicalID, _b: CanonicalID) -> bool:
            return False

    assert resolution.relationship_merge_allowed(
        SameSphere(), a, b, has_identifier_link=False, first_name_only=True
    ) == (True, "allowed")
    conn = engine._conn_or_raise()
    with conn:
        outcome = resolution.run_deep_dive(conn, str(candidate["id"]), NOW_S, reader=SameSphere())
    assert outcome == "queued" and no_merge_happened(engine)
