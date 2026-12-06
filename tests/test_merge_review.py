"""Tests for merge_candidates queue and name_variants tracking.

Sections 9-12 of the people-merge-review change.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from universal_contacts import storage
from universal_contacts.engine import PeopleEngine
from universal_contacts.errors import CandidateNotFoundError, InvalidCandidateStateError
from universal_contacts.matching import REVIEW_THRESHOLD
from universal_contacts.schemas.evidence import IdentitySignal
from universal_contacts.schemas.identity import (
    IdentifierType,
    IdentityName,
    IdentityNameKind,
    RawIdentifier,
)
from universal_contacts.schemas.ids import CanonicalID
from universal_contacts.testing.factories import make_identifier as _make_identifier
from universal_contacts.testing.factories import make_identity_signal as _make_identity_signal

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

NOW = datetime(2024, 1, 15, 12, 0, 0, tzinfo=UTC)
CONTACTS_FIXTURES = Path(__file__).parent / "fixtures" / "contacts"
NEAR_MISS_MERGE = CONTACTS_FIXTURES / "near_miss_merge.json"
CALENDAR_NAME_VARIANT = CONTACTS_FIXTURES / "calendar_new_name_variant.json"


def make_engine(threshold: float = 0.85) -> PeopleEngine:
    engine = PeopleEngine(db_path=":memory:", now=NOW, soft_merge_threshold=threshold)
    engine.initialize()
    return engine


def make_identifier(itype: IdentifierType, value: str, source: str = "test") -> RawIdentifier:
    # Thin local-signature wrapper over the shared canonical builder (RZI-014).
    return _make_identifier(value, identifier_type=itype, source=source, observed_at=NOW)


def make_signal(
    identifiers: list[RawIdentifier],
    source: str = "test",
    co_occurrence_context: str = "test signal",
    display_name: str | None = None,
) -> IdentitySignal:
    # Thin local-signature wrapper over the shared canonical builder (RZI-014).
    return _make_identity_signal(
        identifiers,
        display_name=(
            IdentityName(value=display_name, source=source, confidence=0.8)
            if display_name
            else None
        ),
        source=source,
        co_occurrence_context=co_occurrence_context,
        observed_at=NOW,
    )


def load_signals(path: Path) -> list[IdentitySignal]:
    raw = path.read_text()
    items = json.loads(raw)
    return [IdentitySignal.model_validate_json(json.dumps(item)) for item in items]


# ---------------------------------------------------------------------------
# 9. merge_candidates -- unit tests
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_near_miss_queues_as_pending_candidate() -> None:
    """Two persons sharing a soft key and a nickname-level name → pending candidate, separate."""
    # Michael Chen / Mike Chen share a URL: scored by the probabilistic matcher, never merged.
    engine = make_engine(threshold=0.99)

    # Person A: apple_contact_id + URL
    sig_a = IdentitySignal(
        identifiers=[
            make_identifier(IdentifierType.apple_contact_id, "contact-nmq-A"),
            make_identifier(IdentifierType.url, "https://test-nmq.io"),
        ],
        co_occurrence_context="test identity",
        display_name=IdentityName(value="Michael Chen", source="test", confidence=0.8),
        source="test",
        observed_at=NOW,
    )
    engine.assert_identities([sig_a])
    assert engine.health()["person_count"] == 1

    # Person B: different contact + same URL + similar name → near-miss
    sig_b = IdentitySignal(
        identifiers=[
            make_identifier(IdentifierType.apple_contact_id, "contact-nmq-B"),
            make_identifier(IdentifierType.url, "https://test-nmq.io"),
        ],
        co_occurrence_context="test identity",
        display_name=IdentityName(value="Mike Chen", source="test", confidence=0.8),
        source="test",
        observed_at=NOW,
    )
    engine.assert_identities([sig_b])

    # Both persons remain separate
    assert engine.health()["person_count"] == 2
    # One pending candidate
    assert engine.health()["pending_candidates"] == 1
    candidates = engine.get_pending_candidates()
    assert len(candidates) == 1
    assert candidates[0]["status"] == "pending"
    assert REVIEW_THRESHOLD <= candidates[0]["score"] < 1.0


@pytest.mark.unit
def test_below_review_threshold_discarded() -> None:
    """Score < 0.60 produces no merge_candidates row."""
    # A score below 0.60 means sharing a URL with very different names.
    # We force it by setting threshold=0.99 and using completely unrelated names.
    engine = make_engine(threshold=0.99)

    sig_a = IdentitySignal(
        identifiers=[
            make_identifier(IdentifierType.apple_contact_id, "contact-brt-A"),
            make_identifier(IdentifierType.url, "https://big-company.com"),
        ],
        co_occurrence_context="test identity",
        display_name=IdentityName(value="Alice Chen", source="test", confidence=0.8),
        source="test",
        observed_at=NOW,
    )
    engine.assert_identities([sig_a])

    # Very different name + same URL → score ≈ 0.40-0.50 (below 0.60)
    sig_b = IdentitySignal(
        identifiers=[
            make_identifier(IdentifierType.apple_contact_id, "contact-brt-B"),
            make_identifier(IdentifierType.url, "https://big-company.com"),
        ],
        co_occurrence_context="test identity",
        display_name=IdentityName(value="Bob Martinez", source="test", confidence=0.8),
        source="test",
        observed_at=NOW,
    )
    engine.assert_identities([sig_b])

    assert engine.health()["person_count"] == 2
    assert engine.health()["pending_candidates"] == 0
    assert engine.get_pending_candidates() == []


@pytest.mark.unit
def test_accept_merge_consolidates_persons() -> None:
    """Pending candidate + accept_merge → person_count - 1, status accepted, returns CanonicalID."""
    engine = make_engine(threshold=0.99)

    for contact_id, name in [("contact-am-A", "Michael Chen"), ("contact-am-B", "Mike Chen")]:
        engine.assert_identities(
            [
                IdentitySignal(
                    identifiers=[
                        make_identifier(IdentifierType.apple_contact_id, contact_id),
                        make_identifier(IdentifierType.url, "https://test-am.io"),
                    ],
                    co_occurrence_context="test identity",
                    display_name=IdentityName(value=name, source="test", confidence=0.8),
                    source="test",
                    observed_at=NOW,
                )
            ]
        )

    assert engine.health()["person_count"] == 2
    assert engine.health()["pending_candidates"] == 1

    candidate = engine.get_pending_candidates()[0]
    winner = engine.accept_merge(candidate["id"])

    assert isinstance(winner, CanonicalID)
    assert engine.health()["person_count"] == 1
    assert engine.health()["pending_candidates"] == 0

    # Candidate row is now accepted
    conn = engine._conn_or_raise()
    row = conn.execute(
        "SELECT status FROM merge_candidates WHERE id = ?",
        (candidate["id"],),
    ).fetchone()
    assert row[0] == "accepted"


@pytest.mark.unit
def test_accept_merge_raises_on_unknown_id() -> None:
    engine = make_engine()
    with pytest.raises(CandidateNotFoundError):
        engine.accept_merge("nonexistent-candidate-id")


@pytest.mark.unit
def test_accept_merge_raises_on_non_pending() -> None:
    engine = make_engine(threshold=0.99)

    for contact_id, name in [("contact-anp-A", "Michael Chen"), ("contact-anp-B", "Mike Chen")]:
        engine.assert_identities(
            [
                IdentitySignal(
                    identifiers=[
                        make_identifier(IdentifierType.apple_contact_id, contact_id),
                        make_identifier(IdentifierType.url, "https://test-anp.io"),
                    ],
                    co_occurrence_context="test identity",
                    display_name=IdentityName(value=name, source="test", confidence=0.8),
                    source="test",
                    observed_at=NOW,
                )
            ]
        )

    candidate = engine.get_pending_candidates()[0]
    engine.reject_merge(candidate["id"])  # move to rejected

    with pytest.raises(InvalidCandidateStateError):
        engine.accept_merge(candidate["id"])


@pytest.mark.unit
def test_reject_merge_inserts_veto() -> None:
    """Pending candidate + reject_merge → veto row exists, candidate status = rejected."""
    engine = make_engine(threshold=0.99)

    for contact_id, name in [("contact-rmi-A", "Michael Chen"), ("contact-rmi-B", "Mike Chen")]:
        engine.assert_identities(
            [
                IdentitySignal(
                    identifiers=[
                        make_identifier(IdentifierType.apple_contact_id, contact_id),
                        make_identifier(IdentifierType.url, "https://test-rmi.io"),
                    ],
                    co_occurrence_context="test identity",
                    display_name=IdentityName(value=name, source="test", confidence=0.8),
                    source="test",
                    observed_at=NOW,
                )
            ]
        )

    candidate = engine.get_pending_candidates()[0]
    engine.reject_merge(candidate["id"])

    conn = engine._conn_or_raise()
    row = conn.execute(
        "SELECT status FROM merge_candidates WHERE id = ?",
        (candidate["id"],),
    ).fetchone()
    assert row[0] == "rejected"

    veto_rows = conn.execute("SELECT * FROM merge_veto").fetchall()
    assert len(veto_rows) >= 1


@pytest.mark.unit
def test_reject_merge_prevents_requeue() -> None:
    """After reject_merge, re-asserting near-miss signals does NOT create a new candidate."""
    engine = make_engine(threshold=0.99)

    def _assert_pair() -> None:
        for contact_id, name in [
            ("contact-rpr-A", "Michael Chen"),
            ("contact-rpr-B", "Mike Chen"),
        ]:
            engine.assert_identities(
                [
                    IdentitySignal(
                        identifiers=[
                            make_identifier(IdentifierType.apple_contact_id, contact_id),
                            make_identifier(IdentifierType.url, "https://test-rpr.io"),
                        ],
                        co_occurrence_context="test identity",
                        display_name=IdentityName(value=name, source="test", confidence=0.8),
                        source="test",
                        observed_at=NOW,
                    )
                ]
            )

    _assert_pair()
    assert engine.health()["pending_candidates"] == 1

    candidate = engine.get_pending_candidates()[0]
    engine.reject_merge(candidate["id"])

    # Re-assert same signals -- veto should block re-queueing
    _assert_pair()

    conn = engine._conn_or_raise()
    total_candidates = conn.execute("SELECT COUNT(*) FROM merge_candidates").fetchone()[0]
    assert total_candidates == 1  # still just the one (now rejected) row


@pytest.mark.unit
def test_reject_merge_raises_on_unknown_id() -> None:
    engine = make_engine()
    with pytest.raises(CandidateNotFoundError):
        engine.reject_merge("nonexistent-candidate-id")


@pytest.mark.unit
def test_get_pending_candidates_ordered_by_score() -> None:
    """Three candidates at different scores are returned in DESC order."""
    from uuid import uuid4

    from universal_contacts import storage

    engine = make_engine()
    conn = engine._conn_or_raise()

    # Insert three fake persons
    for i in range(6):
        storage.create_person(conn, f"person-{i}", f"Person {i}", NOW.isoformat())

    # Insert candidates at different scores
    for i, score in enumerate([0.65, 0.80, 0.72]):
        storage.insert_merge_candidate(
            conn,
            str(uuid4()),
            f"person-{i * 2}",
            f"person-{i * 2 + 1}",
            score,
            {"score": score},
            NOW.isoformat(),
        )
    conn.commit()

    candidates = engine.get_pending_candidates()
    scores = [c["score"] for c in candidates]
    assert scores == sorted(scores, reverse=True)
    assert len(scores) == 3


@pytest.mark.unit
def test_duplicate_candidate_pair_not_reinserted() -> None:
    """Asserting the same near-miss twice results in exactly one candidate row."""
    engine = make_engine(threshold=0.99)

    sig_a = IdentitySignal(
        identifiers=[
            make_identifier(IdentifierType.apple_contact_id, "contact-dup-A"),
            make_identifier(IdentifierType.url, "https://test-dup.io"),
        ],
        co_occurrence_context="test identity",
        display_name=IdentityName(value="Michael Chen", source="test", confidence=0.8),
        source="test",
        observed_at=NOW,
    )
    engine.assert_identities([sig_a])

    sig_b = IdentitySignal(
        identifiers=[
            make_identifier(IdentifierType.apple_contact_id, "contact-dup-B"),
            make_identifier(IdentifierType.url, "https://test-dup.io"),
        ],
        co_occurrence_context="test identity",
        display_name=IdentityName(value="Mike Chen", source="test", confidence=0.8),
        source="test",
        observed_at=NOW,
    )
    # Assert signal B twice -- should only queue one candidate
    engine.assert_identities([sig_b])
    engine.assert_identities([sig_b])

    conn = engine._conn_or_raise()
    count = conn.execute("SELECT COUNT(*) FROM merge_candidates").fetchone()[0]
    assert count == 1


@pytest.mark.unit
def test_accept_merge_identifiers_consolidated() -> None:
    """After accept_merge, the winning canonical has all identifiers from both persons."""
    engine = make_engine(threshold=0.99)

    sig_a = IdentitySignal(
        identifiers=[
            make_identifier(IdentifierType.apple_contact_id, "contact-aic-A"),
            make_identifier(IdentifierType.url, "https://test-aic.io"),
        ],
        co_occurrence_context="test identity",
        display_name=IdentityName(value="Michael Chen", source="test", confidence=0.8),
        source="test",
        observed_at=NOW,
    )
    sig_b = IdentitySignal(
        identifiers=[
            make_identifier(IdentifierType.apple_contact_id, "contact-aic-B"),
            make_identifier(IdentifierType.url, "https://test-aic.io"),
        ],
        co_occurrence_context="test identity",
        display_name=IdentityName(value="Mike Chen", source="test", confidence=0.8),
        source="test",
        observed_at=NOW,
    )
    engine.assert_identities([sig_a])
    engine.assert_identities([sig_b])

    candidate = engine.get_pending_candidates()[0]
    winner_id = engine.accept_merge(candidate["id"])

    winner_summary = engine.get_person(winner_id)
    assert winner_summary is not None
    ident_values = {i.value for i in winner_summary.identifiers}
    assert "contact-aic-A" in ident_values
    assert "contact-aic-B" in ident_values

    # Loser is soft-deleted (never hard-deleted): the row stays as merge provenance.
    conn = engine._conn_or_raise()
    loser_id = (
        candidate["a_canonical_id"]
        if str(winner_id.value) == candidate["b_canonical_id"]
        else candidate["b_canonical_id"]
    )
    row = conn.execute(
        "SELECT is_active, merged_into_canonical_id FROM persons WHERE id = ?", (loser_id,)
    ).fetchone()
    assert row == (0, str(winner_id.value))
    assert not storage.is_live_person(conn, loser_id)


# ---------------------------------------------------------------------------
# 10. merge_candidates -- fixture (end-to-end) tests
# ---------------------------------------------------------------------------


@pytest.mark.fixture
def test_near_miss_fixture_queues_candidate() -> None:
    """near_miss_merge.json → person_count == 2, pending_candidates == 1, score in review."""
    signals = load_signals(NEAR_MISS_MERGE)
    assert len(signals) == 2

    engine = make_engine()
    engine.assert_identities(signals)

    assert engine.health()["person_count"] == 2
    assert engine.health()["pending_candidates"] == 1

    candidate = engine.get_pending_candidates()[0]
    assert REVIEW_THRESHOLD <= candidate["score"] < 1.0


@pytest.mark.fixture
def test_accept_merge_workflow() -> None:
    """Load near_miss_merge.json, queue candidate, accept → person_count==1, identifiers merged."""
    signals = load_signals(NEAR_MISS_MERGE)
    engine = make_engine()
    engine.assert_identities(signals)

    candidate = engine.get_pending_candidates()[0]
    winner_id = engine.accept_merge(candidate["id"])

    assert engine.health()["person_count"] == 1
    winner_summary = engine.get_person(winner_id)
    assert winner_summary is not None
    ident_values = {i.value for i in winner_summary.identifiers}
    # Both apple_contact_ids must be on the winner
    assert "contact-near-miss-A" in ident_values
    assert "contact-near-miss-B" in ident_values


@pytest.mark.fixture
def test_reject_merge_workflow() -> None:
    """Load near_miss_merge.json, reject → person_count==2, re-assert does not add new candidate."""
    signals = load_signals(NEAR_MISS_MERGE)
    engine = make_engine()
    engine.assert_identities(signals)

    assert engine.health()["pending_candidates"] == 1
    candidate = engine.get_pending_candidates()[0]
    engine.reject_merge(candidate["id"])

    assert engine.health()["person_count"] == 2

    # Re-assert same signals -- veto must block re-queue
    engine.assert_identities(signals)

    conn = engine._conn_or_raise()
    total = conn.execute("SELECT COUNT(*) FROM merge_candidates").fetchone()[0]
    assert total == 1  # still just the original (now rejected) row


@pytest.mark.fixture
def test_merge_review_determinism() -> None:
    """Processing near_miss_merge.json twice → same score, same partition (2p, 1 candidate)."""
    signals = load_signals(NEAR_MISS_MERGE)

    def partition(ids: list) -> frozenset:
        groups: dict[str, list[int]] = {}
        for i, cid in enumerate(ids):
            key = str(cid.value)
            groups.setdefault(key, []).append(i)
        return frozenset(tuple(sorted(g)) for g in groups.values())

    engine1 = make_engine()
    ids1 = engine1.assert_identities(signals)
    score1 = engine1.get_pending_candidates()[0]["score"]

    engine2 = make_engine()
    ids2 = engine2.assert_identities(signals)
    score2 = engine2.get_pending_candidates()[0]["score"]

    assert partition(ids1) == partition(ids2)
    assert score1 == score2
    assert engine1.health()["person_count"] == 2
    assert engine1.health()["pending_candidates"] == 1


# ---------------------------------------------------------------------------
# 11. name_variants -- unit tests
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_name_variant_recorded_on_first_signal() -> None:
    """After assert_identities with named context, variant row exists with observed_count=1."""
    engine = make_engine()
    sig = make_signal(
        [make_identifier(IdentifierType.email, "marcus@example.com")],
        source="apple_contacts",
        co_occurrence_context="apple contacts identity",
        display_name="Marcus Chen",
    )
    [cid] = engine.assert_identities([sig])
    variants = engine.get_name_variants(str(cid.value))
    assert any(v["variant"] == "Marcus Chen" and v["observed_count"] == 1 for v in variants)


@pytest.mark.unit
def test_name_variant_count_increments() -> None:
    """A semantically DISTINCT second observation → observed_count == 2.

    Under the projection replay contract (identity-projection-replay-contract), a byte-identical
    re-assertion is a cache hit with zero resolver side effects — it does NOT re-count the name.
    Only a semantically distinct observation (here: a different co-occurrence context) re-enters
    the resolver and increments the variant count.
    """
    engine = make_engine()
    sig1 = make_signal(
        [make_identifier(IdentifierType.email, "marcus2@example.com")],
        source="apple_contacts",
        co_occurrence_context="apple contacts identity",
        display_name="Marcus Chen",
    )
    [cid] = engine.assert_identities([sig1])

    # Identical semantic content → replay hit → no re-count.
    engine.assert_identities([sig1])
    variants = engine.get_name_variants(str(cid.value))
    mc = next(v for v in variants if v["variant"] == "Marcus Chen")
    assert mc["observed_count"] == 1

    # Distinct observation of the same name → resolver path → count increments.
    sig2 = make_signal(
        [make_identifier(IdentifierType.email, "marcus2@example.com")],
        source="gmail",
        co_occurrence_context="gmail correspondence identity",
        display_name="Marcus Chen",
    )
    engine.assert_identities([sig2])

    variants = engine.get_name_variants(str(cid.value))
    mc = next(v for v in variants if v["variant"] == "Marcus Chen")
    assert mc["observed_count"] == 2


@pytest.mark.unit
def test_preferred_name_promoted_at_threshold() -> None:
    """3 signals with 'Marcus Chen' context → preferred_name updated from initial value."""
    engine = make_engine()
    # Initial signal gives preferred_name from email local part, not context name
    sig_initial = IdentitySignal(
        identifiers=[make_identifier(IdentifierType.email, "marcus3@example.com")],
        co_occurrence_context="apple contacts identity",
        display_name=IdentityName(value="Marcus", source="apple_contacts", confidence=0.8),
        source="apple_contacts",
        observed_at=NOW,
    )
    [cid] = engine.assert_identities([sig_initial])

    # Three more DISTINCT observations of "Marcus Chen" → should promote. (Replay contract:
    # a byte-identical re-assertion is a cache hit and would not re-count the name.)
    for i in range(3):
        sig = IdentitySignal(
            identifiers=[make_identifier(IdentifierType.email, "marcus3@example.com")],
            co_occurrence_context=f"apple contacts identity observation {i}",
            display_name=IdentityName(value="Marcus Chen", source="apple_contacts", confidence=0.8),
            source="apple_contacts",
            observed_at=NOW,
        )
        engine.assert_identities([sig])

    person = engine.get_person(cid)
    assert person is not None
    assert person.preferred_name == "Marcus Chen"


@pytest.mark.unit
def test_preferred_name_not_downgraded() -> None:
    """A high-count preferred_name is not displaced by a lower-count variant."""
    engine = make_engine()

    # Establish "Marcus Chen" as preferred (3+ observations)
    for _ in range(3):
        sig = IdentitySignal(
            identifiers=[make_identifier(IdentifierType.email, "marcus4@example.com")],
            co_occurrence_context="apple contacts identity",
            display_name=IdentityName(value="Marcus Chen", source="apple_contacts", confidence=0.8),
            source="apple_contacts",
            observed_at=NOW,
        )
        [cid] = engine.assert_identities([sig])

    person = engine.get_person(cid)
    assert person is not None
    assert person.preferred_name == "Marcus Chen"

    # One signal with just "Marcus" -- count becomes 1, should not displace "Marcus Chen" (count=3)
    engine.assert_identities(
        [
            IdentitySignal(
                identifiers=[make_identifier(IdentifierType.email, "marcus4@example.com")],
                co_occurrence_context="apple contacts identity",
                display_name=IdentityName(value="Marcus", source="apple_contacts", confidence=0.8),
                source="apple_contacts",
                observed_at=NOW,
            )
        ]
    )

    person = engine.get_person(cid)
    assert person is not None
    assert person.preferred_name == "Marcus Chen"


@pytest.mark.unit
def test_greeting_name_candidate_is_recorded_but_not_promoted_without_corroboration() -> None:
    engine = make_engine()
    phone = "+15550101235"

    [cid] = engine.assert_identities(
        [
            IdentitySignal(
                identifiers=[make_identifier(IdentifierType.phone_e164, phone)],
                co_occurrence_context="chat identity",
                source="imessage",
                observed_at=NOW,
            )
        ]
    )
    engine.assert_identities(
        [
            IdentitySignal(
                identifiers=[make_identifier(IdentifierType.phone_e164, phone)],
                co_occurrence_context="day-pass name candidate",
                display_name=IdentityName(
                    value="Alice",
                    source="inferred-from-greeting",
                    confidence=0.45,
                    kind=IdentityNameKind.candidate,
                ),
                source="day_pass",
                observed_at=NOW,
            )
        ]
    )

    person = engine.get_person(cid)
    assert person is not None
    assert person.preferred_name == phone
    variants = engine.get_name_variants(str(cid.value))
    assert any(v["variant"] == "Alice" for v in variants)


@pytest.mark.unit
def test_greeting_name_candidate_promotes_when_existing_variant_corroborates() -> None:
    engine = make_engine()
    phone = "+15550101236"

    [cid] = engine.assert_identities(
        [
            IdentitySignal(
                identifiers=[make_identifier(IdentifierType.phone_e164, phone)],
                co_occurrence_context="push-name identity",
                display_name=IdentityName(
                    value="Stephen/Steve",
                    source="whatsapp_pushname",
                    confidence=0.45,
                    kind=IdentityNameKind.candidate,
                ),
                source="whatsapp_local",
                observed_at=NOW,
            )
        ]
    )
    engine.assert_identities(
        [
            IdentitySignal(
                identifiers=[make_identifier(IdentifierType.phone_e164, phone)],
                co_occurrence_context="day-pass name candidate",
                display_name=IdentityName(
                    value="Steve",
                    source="inferred-from-greeting",
                    confidence=0.45,
                    kind=IdentityNameKind.candidate,
                ),
                source="day_pass",
                observed_at=NOW,
            )
        ]
    )

    person = engine.get_person(cid)
    assert person is not None
    assert person.preferred_name == "Steve"


@pytest.mark.unit
def test_no_variant_from_context_without_separator() -> None:
    """co_occurrence_context with no ': ' → no name_variants row."""
    engine = make_engine()
    sig = make_signal(
        [make_identifier(IdentifierType.email, "no-sep@example.com")],
        co_occurrence_context="calendar attendee",
    )
    [cid] = engine.assert_identities([sig])
    variants = engine.get_name_variants(str(cid.value))
    assert variants == []


@pytest.mark.unit
def test_get_name_variants_ordered_by_count() -> None:
    """Returns variants in observed_count DESC order."""
    engine = make_engine()
    email = "order-test@example.com"

    # Add "Marcus Chen" 3x, "Marc" 1x, "M. Chen" 2x. Each observation carries a distinct
    # co-occurrence context: under the projection replay contract a byte-identical re-assertion
    # is a cache hit with zero resolver side effects and would not re-count the variant.
    for i in range(3):
        engine.assert_identities(
            [
                IdentitySignal(
                    identifiers=[make_identifier(IdentifierType.email, email)],
                    co_occurrence_context=f"test identity observation {i}",
                    display_name=IdentityName(value="Marcus Chen", source="test", confidence=0.8),
                    source="test",
                    observed_at=NOW,
                )
            ]
        )
    engine.assert_identities(
        [
            IdentitySignal(
                identifiers=[make_identifier(IdentifierType.email, email)],
                co_occurrence_context="test identity",
                display_name=IdentityName(value="Marc", source="test", confidence=0.8),
                source="test",
                observed_at=NOW,
            )
        ]
    )
    for i in range(2):
        engine.assert_identities(
            [
                IdentitySignal(
                    identifiers=[make_identifier(IdentifierType.email, email)],
                    co_occurrence_context=f"test identity observation {i}",
                    display_name=IdentityName(value="M. Chen", source="test", confidence=0.8),
                    source="test",
                    observed_at=NOW,
                )
            ]
        )

    [cid] = engine.assert_identities(
        [
            IdentitySignal(
                identifiers=[make_identifier(IdentifierType.email, email)],
                co_occurrence_context="test identity",
                display_name=IdentityName(value="Marcus Chen", source="test", confidence=0.8),
                source="test",
                observed_at=NOW,
            )
        ]
    )
    variants = engine.get_name_variants(str(cid.value))
    counts = [v["observed_count"] for v in variants]
    assert counts == sorted(counts, reverse=True)
    # Marcus Chen should be first (4 occurrences after loop + last call)
    assert variants[0]["variant"] == "Marcus Chen"


@pytest.mark.unit
def test_get_name_variants_raises_for_unknown_canonical() -> None:
    """PersonNotFoundError raised for unknown canonical_id."""
    from universal_contacts.errors import PersonNotFoundError

    engine = make_engine()
    with pytest.raises(PersonNotFoundError):
        engine.get_name_variants("00000000-0000-0000-0000-000000000000")


# ---------------------------------------------------------------------------
# 12. name_variants -- fixture tests
# ---------------------------------------------------------------------------


@pytest.mark.fixture
def test_calendar_signal_adds_name_variant() -> None:
    """Load calendar_new_name_variant.json → person_count == 1, variants contain both names."""
    signals = load_signals(CALENDAR_NAME_VARIANT)
    assert len(signals) == 2

    engine = make_engine()
    ids = engine.assert_identities(signals)

    # Both signals resolve to the same person via shared email (hard-key match)
    assert engine.health()["person_count"] == 1
    assert ids[0] == ids[1]

    canonical_id = str(ids[0].value)
    variants = engine.get_name_variants(canonical_id)
    variant_names = {v["variant"] for v in variants}
    assert "Marcus Chen" in variant_names
    assert "Marcus" in variant_names


@pytest.mark.fixture
def test_calendar_signals_do_not_override_contacts_preferred_name() -> None:
    """Repeated Calendar labels remain variants and cannot override a curated Contacts name."""
    engine = make_engine()

    # Initial contacts signal: "Marcus" (short name from email local part)
    engine.assert_identities(
        [
            IdentitySignal(
                identifiers=[
                    make_identifier(IdentifierType.email, "mchen-cal@example.com"),
                    make_identifier(IdentifierType.apple_contact_id, "contact-pnpacs"),
                ],
                co_occurrence_context="apple contacts identity",
                display_name=IdentityName(value="Marcus", source="apple_contacts", confidence=0.8),
                source="apple_contacts",
                observed_at=NOW,
            )
        ]
    )

    # Three DISTINCT calendar observations with "Marcus Chen" (replay contract: identical
    # re-assertions are cache hits and would not re-count the name)
    for i in range(3):
        [cid] = engine.assert_identities(
            [
                IdentitySignal(
                    identifiers=[make_identifier(IdentifierType.email, "mchen-cal@example.com")],
                    co_occurrence_context=f"apple calendar identity event {i}",
                    display_name=IdentityName(
                        value="Marcus Chen",
                        source="apple_calendar",
                        confidence=0.8,
                    ),
                    source="apple_calendar",
                    observed_at=NOW,
                )
            ]
        )

    person = engine.get_person(cid)
    assert person is not None
    assert person.preferred_name == "Marcus"
    variants = {row["variant"] for row in engine.get_name_variants(str(cid.value))}
    assert "Marcus Chen" in variants
