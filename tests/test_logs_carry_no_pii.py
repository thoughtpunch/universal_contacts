"""Log records and wrapped errors carry counts, types and statuses — never identifier values.

Every scenario records all ``universal_contacts`` log output at DEBUG and searches the
complete record (message, arguments, every ``extra`` field, traceback text) for the synthetic
value involved. The HTTP boundary (``httpx.Client``) is scripted; nothing touches a network.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any, Self
from uuid import UUID

import httpx
import pytest

from universal_contacts import storage
from universal_contacts.engine import PeopleEngine
from universal_contacts.enrichment import PhoneEnrichmentEngine
from universal_contacts.providers.phone_enrichment.caller_name import CallerNameProvider
from universal_contacts.providers.phone_enrichment.local_heuristics import LocalHeuristicsProvider
from universal_contacts.providers.phone_enrichment.reverse_lookup import ReversePhoneLookupProvider
from universal_contacts.providers.phone_enrichment.serp import SerpEnrichmentProvider
from universal_contacts.providers.phone_enrichment.twilio_lookup import TwilioLookupProvider
from universal_contacts.schemas import http as http_mod
from universal_contacts.schemas.enrichment import EnrichmentResult, PhoneEntityType
from universal_contacts.schemas.errors import ProviderError
from universal_contacts.schemas.http import safe_error_fields
from universal_contacts.schemas.identity import CanonicalID
from universal_contacts.schemas.providers import ProviderAccessTier, ProviderManifest, ProviderType

pytestmark = pytest.mark.unit

NOW = datetime(2026, 4, 2, 9, tzinfo=UTC)
NUMBER = "+13105550142"
DIGITS = "3105550142"


def _everything_logged(caplog: pytest.LogCaptureFixture) -> str:
    formatter = logging.Formatter()
    parts: list[str] = []
    for record in caplog.records:
        parts.append(record.getMessage())
        parts.append(repr(record.__dict__))
        if record.exc_info:
            parts.append(formatter.formatException(record.exc_info))
    return "\n".join(parts)


@pytest.fixture
def logs(caplog: pytest.LogCaptureFixture) -> pytest.LogCaptureFixture:
    caplog.set_level(logging.DEBUG, logger="universal_contacts")
    return caplog


class _Secrets:
    def __init__(self, **secrets: str) -> None:
        self._secrets = secrets

    def get(self, key: str) -> str | None:
        return self._secrets.get(key)

    def set(self, key: str, value: str) -> None:
        self._secrets[key] = value

    def delete(self, key: str) -> None:
        self._secrets.pop(key, None)


class _Script:
    """Scripted ``httpx.Client``: each step is a status code or an exception to raise."""

    def __init__(self, steps: list[Any]) -> None:
        self.steps = steps
        self.urls: list[str] = []

    def factory(self, **_: object) -> _Script:
        return self

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> bool:
        return False

    def request(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        request = httpx.Request(method, url, params=kwargs.get("params"))
        self.urls.append(str(request.url))
        step = self.steps.pop(0)
        if isinstance(step, type):
            raise step(f"cannot reach {request.url}", request=request)
        return httpx.Response(step, json={}, request=request)


def _script(monkeypatch: pytest.MonkeyPatch, steps: list[Any]) -> _Script:
    script = _Script(steps)
    monkeypatch.setattr(http_mod.httpx, "Client", script.factory)
    monkeypatch.setattr(http_mod.time, "sleep", lambda _seconds: None)
    return script


# ── malformed stored identifier rows ──────────────────────────────────────────


def _owner_with_legacy_row(engine: PeopleEngine) -> str:
    conn = engine._conn_or_raise()
    person_id = "00000000-0000-4000-8000-0000000000aa"
    with conn:
        storage.create_person(conn, person_id, "Tereli Quorvane", NOW.isoformat())
        storage.insert_identifier(
            conn, person_id, "fax", DIGITS, DIGITS, "legacy_import", NOW.isoformat()
        )
        storage.insert_identifier(
            conn, person_id, "email", "tereli@quorvane.example", "tereli@quorvane.example",
            "legacy_import", "not-a-timestamp",
        )
    engine.set_owner(CanonicalID(value=UUID(person_id)))
    return person_id


def test_owner_seed_logs_the_type_of_a_malformed_identifier_not_its_row(
    logs: pytest.LogCaptureFixture,
) -> None:
    engine = PeopleEngine(db_path=":memory:", now=NOW)
    engine.initialize()
    _owner_with_legacy_row(engine)
    engine._append_owner_projection_seed(NOW.isoformat())
    text = _everything_logged(logs)
    skipped = [r for r in logs.records if r.getMessage() == "owner_seed_identifier_skipped"]
    assert {(r.identifier_type, r.error_type) for r in skipped} == {
        ("fax", "ValueError"),
        ("email", "ValueError"),
    }
    assert DIGITS not in text and "quorvane" not in text.lower()


def test_loading_identifiers_logs_the_type_of_a_malformed_row_not_its_value(
    logs: pytest.LogCaptureFixture,
) -> None:
    engine = PeopleEngine(db_path=":memory:", now=NOW)
    engine.initialize()
    person_id = _owner_with_legacy_row(engine)
    assert engine._load_identifiers(engine._conn_or_raise(), person_id) == []
    text = _everything_logged(logs)
    assert any(r.getMessage() == "identifier_row_skipped" for r in logs.records)
    assert DIGITS not in text and "quorvane" not in text.lower()


def test_fts_fallback_logs_the_error_class_not_the_query(
    logs: pytest.LogCaptureFixture,
) -> None:
    engine = PeopleEngine(db_path=":memory:", now=NOW)
    engine.initialize()
    conn = engine._conn_or_raise()
    conn.execute("DROP TABLE persons_fts")
    assert engine.search("Tereli Quorvane") == []
    text = _everything_logged(logs)
    assert "OperationalError" in text
    assert "quorvane" not in text.lower()


# ── outbound HTTP ─────────────────────────────────────────────────────────────


def test_safe_error_fields_name_the_class_and_status_only() -> None:
    request = httpx.Request("GET", f"https://lookups.example/v2/{NUMBER}")
    status_error = httpx.HTTPStatusError(
        f"404 for {request.url}", request=request, response=httpx.Response(404, request=request)
    )
    assert safe_error_fields(status_error) == {"error_type": "HTTPStatusError", "status": 404}
    assert safe_error_fields(ProviderError(f"failed for {NUMBER}")) == {
        "error_type": "ProviderError"
    }


@pytest.mark.parametrize(
    ("steps", "match"),
    [
        ([httpx.ConnectError] * 4, "failed after 3 retries"),
        ([503] * 4, "returned 503 after 3 retries"),
    ],
)
def test_exhausted_retries_raise_and_log_without_the_request_url(
    monkeypatch: pytest.MonkeyPatch,
    logs: pytest.LogCaptureFixture,
    steps: list[Any],
    match: str,
) -> None:
    script = _script(monkeypatch, steps)
    client = TwilioLookupProvider(_Secrets())._http
    with pytest.raises(ProviderError, match=match) as info:
        client.get_json(f"https://lookups.example/v2/PhoneNumbers/{NUMBER}")
    assert NUMBER in script.urls[0]  # the request itself still carries the number
    assert DIGITS not in str(info.value) and DIGITS not in repr(info.value.details)
    assert info.value.details["host"] == "lookups.example"
    assert info.value.details["step"] == "http_request"
    assert DIGITS not in _everything_logged(logs)
    hosts = {getattr(r, "host", None) for r in logs.records}
    assert "lookups.example" in hosts


def _providers() -> list[Any]:
    secrets = _Secrets(
        TELNYX_API_KEY="k",
        TWILIO_ACCOUNT_SID="sid",
        TWILIO_AUTH_TOKEN="tok",
        WHITEPAGES_API_KEY="k",
        NEXTCALLER_API_KEY="k",
        NEXTCALLER_API_SECRET="s",
        SERPAPI_API_KEY="k",
    )
    return [
        CallerNameProvider(secrets),
        CallerNameProvider(_Secrets(TWILIO_ACCOUNT_SID="sid", TWILIO_AUTH_TOKEN="tok")),
        TwilioLookupProvider(secrets),
        ReversePhoneLookupProvider(secrets, backend="whitepages"),
        ReversePhoneLookupProvider(secrets, backend="nextcaller"),
        SerpEnrichmentProvider(secrets),
    ]


@pytest.mark.parametrize("index", range(6))
@pytest.mark.parametrize("failure", [404, httpx.ConnectError])
def test_a_failed_paid_lookup_never_logs_the_number(
    monkeypatch: pytest.MonkeyPatch,
    logs: pytest.LogCaptureFixture,
    index: int,
    failure: Any,
) -> None:
    script = _script(monkeypatch, [failure] * 40)
    provider = _providers()[index]
    provider.enrich(NUMBER, [], NOW)
    assert script.urls and any(DIGITS in url for url in script.urls)
    assert logs.records
    assert DIGITS not in _everything_logged(logs)


def test_skipped_lookups_never_log_the_number(logs: pytest.LogCaptureFixture) -> None:
    foreign = "+445555550142"
    assert ReversePhoneLookupProvider(_Secrets()).enrich(foreign, [], NOW) is None
    assert LocalHeuristicsProvider().enrich("555-01", [], NOW) is None
    text = _everything_logged(logs)
    assert len(logs.records) == 2
    assert "5555550142" not in text and "555-01" not in text


class _Raises:
    MANIFEST = ProviderManifest(
        name="stub_phone_enrichment",
        provider_type=ProviderType.contacts,
        access_tier=ProviderAccessTier.MACOS_FREE_RIDE,
        reads="test phone enrichment",
        emits=["EnrichmentResult"],
        requires=[],
        self_identity_source="test fixture",
    )

    def __init__(self, result: EnrichmentResult | None = None) -> None:
        self._result = result

    def enrich(
        self, number: str, context_messages: list[str], now: datetime
    ) -> EnrichmentResult | None:
        if self._result is None:
            raise RuntimeError(f"lookup of {number} failed")
        return self._result


def test_enrichment_aggregation_never_logs_the_number(logs: pytest.LogCaptureFixture) -> None:
    people = PeopleEngine(db_path=":memory:", now=NOW)
    people.initialize()
    spam = EnrichmentResult(
        normalized_number=NUMBER,
        entity_type=PhoneEntityType.spam,
        category="spam",
        display_name=None,
        confidence=0.85,
        evidence=[],
        providers_used=["TruecallerProvider"],
        provisional=False,
        name_source=None,
        enriched_at=NOW,
    )
    spam_detector = type("TruecallerProvider", (_Raises,), {})(spam)
    skipped = type("SerpEnrichmentProvider", (_Raises,), {})()
    failing = type("TwilioLookupProvider", (_Raises,), {})()
    engine = PhoneEnrichmentEngine(
        db=people, identity_sink=people, providers=[spam_detector, failing, skipped], now=NOW
    )
    engine.enqueue_enrichment(NUMBER, [], "imessage")
    messages = {r.getMessage() for r in logs.records}
    assert "phone_enrichment: skipping name provider after spam" in messages
    assert "phone_enrichment: provider raised; continuing" in messages
    assert DIGITS not in _everything_logged(logs)
