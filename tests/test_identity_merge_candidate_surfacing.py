"""Deterministic merge-candidate surfacing for identity fragmentation."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from universal_contacts.engine import PeopleEngine
from universal_contacts.schemas.evidence import IdentitySignal
from universal_contacts.schemas.identity import IdentifierType, IdentityName, RawIdentifier
from universal_contacts.testing.factories import make_identifier as _make_identifier
from universal_contacts.testing.factories import make_identity_signal as _make_identity_signal

NOW = datetime(2026, 6, 29, 12, 0, 0, tzinfo=UTC)


def _engine() -> PeopleEngine:
    engine = PeopleEngine(db_path=":memory:", now=NOW)
    engine.initialize()
    return engine


def _identifier(
    identifier_type: IdentifierType,
    value: str,
    *,
    source: str,
) -> RawIdentifier:
    return _make_identifier(
        value,
        identifier_type=identifier_type,
        source=source,
        observed_at=NOW,
    )


def _email_signal(name: str, email: str, *, source: str) -> IdentitySignal:
    return _make_identity_signal(
        [_identifier(IdentifierType.email, email, source=source)],
        display_name=IdentityName(value=name, source=source, confidence=0.95),
        source=source,
        co_occurrence_context="provider identity assertion",
        observed_at=NOW,
    )


@pytest.mark.unit
def test_rare_same_name_different_emails_surfaces_candidate_without_auto_merge() -> None:
    engine = _engine()

    ids = engine.assert_identities(
        [
            _email_signal("Corwin Aldermere", "alice@example.com", source="apple_contacts"),
            _email_signal("Corwin Aldermere", "bob@example.org", source="gmail"),
        ]
    )

    assert ids[0] != ids[1]
    assert engine.health()["person_count"] == 2
    candidates = engine.get_pending_candidates()
    assert len(candidates) == 1
    assert {candidates[0]["a_canonical_id"], candidates[0]["b_canonical_id"]} == {
        str(ids[0].value),
        str(ids[1].value),
    }
    reasons = candidates[0]["reasons"]
    assert reasons["source"] == "probabilistic_match"
    assert reasons["match_type"] == "exact_full_name"
    assert reasons["no_shared_identifier"] is True
    assert reasons["normalized_name"] == "corwin aldermere"


@pytest.mark.unit
def test_common_same_name_different_emails_surfaces_a_low_ranked_candidate() -> None:
    """Contract change (owner decision): every exact full-name pair reaches review. A very
    common name is no longer dropped; it is queued with a posterior far below the threshold,
    so it lists after every rarer name."""
    engine = _engine()

    ids = engine.assert_identities(
        [
            _email_signal("John Smith", "alice@example.com", source="apple_contacts"),
            _email_signal("John Smith", "bob@example.org", source="gmail"),
        ]
    )

    assert ids[0] != ids[1]
    assert engine.health()["person_count"] == 2
    [candidate] = engine.get_pending_candidates()
    assert candidate["score"] < 0.20
    assert candidate["reasons"]["match_type"] == "exact_full_name"


@pytest.mark.unit
def test_deterministic_candidate_generation_is_idempotent_and_veto_aware() -> None:
    engine = _engine()
    engine.assert_identities(
        [
            _email_signal("Corwin Aldermere", "alice@example.com", source="apple_contacts"),
            _email_signal("Corwin Aldermere", "bob@example.org", source="gmail"),
        ]
    )

    candidates = engine.get_pending_candidates()
    assert len(candidates) == 1

    first_summary = engine.generate_merge_candidates()
    second_summary = engine.generate_merge_candidates()

    assert first_summary["inserted"] == 0
    assert second_summary["inserted"] == 0
    assert len(engine.get_pending_candidates()) == 1

    engine.reject_merge(candidates[0]["id"])
    after_veto = engine.generate_merge_candidates()

    assert after_veto["skipped_vetoed"] >= 1
    assert engine.get_pending_candidates() == []
