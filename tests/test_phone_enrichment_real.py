"""Real-API tests for the paid phone-enrichment providers (opt-in).

Per the SDK-wrapper testing rule, every external-API wrapper needs a real call
exercised behind its credential gate — not just a mocked path. These run only
when the relevant vault key is configured (paid telephony APIs cost money), and
skip otherwise. They assert the call path behind the gate returns a well-shaped
EnrichmentResult or None without raising.
"""

from datetime import UTC, datetime

import pytest

from universal_contacts.providers.phone_enrichment import (
    CallerNameProvider,
    ReversePhoneLookupProvider,
    SerpEnrichmentProvider,
    TwilioLookupProvider,
)
from universal_contacts.schemas.enrichment import EnrichmentResult
from universal_contacts.schemas.secrets import default_secret_store

NOW = datetime(2026, 6, 14, tzinfo=UTC)
# A well-known US toll-free business line (USPS) — safe to look up.
BUSINESS_NUMBER = "+18002758777"


def _store_has(*keys: str) -> bool:
    store = default_secret_store()
    try:
        return all(store.get(k) for k in keys)
    except Exception:  # noqa: E002 — vault locked/unreachable → treat as no creds
        return False


def _assert_shape(result: EnrichmentResult | None) -> None:
    if result is None:
        return
    assert isinstance(result, EnrichmentResult)
    assert result.normalized_number
    assert 0.0 <= result.confidence <= 1.0


@pytest.mark.real
def test_caller_name_real() -> None:
    if not (_store_has("TELNYX_API_KEY") or _store_has("TWILIO_ACCOUNT_SID", "TWILIO_AUTH_TOKEN")):
        pytest.skip("no CNAM credential in vault")
    provider = CallerNameProvider(default_secret_store())
    _assert_shape(provider.enrich(BUSINESS_NUMBER, [], NOW))


@pytest.mark.real
def test_reverse_lookup_real() -> None:
    if not (
        _store_has("WHITEPAGES_API_KEY")
        or _store_has("NEXTCALLER_API_KEY", "NEXTCALLER_API_SECRET")
    ):
        pytest.skip("no reverse-lookup credential in vault")
    provider = ReversePhoneLookupProvider(default_secret_store())
    _assert_shape(provider.enrich(BUSINESS_NUMBER, [], NOW))


@pytest.mark.real
def test_serp_real() -> None:
    if not _store_has("SERPAPI_API_KEY"):
        pytest.skip("no SERPAPI_API_KEY in vault")
    provider = SerpEnrichmentProvider(default_secret_store())
    _assert_shape(provider.enrich(BUSINESS_NUMBER, [], NOW))


@pytest.mark.real
def test_twilio_lookup_real() -> None:
    if not _store_has("TWILIO_ACCOUNT_SID", "TWILIO_AUTH_TOKEN"):
        pytest.skip("no Twilio credentials in vault")
    provider = TwilioLookupProvider(default_secret_store())
    _assert_shape(provider.enrich(BUSINESS_NUMBER, [], NOW))
