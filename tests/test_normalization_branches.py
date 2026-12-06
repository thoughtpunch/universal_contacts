"""Branch coverage for the deterministic normalizers, classifier and name-only scorer."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from universal_contacts.classification import classify_entity_kind
from universal_contacts.name_normalization import normalize_name_for_scoring
from universal_contacts.normalization import normalize, normalize_email
from universal_contacts.schemas.identity import EntityKind, IdentifierType, RawIdentifier
from universal_contacts.scoring import score_name_only_merge

NOW = datetime(2026, 1, 1, tzinfo=UTC)

pytestmark = pytest.mark.unit


def _ident(itype: IdentifierType, value: str) -> RawIdentifier:
    return RawIdentifier(identifier_type=itype, value=value, source="test", observed_at=NOW)


# ── normalization ─────────────────────────────────────────────────────────────


def test_normalize_email_without_at_is_lowercased_only() -> None:
    assert normalize_email("  Not-An-Email ") == "not-an-email"


def test_linkedin_url_drops_query_fragment_and_trailing_slash() -> None:
    value = " HTTPS://www.LinkedIn.com/in/Quill-Orvane/?trk=abc#top "
    assert (
        normalize(_ident(IdentifierType.linkedin_url, value))
        == "https://www.linkedin.com/in/quill-orvane"
    )


def test_facebook_profile_id_is_preserved() -> None:
    value = "https://facebook.com/profile.php?ref=x&id=12345#frag"
    assert (
        normalize(_ident(IdentifierType.facebook_url, value))
        == "https://www.facebook.com/profile.php?id=12345"
    )


def test_facebook_profile_without_numeric_id_falls_back_to_vanity_rule() -> None:
    value = "https://facebook.com/profile.php?id=abc"
    assert (
        normalize(_ident(IdentifierType.facebook_url, value)) == "https://facebook.com/profile.php"
    )


def test_facebook_vanity_url_strips_query() -> None:
    value = "https://www.Facebook.com/Quill.Orvane/?ref=bookmarks"
    assert (
        normalize(_ident(IdentifierType.facebook_url, value))
        == "https://www.facebook.com/quill.orvane"
    )


@pytest.mark.parametrize(
    "itype", [IdentifierType.org, IdentifierType.job_title, IdentifierType.department]
)
def test_unlisted_types_use_strip_lower_fallback(itype: IdentifierType) -> None:
    assert normalize(_ident(itype, "  Orvane Labs ")) == "orvane labs"


# ── name normalization ────────────────────────────────────────────────────────


def test_name_that_transliterates_to_nothing_is_empty() -> None:
    assert normalize_name_for_scoring("\U0001f642") == ""


def test_title_only_name_falls_back_to_decoded_string() -> None:
    assert normalize_name_for_scoring("Dr.") == "Dr."


# ── classification ────────────────────────────────────────────────────────────


def test_calendar_only_service_mailbox_is_a_service() -> None:
    kind = classify_entity_kind(
        "Quill Orvane", [_ident(IdentifierType.calendar_email, "noreply@calendar.example")]
    )
    assert kind is EntityKind.service


def test_calendar_only_personal_mailbox_stays_person() -> None:
    kind = classify_entity_kind(
        "Quill Orvane", [_ident(IdentifierType.calendar_email, "quill@calendar.example")]
    )
    assert kind is EntityKind.person


# ── scoring ───────────────────────────────────────────────────────────────────


def test_name_only_score_for_unparseable_name_is_zero() -> None:
    score, breakdown = score_name_only_merge("\U0001f642", "Quill Orvane")
    assert score == 0.0
    assert breakdown["rarity_weight"] == 0.0
    assert breakdown["expected_count"] == 0.0


def test_name_only_score_single_token_name_uses_first_name_rarity() -> None:
    score, breakdown = score_name_only_merge("Quillon", "Quillon")
    assert breakdown["name_similarity"] == pytest.approx(1.0)
    assert breakdown["rarity_weight"] > 0.0
    assert score == pytest.approx(breakdown["final_score"])
