"""Branch-level behaviour of the name extraction organ (synthetic grains only)."""

from __future__ import annotations

from collections.abc import Iterable

import pytest

from universal_contacts.name_extraction import (
    DeterministicCueSource,
    EmailLocalPartSource,
    LLMInferenceMetadataSource,
    NameCandidate,
    NameExtractionInput,
    NameExtractor,
)
from universal_contacts.schemas.identity import IdentityName, IdentityNameKind

pytestmark = pytest.mark.unit


def _values(candidates: Iterable[NameCandidate]) -> list[str]:
    return [c.name.value for c in candidates]


# ── DeterministicCueSource ────────────────────────────────────────────────────


def test_cue_source_skips_known_name_and_blank_text() -> None:
    src = DeterministicCueSource()
    assert tuple(src.extract(NameExtractionInput(text="I'm Zorvath", known_name="Z"))) == ()
    assert tuple(src.extract(NameExtractionInput(text="   "))) == ()


def test_cue_source_no_match_returns_empty() -> None:
    src = DeterministicCueSource()
    assert tuple(src.extract(NameExtractionInput(text="see you at noon"))) == ()


@pytest.mark.parametrize(
    "text",
    [
        "I'm Mary-Quillon",  # hyphen is not alphabetic → rejected
        "I'm A'",  # trailing apostrophe stripped leaves one letter → too short
        "I'm team",  # stopword
    ],
)
def test_cue_source_rejects_unusable_first_names(text: str) -> None:
    assert tuple(DeterministicCueSource().extract(NameExtractionInput(text=text))) == ()


def test_cue_source_falls_through_to_signoff_after_rejected_intro() -> None:
    # The self-intro cue matches a stopword; the sign-off cue then yields the real name.
    grain = NameExtractionInput(text="this is everyone\nCheers, Quillon")
    (candidate,) = tuple(DeterministicCueSource().extract(grain))
    assert candidate.name.value == "Quillon"
    assert candidate.detected_language == "en"


def test_cue_source_spanish_signoff() -> None:
    (candidate,) = tuple(
        DeterministicCueSource().extract(NameExtractionInput(text="nos vemos\nsaludos, Ximeno"))
    )
    assert candidate.name.value == "Ximeno"
    assert candidate.detected_language == "es"


# ── EmailLocalPartSource ──────────────────────────────────────────────────────


def test_email_source_respects_opt_out_and_known_name() -> None:
    src = EmailLocalPartSource()
    keys = ("zorvath.quill@example.com",)
    opted_out = NameExtractionInput(hard_keys=keys, metadata={"allow_email_local_part": False})
    assert tuple(src.extract(opted_out)) == ()
    assert tuple(src.extract(NameExtractionInput(hard_keys=keys, known_name="Z Q"))) == ()


def test_email_source_skips_unusable_keys_then_uses_first_good_one() -> None:
    grain = NameExtractionInput(
        hard_keys=(
            "+15555550123",  # not an email
            "info@example.com",  # role address
            "a.b.c.d@example.com",  # too many tokens
            "...@example.com",  # no tokens
            "zorvath.team@example.com",  # stopword token
            "zz9@example.com",  # non-alpha token
            "xq@example.com",  # label too short for clean_display_name
            "quill.orvane@example.com",
        )
    )
    (candidate,) = tuple(EmailLocalPartSource().extract(grain))
    assert candidate.name.value == "Quill Orvane"
    assert candidate.evidence_span == "quill.orvane@example.com"


def test_email_source_without_usable_keys_returns_empty() -> None:
    grain = NameExtractionInput(hard_keys=("info@example.com", "x@example.com"))
    assert tuple(EmailLocalPartSource().extract(grain)) == ()


def test_email_source_rejects_role_token_inside_local_part() -> None:
    grain = NameExtractionInput(hard_keys=("zorvath.info@example.com",))
    assert tuple(EmailLocalPartSource().extract(grain)) == ()


# ── LLMInferenceMetadataSource ────────────────────────────────────────────────


def test_llm_source_requires_string_candidate_and_no_known_name() -> None:
    src = LLMInferenceMetadataSource()
    assert tuple(src.extract(NameExtractionInput(known_name="Q"))) == ()
    assert tuple(src.extract(NameExtractionInput(metadata={"llm_name_candidate": 7}))) == ()


@pytest.mark.parametrize(
    "raw",
    [
        "",  # clean_display_name rejects
        "Quill Orvane Ximeno Zed",  # more than three tokens
        "Hola Team",  # stopword token
        "123 456",  # no alphabetic token
    ],
)
def test_llm_source_rejects_unusable_candidates(raw: str) -> None:
    grain = NameExtractionInput(metadata={"llm_name_candidate": raw})
    assert tuple(LLMInferenceMetadataSource().extract(grain)) == ()


def test_llm_source_defaults_and_clamps_confidence() -> None:
    src = LLMInferenceMetadataSource()
    (default,) = tuple(
        src.extract(
            NameExtractionInput(
                metadata={
                    "llm_name_candidate": "Quill Orvane",
                    "llm_name_confidence": "high",  # not numeric → default 0.4
                    "llm_name_evidence": "   ",  # blank → raw candidate is the span
                    "llm_detected_language": "  ",  # blank → None
                }
            )
        )
    )
    assert default.name.confidence == pytest.approx(0.4)
    assert default.evidence_span == "Quill Orvane"
    assert default.detected_language is None

    (clamped,) = tuple(
        src.extract(
            NameExtractionInput(
                metadata={"llm_name_candidate": "Quill Orvane", "llm_name_confidence": 5}
            )
        )
    )
    assert clamped.name.confidence == pytest.approx(0.75)


# ── NameExtractor ─────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("grain", "reason"),
    [
        (NameExtractionInput(key_type=" Service_Shortcode "), "service_shortcode"),
        (NameExtractionInput(hard_keys=("", "120363000000000000@g.us")), "container_jid"),
        (NameExtractionInput(hard_keys=("24273",)), "service_shortcode"),
        (NameExtractionInput(hard_keys=("noreply@example.com",)), "role_email"),
    ],
)
def test_extractor_flags_non_person_grains(grain: NameExtractionInput, reason: str) -> None:
    result = NameExtractor().extract(grain)
    assert result.non_person is True
    assert result.non_person_reason == reason
    assert result.candidates == ()


def test_extractor_known_name_yields_nothing() -> None:
    result = NameExtractor().extract(
        NameExtractionInput(hard_keys=("quill.orvane@example.com",), known_name="Quill")
    )
    assert result.non_person is False
    assert result.candidates == ()


def test_extractor_dedupes_same_value_and_source_and_exposes_llm() -> None:
    class _Dup:
        source_name = "dup"

        def extract(self, grain: NameExtractionInput) -> Iterable[NameCandidate]:
            name = IdentityName(
                value="Quill", source="dup", confidence=0.3, kind=IdentityNameKind.candidate
            )
            return (NameCandidate(name=name), NameCandidate(name=name))

    sentinel = object()
    extractor = NameExtractor(sources=[_Dup()], llm=sentinel)
    assert extractor.llm is sentinel
    result = extractor.extract(NameExtractionInput(hard_keys=("+15555550123",)))
    assert _values(result.candidates) == ["Quill"]
