"""Unit tests for identifier normalization."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from universal_contacts.normalization import normalize, normalize_email
from universal_contacts.schemas.identity import IdentifierType, RawIdentifier

NOW = datetime(2024, 1, 15, tzinfo=UTC)


def ident(itype: IdentifierType, value: str) -> RawIdentifier:
    return RawIdentifier(identifier_type=itype, value=value, source="test", observed_at=NOW)


@pytest.mark.unit
def test_email_normalization() -> None:
    assert normalize(ident(IdentifierType.email, "  Alice@Example.COM  ")) == "alice@example.com"


@pytest.mark.unit
def test_zoom_email_normalization() -> None:
    assert normalize(ident(IdentifierType.zoom_email, " Bob@ZOOM.US ")) == "bob@zoom.us"


@pytest.mark.unit
def test_slack_email_normalization() -> None:
    assert normalize(ident(IdentifierType.slack_email, "Alice@Slack.COM")) == "alice@slack.com"


@pytest.mark.unit
def test_calendar_email_normalization() -> None:
    assert normalize(ident(IdentifierType.calendar_email, " TEST@ICLOUD.COM ")) == "test@icloud.com"


@pytest.mark.unit
def test_phone_e164_normalization() -> None:
    assert normalize(ident(IdentifierType.phone_e164, "+14155550100")) == "+14155550100"


@pytest.mark.unit
def test_phone_e164_rejects_formatted_value() -> None:
    with pytest.raises(ValidationError, match="phone_e164 identifiers must be normalized"):
        ident(IdentifierType.phone_e164, "+1 (555) 010-0100")


@pytest.mark.unit
def test_phone_e164_rejects_missing_country_prefix() -> None:
    with pytest.raises(ValidationError, match="phone_e164 identifiers must be normalized"):
        ident(IdentifierType.phone_e164, "5550100100")


@pytest.mark.unit
def test_phone_e164_normalized_us_number_stays_stable() -> None:
    e164 = normalize(ident(IdentifierType.phone_e164, "+18455550142"))
    assert e164 == "+18455550142"


@pytest.mark.unit
def test_phone_e164_rejects_11digit_no_plus() -> None:
    with pytest.raises(ValidationError, match="phone_e164 identifiers must be normalized"):
        ident(IdentifierType.phone_e164, "18455550142")


@pytest.mark.unit
def test_slack_uid_strip_only() -> None:
    # slack_uid: strip whitespace only, preserve case
    assert normalize(ident(IdentifierType.slack_uid, "  U12345ABC  ")) == "U12345ABC"


@pytest.mark.unit
def test_apple_contact_id_strip_only() -> None:
    assert normalize(ident(IdentifierType.apple_contact_id, "  ABC-123-DEF  ")) == "ABC-123-DEF"


@pytest.mark.unit
def test_github_handle_lowercase() -> None:
    assert normalize(ident(IdentifierType.github_handle, "  DanBear  ")) == "danbear"


@pytest.mark.unit
def test_imessage_id_lowercase() -> None:
    result = normalize(ident(IdentifierType.imessage_id, "  Alice@Example.com  "))
    assert result == "alice@example.com"


@pytest.mark.unit
def test_whatsapp_phone_lowercase() -> None:
    assert normalize(ident(IdentifierType.whatsapp_phone, "  +14155550100  ")) == "+14155550100"


@pytest.mark.unit
def test_whatsapp_jid_strip_lower() -> None:
    assert normalize(ident(IdentifierType.whatsapp_jid, "998877665544@lid")) == "998877665544@lid"


@pytest.mark.unit
def test_normalization_idempotent_email() -> None:
    first = normalize(ident(IdentifierType.email, "  Alice@Example.COM  "))
    second = normalize(ident(IdentifierType.email, first))
    assert first == second


@pytest.mark.unit
def test_normalization_idempotent_phone() -> None:
    first = normalize(ident(IdentifierType.phone_e164, "+14155550100"))
    second = normalize(ident(IdentifierType.phone_e164, first))
    assert first == second


@pytest.mark.unit
def test_normalization_idempotent_slack_uid() -> None:
    first = normalize(ident(IdentifierType.slack_uid, "  U12345  "))
    second = normalize(ident(IdentifierType.slack_uid, first))
    assert first == second


# ---------------------------------------------------------------------------
# normalize_email — Gmail dot/plus normalization
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_gmail_dots_stripped() -> None:
    assert normalize_email("gabe.rivera@gmail.com") == "gaberivera@gmail.com"


@pytest.mark.unit
def test_gmail_plus_tag_stripped() -> None:
    assert normalize_email("gaberivera+newsletters@gmail.com") == "gaberivera@gmail.com"


@pytest.mark.unit
def test_gmail_dots_and_plus_combined() -> None:
    assert normalize_email("gabe.rivera+tag@gmail.com") == "gaberivera@gmail.com"


@pytest.mark.unit
def test_googlemail_normalized_to_gmail() -> None:
    assert normalize_email("alice@googlemail.com") == "alice@gmail.com"


@pytest.mark.unit
def test_gmail_uppercase_normalized() -> None:
    assert normalize_email("Gabe.Rivera+Tag@Gmail.COM") == "gaberivera@gmail.com"


@pytest.mark.unit
def test_non_gmail_dots_preserved() -> None:
    assert normalize_email("Gabe.Rivera@icloud.com") == "gabe.rivera@icloud.com"


@pytest.mark.unit
def test_non_gmail_plus_preserved() -> None:
    assert normalize_email("alice+tag@company.com") == "alice+tag@company.com"


@pytest.mark.unit
def test_normalize_email_determinism() -> None:
    norm = normalize_email("Gabe.Rivera+tag@Gmail.COM")
    assert norm == normalize_email("Gabe.Rivera+tag@Gmail.COM")


@pytest.mark.unit
def test_normalize_email_idempotent() -> None:
    first = normalize_email("gabe.rivera+tag@gmail.com")
    second = normalize_email(first)
    assert first == second


# normalize() routes email type through normalize_email


@pytest.mark.unit
def test_normalize_email_type_uses_gmail_rules() -> None:
    dotted = ident(IdentifierType.email, "gabe.rivera@gmail.com")
    plain = ident(IdentifierType.email, "gaberivera@gmail.com")
    assert normalize(dotted) == normalize(plain)
