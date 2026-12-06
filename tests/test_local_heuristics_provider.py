"""Fixture tests for LocalHeuristicsProvider (free, offline enrichment tier)."""

import json
from datetime import UTC, datetime

import phonenumbers
import pytest

from universal_contacts.providers.phone_enrichment import local_heuristics
from universal_contacts.providers.phone_enrichment.local_heuristics import LocalHeuristicsProvider
from universal_contacts.schemas.enrichment import PhoneEntityType

NOW = datetime(2026, 6, 14, tzinfo=UTC)
PROVIDER = LocalHeuristicsProvider()


@pytest.mark.fixture
def test_geolocation_populated_for_any_parseable_number() -> None:
    result = PROVIDER.enrich("+13065550142", [], NOW)
    assert result is not None
    assert result.geo_country == "CA"
    assert result.geo_region is not None and "Saskatchewan" in result.geo_region
    assert result.line_type == "mobile"
    assert result.confidence >= 0.30
    assert result.display_name is None
    assert result.timezones  # non-empty
    assert result.providers_used == ["LocalHeuristicsProvider"]


@pytest.mark.fixture
def test_unparseable_returns_none() -> None:
    assert PROVIDER.enrich("not-a-number", [], NOW) is None


@pytest.mark.fixture
def test_pushname_becomes_provisional_display_name() -> None:
    ctx = [json.dumps({"__whatsapp_pushname__": "~Nova Skylark"})]
    result = PROVIDER.enrich("+13065550142", ctx, NOW)
    assert result is not None
    assert result.display_name == "Nova Skylark"
    assert result.provisional is True
    assert result.name_source == "whatsapp_pushname"
    assert result.confidence == pytest.approx(0.40)


@pytest.mark.fixture
def test_toll_free_categorized_as_business() -> None:
    result = PROVIDER.enrich("+18005551212", [], NOW)
    assert result is not None
    assert result.entity_type is PhoneEntityType.business
    assert result.category == "service"
    assert result.confidence >= 0.50


@pytest.mark.fixture
def test_premium_rate_categorized_as_business() -> None:
    result = PROVIDER.enrich("+19008334444", [], NOW)
    assert result is not None
    assert result.entity_type is PhoneEntityType.business


@pytest.mark.fixture
def test_signature_extracted_from_message_window() -> None:
    ctx = ["Hi there", "Thanks, – Dr. Smith Orthodontics"]  # noqa: RUF001 — en-dash signature
    result = PROVIDER.enrich("+13065550142", ctx, NOW)
    assert result is not None
    assert result.display_name == "Dr. Smith Orthodontics"
    assert result.name_source == "message_signature"
    assert result.provisional is True
    assert any("signature" in e for e in result.evidence)


@pytest.mark.fixture
def test_whatsapp_business_full_high_confidence() -> None:
    ctx = [
        json.dumps(
            {
                "__whatsapp_business__": True,
                "name": "Sunrise Dental",
                "category": "Healthcare",
                "website": "sunrisedental.cr",
            }
        )
    ]
    result = PROVIDER.enrich("+50688887777", ctx, NOW)
    assert result is not None
    assert result.display_name == "Sunrise Dental"
    assert result.category == "healthcare"
    assert result.confidence >= 0.80
    assert result.provisional is False
    assert result.name_source == "whatsapp_business"


@pytest.mark.fixture
def test_whatsapp_business_name_only_medium_confidence() -> None:
    ctx = [json.dumps({"__whatsapp_business__": True, "name": "Electricista Mateo"})]
    result = PROVIDER.enrich("+50688887777", ctx, NOW)
    assert result is not None
    assert result.display_name == "Electricista Mateo"
    assert 0.55 <= result.confidence <= 0.70


@pytest.mark.fixture
def test_voip_flagged_suspicious(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        local_heuristics.phonenumbers,
        "number_type",
        lambda _num: phonenumbers.PhoneNumberType.VOIP,
    )
    result = PROVIDER.enrich("+13065550142", [], NOW)
    assert result is not None
    assert result.category == "suspicious"
    assert any("VoIP" in e for e in result.evidence)


@pytest.mark.fixture
def test_no_name_signals_still_returns_geolocation() -> None:
    # Per requirement 7, a parseable number always yields geolocation (not None).
    ctx = ["Hi", "OK", "See you"]
    result = PROVIDER.enrich("+13065550142", ctx, NOW)
    assert result is not None
    assert result.display_name is None
    assert result.geo_country == "CA"
    assert result.confidence >= 0.30


@pytest.mark.fixture
def test_pipe_signature_extracted() -> None:
    ctx = ["Jane Doe | VP Sales | Acme Corp"]
    result = PROVIDER.enrich("+13065550142", ctx, NOW)
    assert result is not None
    assert result.display_name == "Jane Doe"
