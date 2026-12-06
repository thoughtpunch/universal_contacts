from __future__ import annotations

import pytest

from universal_contacts.name_extraction import (
    NameCandidate,
    NameExtractionInput,
    NameExtractor,
)
from universal_contacts.schemas.identity import IdentityName, IdentityNameKind

pytestmark = pytest.mark.unit


def test_spanish_self_intro_produces_candidate_with_span_and_language() -> None:
    result = NameExtractor().extract(
        NameExtractionInput(
            text="Hola, soy Miguel del equipo",
            from_owner=False,
            hard_keys=("+15550101234",),
            key_type="phone_e164",
            channel="chat",
        )
    )

    assert result.non_person is False
    [candidate] = result.candidates
    assert candidate.name.value == "Miguel"
    assert candidate.name.kind == IdentityNameKind.candidate
    assert candidate.name.source == "inferred-from-greeting"
    assert candidate.evidence_span == "soy Miguel"
    assert candidate.detected_language == "es"


def test_owner_vocative_produces_candidate() -> None:
    result = NameExtractor().extract(
        NameExtractionInput(
            text="Hi Sam, can you send the deck?",
            from_owner=True,
            hard_keys=("+15550101235",),
            key_type="phone_e164",
            channel="chat",
        )
    )

    [candidate] = result.candidates
    assert candidate.name.value == "Sam"
    assert candidate.evidence_span == "Hi Sam"
    assert candidate.detected_language == "en"


def test_email_local_part_label_parity() -> None:
    result = NameExtractor().extract(
        NameExtractionInput(
            hard_keys=("alex.river@example.com",),
            key_type="email",
            channel="mail",
        )
    )

    [candidate] = result.candidates
    assert candidate.name.value == "Alex River"
    assert candidate.name.source == "email_local_part"
    assert candidate.evidence_span == "alex.river@example.com"


def test_llm_metadata_source_returns_candidate_without_direct_model_call() -> None:
    result = NameExtractor().extract(
        NameExtractionInput(
            text="sender label available",
            hard_keys=("+15550101240",),
            channel="day_pass",
            metadata={
                "llm_name_candidate": "Casey",
                "llm_name_confidence": 0.35,
                "llm_name_evidence": "sender label Casey",
            },
        )
    )

    [candidate] = result.candidates
    assert candidate.name.value == "Casey"
    assert candidate.name.source == "llm-name-inference"
    assert candidate.name.kind == IdentityNameKind.candidate
    assert candidate.name.confidence == pytest.approx(0.35)
    assert candidate.evidence_span == "sender label Casey"


def test_role_email_is_non_person_and_not_named() -> None:
    result = NameExtractor().extract(
        NameExtractionInput(
            hard_keys=("noreply@example.com",),
            key_type="email",
            channel="mail",
        )
    )

    assert result.non_person is True
    assert result.non_person_reason == "role_email"
    assert result.candidates == ()


def test_known_name_is_not_clobbered() -> None:
    result = NameExtractor().extract(
        NameExtractionInput(
            text="this is Sam",
            hard_keys=("+15550101236",),
            key_type="phone_e164",
            known_name="Samuel Example",
        )
    )

    assert result == result.__class__()


def test_registry_source_plugs_in_without_callsite_changes() -> None:
    class StaticSource:
        source_name = "static"

        def extract(self, grain: NameExtractionInput) -> tuple[NameCandidate, ...]:
            return (
                NameCandidate(
                    name=IdentityName(
                        value="Casey",
                        source=self.source_name,
                        confidence=0.9,
                        kind=IdentityNameKind.candidate,
                    ),
                    evidence_span=grain.text,
                    detected_language="en",
                ),
            )

    result = NameExtractor(sources=(StaticSource(),)).extract(
        NameExtractionInput(text="ignored", hard_keys=("+15550101237",))
    )

    [candidate] = result.candidates
    assert candidate.name.value == "Casey"
    assert candidate.name.source == "static"
