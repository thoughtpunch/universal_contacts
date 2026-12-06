"""Tests for the paid phone-enrichment providers.

Per the SDK-wrapper testing rule, each provider has: (1) a test that mocks the
HTTP boundary and asserts the correct endpoint/number is called and the response
is classified correctly (not just the guard path); (2) a guard test that a
missing vault key returns None with no network call. Real-API tests are marked
``@pytest.mark.real`` and skipped without credentials (paid telephony APIs).

The HTTP boundary is now ``PhoneEnrichmentHTTPClient`` (a ``RetryingHTTPClient``
subclass). Tests monkeypatch its ``get_json`` method so the request shape is
asserted while retry/timeout/backoff come from the shared client (RZI-014).
"""

from datetime import UTC, datetime

import httpx
import pytest

from universal_contacts.providers.phone_enrichment import truecaller
from universal_contacts.providers.phone_enrichment._http import PhoneEnrichmentHTTPClient
from universal_contacts.providers.phone_enrichment.caller_name import CallerNameProvider
from universal_contacts.providers.phone_enrichment.reverse_lookup import ReversePhoneLookupProvider
from universal_contacts.providers.phone_enrichment.serp import SerpEnrichmentProvider
from universal_contacts.providers.phone_enrichment.truecaller import TruecallerProvider
from universal_contacts.providers.phone_enrichment.twilio_lookup import TwilioLookupProvider
from universal_contacts.schemas.enrichment import PhoneEntityType
from universal_contacts.schemas.http import RetryingHTTPClient

NOW = datetime(2026, 6, 14, tzinfo=UTC)
US_NUM = "+15555550100"


class FakeSecretStore:
    """In-memory SecretStore for tests (no keyring, no env)."""

    def __init__(self, **secrets: str) -> None:
        self._secrets = secrets

    def get(self, key: str) -> str | None:
        return self._secrets.get(key)

    def set(self, key: str, value: str) -> None:
        self._secrets[key] = value

    def delete(self, key: str) -> None:
        self._secrets.pop(key, None)


def _patch_get_json(monkeypatch: pytest.MonkeyPatch, fake) -> None:  # type: ignore[no-untyped-def]
    """Patch the shared client's get_json (bound: fake(self, url, **kwargs))."""
    monkeypatch.setattr(PhoneEnrichmentHTTPClient, "get_json", fake)


# ── The shared client really is a RetryingHTTPClient subclass (RZI-014 guard) ─────


@pytest.mark.unit
def test_phone_enrichment_client_subclasses_retrying_http_client() -> None:
    assert issubclass(PhoneEnrichmentHTTPClient, RetryingHTTPClient)
    client = PhoneEnrichmentHTTPClient()
    assert isinstance(client, RetryingHTTPClient)
    # retry/timeout come from the base class config, not a hand-built httpx.Client
    assert client._max_retries == 3
    assert client._timeout == 10


# ── CallerNameProvider (CNAM) ───────────────────────────────────────────────


@pytest.mark.unit
def test_cnam_business_name(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: dict[str, object] = {}

    def fake_get(self: object, url: str, **kwargs: object) -> dict[str, object]:
        calls["url"] = url
        calls["headers"] = kwargs.get("headers")
        return {"data": {"caller_name": {"caller_name": "SMITHS DENTAL OFFICE"}}}

    _patch_get_json(monkeypatch, fake_get)
    provider = CallerNameProvider(FakeSecretStore(TELNYX_API_KEY="tk"))
    result = provider.enrich(US_NUM, [], NOW)
    assert result is not None
    assert result.display_name == "Smiths Dental Office"  # title-cased
    assert result.entity_type is PhoneEntityType.business
    assert result.confidence == pytest.approx(0.80)
    assert result.name_source == "cnam"
    # correct endpoint hit with the number and bearer auth
    assert US_NUM in str(calls["url"])
    assert "Bearer tk" in dict(calls["headers"]).get("Authorization")  # type: ignore[arg-type]


@pytest.mark.unit
def test_cnam_personal_name(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_get_json(
        monkeypatch,
        lambda self, url, **kw: {"data": {"caller_name": {"caller_name": "JOHN SMITH"}}},
    )
    provider = CallerNameProvider(FakeSecretStore(TELNYX_API_KEY="tk"))
    result = provider.enrich(US_NUM, [], NOW)
    assert result is not None
    assert result.entity_type is PhoneEntityType.person
    assert result.confidence == pytest.approx(0.72)


@pytest.mark.unit
def test_cnam_placeholder_returns_none(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_get_json(
        monkeypatch,
        lambda self, url, **kw: {"data": {"caller_name": {"caller_name": "WIRELESS CALLER"}}},
    )
    provider = CallerNameProvider(FakeSecretStore(TELNYX_API_KEY="tk"))
    assert provider.enrich(US_NUM, [], NOW) is None


@pytest.mark.unit
def test_cnam_twilio_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, object] = {}

    def fake_get(self: object, url: str, **kwargs: object) -> dict[str, object]:
        captured["auth"] = kwargs.get("auth")
        return {"caller_name": {"caller_name": "Acme LLC"}}

    _patch_get_json(monkeypatch, fake_get)
    provider = CallerNameProvider(
        FakeSecretStore(TWILIO_ACCOUNT_SID="sid", TWILIO_AUTH_TOKEN="tok")
    )
    result = provider.enrich(US_NUM, [], NOW)
    assert result is not None
    assert result.display_name == "Acme LLC"
    assert captured["auth"] == ("sid", "tok")


@pytest.mark.unit
def test_cnam_no_credentials_no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(self: object, *a: object, **k: object) -> dict[str, object]:
        raise AssertionError("network must not be called without a credential")

    _patch_get_json(monkeypatch, boom)
    provider = CallerNameProvider(FakeSecretStore())
    assert provider.enrich(US_NUM, [], NOW) is None


@pytest.mark.unit
def test_cnam_http_error_returns_none(monkeypatch: pytest.MonkeyPatch) -> None:
    """A non-2xx (raised as HTTPStatusError by get_json) maps to 'no record' → None."""

    def raising(self: object, url: str, **kw: object) -> dict[str, object]:
        request = httpx.Request("GET", url)
        response = httpx.Response(404, request=request)
        raise httpx.HTTPStatusError("not found", request=request, response=response)

    _patch_get_json(monkeypatch, raising)
    provider = CallerNameProvider(FakeSecretStore(TELNYX_API_KEY="tk"))
    assert provider.enrich(US_NUM, [], NOW) is None


# ── ReversePhoneLookupProvider ──────────────────────────────────────────────


@pytest.mark.unit
def test_reverse_lookup_us_person(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_get_json(
        monkeypatch,
        lambda self, url, **kw: {
            "belongs_to": [{"name": "Jane Doe"}],
            "line_type": "mobile",
            "carrier": "T-Mobile",
            "associated_locations": [{"address": {}}],
        },
    )
    provider = ReversePhoneLookupProvider(FakeSecretStore(WHITEPAGES_API_KEY="wk"))
    result = provider.enrich("+12125550123", [], NOW)  # valid US (212) number
    assert result is not None
    assert result.display_name == "Jane Doe"
    assert result.entity_type is PhoneEntityType.person
    assert result.confidence == pytest.approx(0.70)
    assert result.name_source == "reverse_lookup"


@pytest.mark.unit
def test_reverse_lookup_non_us_returns_none(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(self: object, *a: object, **k: object) -> dict[str, object]:
        raise AssertionError("must not call network for non-US number")

    _patch_get_json(monkeypatch, boom)
    provider = ReversePhoneLookupProvider(FakeSecretStore(WHITEPAGES_API_KEY="wk"))
    assert provider.enrich("+50688887777", [], NOW) is None


@pytest.mark.unit
def test_reverse_lookup_no_key_returns_none(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(self: object, *a: object, **k: object) -> dict[str, object]:
        raise AssertionError("network must not be called without a credential")

    _patch_get_json(monkeypatch, boom)
    provider = ReversePhoneLookupProvider(FakeSecretStore())
    assert provider.enrich("+12125550123", [], NOW) is None  # US number, but no key


# ── SerpEnrichmentProvider ──────────────────────────────────────────────────


@pytest.mark.unit
def test_serp_knowledge_graph(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_get_json(
        monkeypatch,
        lambda self, url, **kw: {
            "knowledge_graph": {"title": "Sunrise Dental", "type": "Dental clinic"}
        },
    )
    provider = SerpEnrichmentProvider(FakeSecretStore(SERPAPI_API_KEY="sk"))
    result = provider.enrich("+50688887777", [], NOW)
    assert result is not None
    assert result.display_name == "Sunrise Dental"
    assert result.category == "healthcare"
    assert result.confidence >= 0.85


@pytest.mark.unit
def test_serp_directory_only(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_get_json(
        monkeypatch,
        lambda self, url, **kw: {
            "organic_results": [
                {"title": "Joe's Plumbing - Yelp", "link": "https://www.yelp.com/biz/joes"}
            ]
        },
    )
    provider = SerpEnrichmentProvider(FakeSecretStore(SERPAPI_API_KEY="sk"))
    result = provider.enrich(US_NUM, [], NOW)
    assert result is not None
    assert result.display_name == "Joe's Plumbing"
    assert result.entity_type is PhoneEntityType.business


@pytest.mark.unit
def test_serp_no_results_returns_none(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_get_json(monkeypatch, lambda self, url, **kw: {"organic_results": []})
    provider = SerpEnrichmentProvider(FakeSecretStore(SERPAPI_API_KEY="sk"))
    assert provider.enrich(US_NUM, [], NOW) is None


@pytest.mark.unit
def test_serp_no_key_returns_none(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(self: object, *a: object, **k: object) -> dict[str, object]:
        raise AssertionError("network must not be called without a credential")

    _patch_get_json(monkeypatch, boom)
    provider = SerpEnrichmentProvider(FakeSecretStore())
    assert provider.enrich(US_NUM, [], NOW) is None


@pytest.mark.unit
def test_serp_429_retry_routes_through_shared_client(monkeypatch: pytest.MonkeyPatch) -> None:
    """serp's 429 backoff is gone — a 429-then-200 is retried by the shared client.

    Drives the real RetryingHTTPClient retry path (the base, not a per-provider loop),
    proving the deleted _BACKOFF_SCHEDULE/_sleep are now the shared client's job.
    """
    from universal_contacts.schemas import http as http_mod

    responses = [
        (429, {"Retry-After": "1"}),
        (200, None),
    ]
    calls = {"n": 0}

    class _FakeClient:
        def __init__(self, **_: object) -> None: ...

        def __enter__(self) -> "_FakeClient":
            return self

        def __exit__(self, *_: object) -> bool:
            return False

        def request(self, method: str, url: str, **_: object) -> httpx.Response:
            status, headers = responses[calls["n"]]
            calls["n"] += 1
            return httpx.Response(
                status,
                headers=headers or {},
                request=httpx.Request(method, url),
                json={"knowledge_graph": {"title": "Acme Co", "type": ""}},
            )

    sleeps: list[float] = []
    monkeypatch.setattr(http_mod.httpx, "Client", _FakeClient)
    monkeypatch.setattr(http_mod.time, "sleep", lambda s: sleeps.append(s))
    # Pin to a single query variant so the scripted 429→200 isn't re-consumed per variant.
    monkeypatch.setattr(SerpEnrichmentProvider, "_format_variants", staticmethod(lambda n: [n]))

    provider = SerpEnrichmentProvider(FakeSecretStore(SERPAPI_API_KEY="sk"))
    result = provider.enrich(US_NUM, [], NOW)
    assert result is not None
    assert result.display_name == "Acme Co"
    assert calls["n"] == 2  # one retry after the 429
    assert sleeps == [1.0]  # honored Retry-After from the shared client


# ── TwilioLookupProvider ────────────────────────────────────────────────────


@pytest.mark.unit
def test_twilio_toll_free(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_get_json(
        monkeypatch,
        lambda self, url, **kw: {"line_type_intelligence": {"type": "tollFree"}},
    )
    provider = TwilioLookupProvider(
        FakeSecretStore(TWILIO_ACCOUNT_SID="sid", TWILIO_AUTH_TOKEN="tok")
    )
    result = provider.enrich(US_NUM, [], NOW)
    assert result is not None
    assert result.entity_type is PhoneEntityType.business
    assert result.confidence == pytest.approx(0.60)
    assert result.display_name is None
    assert result.line_type == "toll_free"


@pytest.mark.unit
def test_twilio_mobile_person(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_get_json(
        monkeypatch,
        lambda self, url, **kw: {
            "line_type_intelligence": {"type": "mobile", "carrier_name": "T-Mobile US"}
        },
    )
    provider = TwilioLookupProvider(
        FakeSecretStore(TWILIO_ACCOUNT_SID="sid", TWILIO_AUTH_TOKEN="tok")
    )
    result = provider.enrich(US_NUM, [], NOW)
    assert result is not None
    assert result.entity_type is PhoneEntityType.person
    assert result.category == "personal"
    assert result.confidence == pytest.approx(0.45)
    assert result.carrier == "T-Mobile US"


@pytest.mark.unit
def test_twilio_no_credentials_returns_none(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(self: object, *a: object, **k: object) -> dict[str, object]:
        raise AssertionError("network must not be called without a credential")

    _patch_get_json(monkeypatch, boom)
    provider = TwilioLookupProvider(FakeSecretStore())
    assert provider.enrich(US_NUM, [], NOW) is None


# ── TruecallerProvider ──────────────────────────────────────────────────────


@pytest.mark.unit
def test_truecaller_no_consent_no_key_read() -> None:
    class ExplodingStore(FakeSecretStore):
        def get(self, key: str) -> str | None:
            raise AssertionError("vault key must not be read without consent")

    provider = TruecallerProvider(
        user_consented_to_crowd_lookup=False, secret_store=ExplodingStore()
    )
    assert provider.enrich(US_NUM, [], NOW) is None


@pytest.mark.unit
def test_truecaller_spam(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(TruecallerProvider, "_fetch", lambda self, n, k: {"spam_score": 0.92})
    provider = TruecallerProvider(
        user_consented_to_crowd_lookup=True,
        secret_store=FakeSecretStore(TRUECALLER_API_KEY="tk"),
    )
    result = provider.enrich(US_NUM, [], NOW)
    assert result is not None
    assert result.entity_type is PhoneEntityType.spam
    assert result.confidence >= 0.85


@pytest.mark.unit
def test_truecaller_consent_but_no_key(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(self: object, n: str, k: str) -> dict[str, object]:
        raise AssertionError("must not query without a key")

    monkeypatch.setattr(truecaller.TruecallerProvider, "_fetch", boom)
    provider = TruecallerProvider(
        user_consented_to_crowd_lookup=True, secret_store=FakeSecretStore()
    )
    assert provider.enrich(US_NUM, [], NOW) is None
