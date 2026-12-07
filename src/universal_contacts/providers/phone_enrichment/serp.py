"""SerpEnrichmentProvider — web-presence verification via SerpAPI.

Best provider for international numbers and business web presence: surfaces
Google Business Profiles / knowledge graphs and local directory listings that
telecom databases miss. Queries every number format variant and merges results.
Credentials come from the injected ``SecretStore`` by name at call time.
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any

import httpx
import phonenumbers

from universal_contacts.providers.phone_enrichment._http import PhoneEnrichmentHTTPClient
from universal_contacts.schemas.enrichment import EnrichmentResult, PhoneEntityType
from universal_contacts.schemas.errors import ProviderError
from universal_contacts.schemas.http import safe_error_fields
from universal_contacts.schemas.phone import normalize_phone_e164
from universal_contacts.schemas.providers import ProviderAccessTier, ProviderManifest, ProviderType
from universal_contacts.schemas.secrets import SecretStore

logger = logging.getLogger("universal_contacts.provider.phone_enrichment.serp")

#: Domains whose presence implies a particular source-confidence tier.
_DIRECTORY_DOMAINS = ("yelp.", "yellowpages.", "bbb.org", "manta.", "foursquare.")
_SOCIAL_DOMAINS = ("facebook.", "linkedin.")
_FORUM_DOMAINS = ("reddit.", "quora.", "twitter.", "x.com")


class SerpEnrichmentProvider:
    """Resolve a name from web search results across number-format variants."""

    MANIFEST: ProviderManifest = ProviderManifest(
        name="serp",
        provider_type=ProviderType.unknown,
        access_tier=ProviderAccessTier.SIMPLE_AUTH,
        reads="web search results (knowledge graph, directories) via SerpAPI",
        emits=["EnrichmentResult"],
        requires=["SERPAPI_API_KEY (via the secret store)"],
        self_identity_source="n/a — enrichment only runs for non-owner numbers",
    )

    def __init__(self, secret_store: SecretStore) -> None:
        self._secrets = secret_store
        self._http = PhoneEnrichmentHTTPClient()

    def enrich(
        self, number: str, context_messages: list[str], now: datetime
    ) -> EnrichmentResult | None:
        key = self._secrets.get("SERPAPI_API_KEY")
        if not key:
            return None
        best_name: str | None = None
        best_confidence = 0.0
        best_category = ""
        evidence: list[str] = []
        seen_results = 0
        for variant in self._format_variants(number):
            payload = self._fetch(variant, key)
            if payload is None:
                continue
            name, confidence, category, note = self._extract_best(payload)
            if note:
                evidence.append(note)
            if name is not None:
                seen_results += 1
                if confidence > best_confidence:
                    best_name, best_confidence, best_category = name, confidence, category
        if best_name is None or seen_results == 0:
            return None
        is_business = best_category != "" or best_confidence >= 0.60
        return EnrichmentResult(
            normalized_number=number,
            entity_type=PhoneEntityType.business if is_business else PhoneEntityType.person,
            category=best_category,
            display_name=best_name,
            confidence=best_confidence,
            evidence=evidence or [f"serp result: {best_name}"],
            providers_used=["SerpEnrichmentProvider"],
            provisional=False,
            name_source="serp",
            enriched_at=now,
        )

    @staticmethod
    def _format_variants(number: str) -> list[str]:
        try:
            parsed = phonenumbers.parse(number, "US")
        except phonenumbers.NumberParseException:
            return [number]
        # E.164 via the single canonical normalizer (RZI-014/E029); NATIONAL formatting (a
        # search-query variant, not an identity key) stays a direct phonenumbers call.
        e164 = normalize_phone_e164(number)
        national = phonenumbers.format_number(parsed, phonenumbers.PhoneNumberFormat.NATIONAL)
        dotted = national.replace("(", "").replace(")", "").replace(" ", ".").replace("-", ".")
        # Preserve order, drop duplicates and any unparseable e164.
        out: list[str] = []
        for v in (e164, national, dotted):
            if v is not None and v not in out:
                out.append(v)
        return out

    def _fetch(self, query: str, key: str) -> dict[str, Any] | None:
        """Query SerpAPI. None on error. 429/5xx backoff is the shared client's job."""
        params = {"engine": "google", "q": f'"{query}"', "api_key": key}
        try:
            return self._http.get_json("https://serpapi.com/search.json", params=params)
        except httpx.HTTPStatusError as exc:
            logger.warning("serpapi lookup failed", extra={"status": exc.response.status_code})
            return None
        except (httpx.HTTPError, ProviderError) as exc:
            logger.warning("serpapi request error", extra=safe_error_fields(exc))
            return None

    def _extract_best(self, payload: dict[str, Any]) -> tuple[str | None, float, str, str | None]:
        """Return (name, confidence, category, evidence_note) for one SERP payload."""
        kg = payload.get("knowledge_graph") or {}
        if kg.get("title"):
            category = self._map_category(str(kg.get("type") or ""))
            return (str(kg["title"]), 0.85, category, f"knowledge graph: {kg['title']}")
        organic = payload.get("organic_results") or []
        for result in organic:
            link = str(result.get("link") or "").lower()
            title = str(result.get("title") or "").strip()
            if not title:
                continue
            confidence, note = self._score_source(link)
            name = title.split(" - ", maxsplit=1)[0].split(" | ", maxsplit=1)[0].strip()
            return (name, confidence, "", note)
        return (None, 0.0, "", None)

    @staticmethod
    def _score_source(link: str) -> tuple[float, str]:
        if any(d in link for d in _SOCIAL_DOMAINS):
            return (0.65, "social business page")
        if any(d in link for d in _DIRECTORY_DOMAINS):
            return (0.60, "local directory listing")
        if any(d in link for d in _FORUM_DOMAINS):
            return (0.35, "forum/social mention")
        if link.endswith(".gov") or ".gov/" in link:
            return (0.90, "government/registry listing")
        return (0.88, "official site match")

    @staticmethod
    def _map_category(kg_type: str) -> str:
        lowered = kg_type.lower()
        if any(w in lowered for w in ("dental", "clinic", "medical", "doctor", "health")):
            return "healthcare"
        if any(w in lowered for w in ("restaurant", "cafe", "food")):
            return "food"
        if "delivery" in lowered or "courier" in lowered:
            return "delivery"
        return ""
