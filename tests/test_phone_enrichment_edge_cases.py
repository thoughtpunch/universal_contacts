"""Edge-case behaviour of the phone-enrichment providers.

Every paid provider is exercised through a monkeypatched ``PhoneEnrichmentHTTPClient``
boundary (``get_json`` or the underlying ``_request``) — no test makes a network call.
The WhatsApp readers only open synthetic SQLite files created under ``tmp_path``.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest

from universal_contacts.providers.phone_enrichment._common import is_us_number
from universal_contacts.providers.phone_enrichment._http import PhoneEnrichmentHTTPClient
from universal_contacts.providers.phone_enrichment.caller_name import CallerNameProvider
from universal_contacts.providers.phone_enrichment.local_heuristics import (
    LocalHeuristicsProvider,
)
from universal_contacts.providers.phone_enrichment.reverse_lookup import (
    ReversePhoneLookupProvider,
)
from universal_contacts.providers.phone_enrichment.serp import SerpEnrichmentProvider
from universal_contacts.providers.phone_enrichment.truecaller import TruecallerProvider
from universal_contacts.providers.phone_enrichment.twilio_lookup import TwilioLookupProvider
from universal_contacts.providers.phone_enrichment.whatsapp_names import (
    GroupMemberNameProvider,
    WhatsAppPushNameProvider,
)
from universal_contacts.schemas.enrichment import PhoneEntityType
from universal_contacts.schemas.errors import ProviderError

pytestmark = pytest.mark.unit

NOW = datetime(2026, 6, 14, tzinfo=UTC)
US_NUM = "+15555550100"
NYC_NUM = "+12125550123"  # a valid US number, so reverse lookup runs


class FakeSecretStore:
    def __init__(self, **secrets: str) -> None:
        self._secrets = secrets

    def get(self, key: str) -> str | None:
        return self._secrets.get(key)

    def set(self, key: str, value: str) -> None:
        self._secrets[key] = value

    def delete(self, key: str) -> None:
        self._secrets.pop(key, None)


def _returns(monkeypatch: pytest.MonkeyPatch, payload: dict[str, Any]) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []

    def fake(self: object, url: str, **kwargs: Any) -> dict[str, Any]:
        calls.append({"url": url, **kwargs})
        return payload

    monkeypatch.setattr(PhoneEnrichmentHTTPClient, "get_json", fake)
    return calls


def _raises(monkeypatch: pytest.MonkeyPatch, exc: Exception) -> None:
    def fake(self: object, url: str, **kwargs: Any) -> dict[str, Any]:
        raise exc

    monkeypatch.setattr(PhoneEnrichmentHTTPClient, "get_json", fake)


def _status_error(status: int) -> httpx.HTTPStatusError:
    request = httpx.Request("GET", "https://vendor.example/lookup")
    return httpx.HTTPStatusError(
        "boom", request=request, response=httpx.Response(status, request=request)
    )


# ── shared helpers + HTTP boundary ───────────────────────────────────────────


def test_is_us_number_false_for_unparseable_input() -> None:
    assert is_us_number("not a phone") is False
    assert is_us_number(NYC_NUM) is True


def test_get_json_parses_body_and_raises_on_non_retryable_status(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: dict[str, Any] = {}

    def fake_request(self: object, method: str, url: str, **kwargs: Any) -> httpx.Response:
        seen.update(method=method, url=url, **kwargs)
        status = 404 if "missing" in url else 200
        return httpx.Response(status, json={"ok": True}, request=httpx.Request(method, url))

    monkeypatch.setattr(PhoneEnrichmentHTTPClient, "_request", fake_request)
    client = PhoneEnrichmentHTTPClient()

    assert client.get_json("https://vendor.example/found", params={"q": "1"}) == {"ok": True}
    assert seen["method"] == "GET"
    assert seen["headers"] == {}  # None headers become an empty dict
    assert seen["params"] == {"q": "1"}
    with pytest.raises(httpx.HTTPStatusError):
        client.get_json("https://vendor.example/missing", headers={"X": "y"})


# ── CallerNameProvider ───────────────────────────────────────────────────────


def test_cnam_twilio_error_returns_none(monkeypatch: pytest.MonkeyPatch) -> None:
    _raises(monkeypatch, ProviderError("retries exhausted"))
    provider = CallerNameProvider(FakeSecretStore(TWILIO_ACCOUNT_SID="s", TWILIO_AUTH_TOKEN="t"))
    assert provider.enrich(US_NUM, [], NOW) is None


@pytest.mark.parametrize(
    ("store", "payload"),
    [
        ({"TELNYX_API_KEY": "tk"}, {"data": None}),
        ({"TWILIO_ACCOUNT_SID": "s", "TWILIO_AUTH_TOKEN": "t"}, {"caller_name": None}),
    ],
)
def test_cnam_missing_record_returns_none(
    monkeypatch: pytest.MonkeyPatch, store: dict[str, str], payload: dict[str, Any]
) -> None:
    _returns(monkeypatch, payload)
    assert CallerNameProvider(FakeSecretStore(**store)).enrich(US_NUM, [], NOW) is None


def test_cnam_twilio_needs_both_sid_and_token(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _returns(monkeypatch, {"caller_name": {"caller_name": "Zorvath Quellin"}})
    assert (
        CallerNameProvider(FakeSecretStore(TWILIO_ACCOUNT_SID="s")).enrich(US_NUM, [], NOW) is None
    )
    assert calls == []


# ── ReversePhoneLookupProvider ───────────────────────────────────────────────


def test_whitepages_with_city_is_higher_confidence(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _returns(
        monkeypatch,
        {
            "belongs_to": [{"name": "Quillon Hartvane"}],
            "line_type": "mobile",
            "associated_locations": [{"address": {"city": "Springfield"}}],
        },
    )
    result = ReversePhoneLookupProvider(FakeSecretStore(WHITEPAGES_API_KEY="wk")).enrich(
        NYC_NUM, [], NOW
    )
    assert result is not None
    assert result.confidence == pytest.approx(0.82)
    assert result.line_type == "mobile"
    assert result.evidence == [
        "reverse lookup line type: mobile",
        "reverse lookup located in Springfield",
        "reverse lookup name: Quillon Hartvane",
    ]
    assert calls[0]["params"] == {"api_key": "wk", "phone": NYC_NUM}


def test_whitepages_business_name_without_line_type(monkeypatch: pytest.MonkeyPatch) -> None:
    _returns(monkeypatch, {"belongs_to": [{"name": "Brindlewood Dental LLC"}]})
    result = ReversePhoneLookupProvider(FakeSecretStore(WHITEPAGES_API_KEY="wk")).enrich(
        NYC_NUM, [], NOW
    )
    assert result is not None
    assert result.entity_type is PhoneEntityType.business
    assert result.line_type is None
    assert result.confidence == pytest.approx(0.70)


def test_whitepages_empty_record_returns_none(monkeypatch: pytest.MonkeyPatch) -> None:
    _returns(monkeypatch, {})
    provider = ReversePhoneLookupProvider(FakeSecretStore(WHITEPAGES_API_KEY="wk"))
    assert provider.enrich(NYC_NUM, [], NOW) is None


def test_whitepages_line_type_without_name_returns_none(monkeypatch: pytest.MonkeyPatch) -> None:
    _returns(monkeypatch, {"belongs_to": [], "line_type": "landline"})
    provider = ReversePhoneLookupProvider(FakeSecretStore(WHITEPAGES_API_KEY="wk"))
    assert provider.enrich(NYC_NUM, [], NOW) is None


def test_whitepages_http_error_returns_none(monkeypatch: pytest.MonkeyPatch) -> None:
    _raises(monkeypatch, _status_error(500))
    provider = ReversePhoneLookupProvider(FakeSecretStore(WHITEPAGES_API_KEY="wk"))
    assert provider.enrich(NYC_NUM, [], NOW) is None


def test_nextcaller_record_with_address_list(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _returns(
        monkeypatch,
        {
            "records": [
                {"name": "Pell Ostrander", "line_type": "landline", "address": [{"city": "Avalon"}]}
            ]
        },
    )
    provider = ReversePhoneLookupProvider(
        FakeSecretStore(NEXTCALLER_API_KEY="k", NEXTCALLER_API_SECRET="s"), backend="nextcaller"
    )
    result = provider.enrich(NYC_NUM, [], NOW)
    assert result is not None
    assert result.display_name == "Pell Ostrander"
    assert result.confidence == pytest.approx(0.82)
    assert calls[0]["auth"] == ("k", "s")
    assert calls[0]["url"].startswith("https://api.nextcaller.com/")


def test_nextcaller_non_list_address_has_no_city(monkeypatch: pytest.MonkeyPatch) -> None:
    _returns(monkeypatch, {"records": [{"name": "Pell Ostrander", "address": "elsewhere"}]})
    provider = ReversePhoneLookupProvider(
        FakeSecretStore(NEXTCALLER_API_KEY="k", NEXTCALLER_API_SECRET="s"), backend="nextcaller"
    )
    result = provider.enrich(NYC_NUM, [], NOW)
    assert result is not None
    assert result.confidence == pytest.approx(0.70)


def test_nextcaller_no_records_returns_none(monkeypatch: pytest.MonkeyPatch) -> None:
    _returns(monkeypatch, {"records": []})
    provider = ReversePhoneLookupProvider(
        FakeSecretStore(NEXTCALLER_API_KEY="k", NEXTCALLER_API_SECRET="s"), backend="nextcaller"
    )
    assert provider.enrich(NYC_NUM, [], NOW) is None


def test_nextcaller_missing_secret_makes_no_request(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _returns(monkeypatch, {})
    provider = ReversePhoneLookupProvider(
        FakeSecretStore(NEXTCALLER_API_KEY="k"), backend="nextcaller"
    )
    assert provider.enrich(NYC_NUM, [], NOW) is None
    assert calls == []


def test_nextcaller_error_returns_none(monkeypatch: pytest.MonkeyPatch) -> None:
    _raises(monkeypatch, httpx.ConnectError("refused"))
    provider = ReversePhoneLookupProvider(
        FakeSecretStore(NEXTCALLER_API_KEY="k", NEXTCALLER_API_SECRET="s"), backend="nextcaller"
    )
    assert provider.enrich(NYC_NUM, [], NOW) is None


# ── SerpEnrichmentProvider ───────────────────────────────────────────────────


def test_serp_format_variants() -> None:
    assert SerpEnrichmentProvider._format_variants(NYC_NUM) == [
        NYC_NUM,
        "(212) 555-0123",
        "212.555.0123",
    ]
    # Unparseable input is queried verbatim.
    assert SerpEnrichmentProvider._format_variants("no digits") == ["no digits"]
    # Parseable but not a possible number: no E.164 variant, and duplicates collapse.
    assert SerpEnrichmentProvider._format_variants("12") == ["12"]


@pytest.mark.parametrize(
    ("link", "expected"),
    [
        ("https://www.facebook.com/brindlewood", (0.65, "social business page")),
        ("https://www.yelp.com/biz/brindlewood", (0.60, "local directory listing")),
        ("https://www.reddit.com/r/scams", (0.35, "forum/social mention")),
        ("https://registry.example.gov", (0.90, "government/registry listing")),
        ("https://registry.example.gov/record/1", (0.90, "government/registry listing")),
        ("https://brindlewood.example", (0.88, "official site match")),
    ],
)
def test_serp_score_source(link: str, expected: tuple[float, str]) -> None:
    assert SerpEnrichmentProvider._score_source(link) == expected


@pytest.mark.parametrize(
    ("kg_type", "category"),
    [
        ("Dental clinic", "healthcare"),
        ("Italian restaurant", "food"),
        ("Courier service", "delivery"),
        ("Parcel delivery", "delivery"),
        ("Hardware store", ""),
    ],
)
def test_serp_map_category(kg_type: str, category: str) -> None:
    assert SerpEnrichmentProvider._map_category(kg_type) == category


def test_serp_skips_untitled_results_and_picks_best_variant(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    responses = iter(
        [
            None,  # first variant: vendor error → skipped
            {
                "organic_results": [
                    {"title": "", "link": "x"},
                    {"title": "Zorvath | Forum", "link": "https://reddit.com/r/x"},
                ]
            },
            {
                "organic_results": [
                    {"title": "Zorvath Quellin - Official", "link": "https://zq.example"}
                ]
            },
        ]
    )
    monkeypatch.setattr(SerpEnrichmentProvider, "_fetch", lambda self, q, k: next(responses))
    result = SerpEnrichmentProvider(FakeSecretStore(SERPAPI_API_KEY="sk")).enrich(NYC_NUM, [], NOW)
    assert result is not None
    assert result.display_name == "Zorvath Quellin"
    assert result.confidence == pytest.approx(0.88)
    assert result.evidence == ["forum/social mention", "official site match"]


def test_serp_low_confidence_person_without_evidence_note(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(SerpEnrichmentProvider, "_format_variants", staticmethod(lambda n: [n]))
    monkeypatch.setattr(
        SerpEnrichmentProvider,
        "_extract_best",
        lambda self, payload: ("Quillon Hartvane", 0.35, "", None),
    )
    _returns(monkeypatch, {"organic_results": []})
    result = SerpEnrichmentProvider(FakeSecretStore(SERPAPI_API_KEY="sk")).enrich(US_NUM, [], NOW)
    assert result is not None
    assert result.entity_type is PhoneEntityType.person
    assert result.evidence == ["serp result: Quillon Hartvane"]


@pytest.mark.parametrize(
    "exc", [_status_error(403), httpx.ReadTimeout("slow"), ProviderError("retries exhausted")]
)
def test_serp_fetch_errors_return_none(monkeypatch: pytest.MonkeyPatch, exc: Exception) -> None:
    _raises(monkeypatch, exc)
    provider = SerpEnrichmentProvider(FakeSecretStore(SERPAPI_API_KEY="sk"))
    assert provider._fetch(US_NUM, "sk") is None
    assert provider.enrich(US_NUM, [], NOW) is None


# ── TwilioLookupProvider ─────────────────────────────────────────────────────


def test_twilio_error_returns_none(monkeypatch: pytest.MonkeyPatch) -> None:
    _raises(monkeypatch, _status_error(401))
    provider = TwilioLookupProvider(FakeSecretStore(TWILIO_ACCOUNT_SID="s", TWILIO_AUTH_TOKEN="t"))
    assert provider.enrich(US_NUM, [], NOW) is None


def test_twilio_missing_line_type_returns_none(monkeypatch: pytest.MonkeyPatch) -> None:
    _returns(monkeypatch, {"line_type_intelligence": None})
    provider = TwilioLookupProvider(FakeSecretStore(TWILIO_ACCOUNT_SID="s", TWILIO_AUTH_TOKEN="t"))
    assert provider.enrich(US_NUM, [], NOW) is None


def test_twilio_unknown_line_type_uses_default_classification(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _returns(monkeypatch, {"line_type_intelligence": {"type": "pager"}})
    provider = TwilioLookupProvider(FakeSecretStore(TWILIO_ACCOUNT_SID="s", TWILIO_AUTH_TOKEN="t"))
    result = provider.enrich(US_NUM, [], NOW)
    assert result is not None
    assert result.entity_type is PhoneEntityType.unknown
    assert result.confidence == pytest.approx(0.40)
    assert result.line_type == "pager"
    assert result.carrier is None


# ── TruecallerProvider ───────────────────────────────────────────────────────


def _truecaller() -> TruecallerProvider:
    return TruecallerProvider(
        user_consented_to_crowd_lookup=True,
        secret_store=FakeSecretStore(TRUECALLER_API_KEY="tk"),
    )


def test_truecaller_fetch_is_a_documented_stub() -> None:
    with pytest.raises(NotImplementedError):
        _truecaller().enrich(US_NUM, [], NOW)


@pytest.mark.parametrize("payload", [None, {"spam_score": 0.1}, {"spam_score": None, "name": ""}])
def test_truecaller_no_usable_payload_returns_none(
    monkeypatch: pytest.MonkeyPatch, payload: dict[str, Any] | None
) -> None:
    monkeypatch.setattr(TruecallerProvider, "_fetch", lambda self, n, k: payload)
    assert _truecaller().enrich(US_NUM, [], NOW) is None


def test_truecaller_crowd_name(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        TruecallerProvider, "_fetch", lambda self, n, k: {"spam_score": 0.2, "name": "Pell Os"}
    )
    result = _truecaller().enrich(US_NUM, [], NOW)
    assert result is not None
    assert result.entity_type is PhoneEntityType.person
    assert result.display_name == "Pell Os"
    assert result.name_source == "truecaller"


# ── LocalHeuristicsProvider ──────────────────────────────────────────────────

LOCAL = LocalHeuristicsProvider()
CA_NUM = "+13065550142"


def test_local_impossible_number_returns_none() -> None:
    assert LOCAL.enrich("+1306", [], NOW) is None


def test_local_malformed_json_metadata_is_ignored() -> None:
    result = LOCAL.enrich(CA_NUM, ["{not json"], NOW)
    assert result is not None
    assert result.display_name is None


def test_local_non_object_json_metadata_is_ignored() -> None:
    result = LOCAL.enrich(CA_NUM, ["[1, 2]"], NOW)
    assert result is not None
    assert result.display_name is None


def test_local_business_flag_without_name_falls_through() -> None:
    meta = json.dumps({"__whatsapp_business__": True, "name": "  "})
    result = LOCAL.enrich(CA_NUM, [meta], NOW)
    assert result is not None
    assert result.display_name is None


def test_local_business_with_website_only_is_medium_confidence() -> None:
    meta = json.dumps(
        {"__whatsapp_business__": True, "name": "Brindlewood", "website": "https://b.example"}
    )
    result = LOCAL.enrich(CA_NUM, [meta], NOW)
    assert result is not None
    assert result.display_name == "Brindlewood"
    assert result.confidence == pytest.approx(0.70)
    assert result.category == ""  # no category from the profile, line type is not special


def test_local_tilde_only_pushname_is_no_name() -> None:
    meta = json.dumps({"__whatsapp_pushname__": "~ "})
    result = LOCAL.enrich(CA_NUM, [meta], NOW)
    assert result is not None
    assert result.display_name is None


def test_local_business_pushname_is_business() -> None:
    meta = json.dumps({"__whatsapp_pushname__": "~Brindlewood Dental"})
    result = LOCAL.enrich(CA_NUM, [meta], NOW)
    assert result is not None
    assert result.entity_type is PhoneEntityType.business
    assert result.name_source == "whatsapp_pushname"


def test_local_signature_skips_blank_lines_and_finds_company_token() -> None:
    ctx = ["We ship tomorrow via Quellin Freight LLC today\n\n   \n"]
    result = LOCAL.enrich(CA_NUM, ctx, NOW)
    assert result is not None
    assert result.display_name == "We ship tomorrow via Quellin Freight LLC"
    assert result.entity_type is PhoneEntityType.business
    assert result.name_source == "message_signature"


def test_local_signature_after_metadata_entry() -> None:
    ctx = [json.dumps({"unrelated": 1}), "see you then\nThanks, Pell"]
    result = LOCAL.enrich(CA_NUM, ctx, NOW)
    assert result is not None
    assert result.display_name == "Pell"
    assert result.entity_type is PhoneEntityType.person


# ── WhatsApp local readers (synthetic DB under tmp_path only) ────────────────


def _wa_db(path: Path, *, push_rows: list[tuple[Any, ...]], member_rows: list[tuple[Any, ...]]):
    with sqlite3.connect(path) as conn:
        conn.executescript(
            """
            CREATE TABLE ZWAPROFILEPUSHNAME (Z_PK INTEGER PRIMARY KEY, ZJID TEXT, ZPUSHNAME TEXT);
            CREATE TABLE ZWAGROUPMEMBER (
                Z_PK INTEGER PRIMARY KEY, ZMEMBERJID TEXT, ZCONTACTNAME TEXT, ZFIRSTNAME TEXT
            );
            """
        )
        conn.executemany("INSERT INTO ZWAPROFILEPUSHNAME VALUES (?, ?, ?)", push_rows)
        conn.executemany("INSERT INTO ZWAGROUPMEMBER VALUES (?, ?, ?, ?)", member_rows)
    conn.close()
    return path


@pytest.mark.parametrize("provider_cls", [WhatsAppPushNameProvider, GroupMemberNameProvider])
def test_wa_readers_reject_unnormalizable_number(tmp_path: Path, provider_cls: type) -> None:
    db = _wa_db(tmp_path / "wa.sqlite", push_rows=[], member_rows=[])
    assert provider_cls(db).enrich("not a phone", [], NOW) is None


@pytest.mark.parametrize("provider_cls", [WhatsAppPushNameProvider, GroupMemberNameProvider])
def test_wa_readers_none_when_no_matching_row(tmp_path: Path, provider_cls: type) -> None:
    db = _wa_db(tmp_path / "wa.sqlite", push_rows=[], member_rows=[])
    assert provider_cls(db).enrich("+15550101299", [], NOW) is None


@pytest.mark.parametrize("provider_cls", [WhatsAppPushNameProvider, GroupMemberNameProvider])
def test_wa_readers_none_on_unreadable_schema(tmp_path: Path, provider_cls: type) -> None:
    db = tmp_path / "wa.sqlite"
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE unrelated (x)")
    conn.close()
    assert provider_cls(db).enrich("+15550101234", [], NOW) is None


def test_pushname_of_only_tilde_is_no_name(tmp_path: Path) -> None:
    db = _wa_db(
        tmp_path / "wa.sqlite",
        push_rows=[(1, "15550101234@s.whatsapp.net", "~")],
        member_rows=[],
    )
    assert WhatsAppPushNameProvider(db).enrich("+15550101234", [], NOW) is None


def test_group_member_falls_back_to_first_name(tmp_path: Path) -> None:
    db = _wa_db(
        tmp_path / "wa.sqlite",
        push_rows=[],
        member_rows=[
            (1, "15550101234", None, "Quillon"),
            (2, "15550101235@s.whatsapp.net", None, "  "),
        ],
    )
    result = GroupMemberNameProvider(db).enrich("+15550101234", [], NOW)
    assert result is not None
    assert result.display_name == "Quillon"
    assert GroupMemberNameProvider(db).enrich("+15550101235", [], NOW) is None


def test_group_member_disabled_without_configured_path() -> None:
    assert GroupMemberNameProvider(None).enrich("+15550101234", [], NOW) is None
