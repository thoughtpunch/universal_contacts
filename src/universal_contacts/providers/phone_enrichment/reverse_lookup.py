"""ReversePhoneLookupProvider — Whitepages Pro / Nextcaller reverse lookup.

Dedicated reverse-lookup services that combine CNAM, carrier data, and their own
name databases. Best coverage for US numbers — fills the mobile-name gap where
CNAM is blank. Returns None (no attempt) for non-US numbers. Credentials are
fetched from the injected ``SecretStore`` by name at call time.
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Literal

import httpx

from universal_contacts.providers.phone_enrichment._common import is_us_number, looks_like_business
from universal_contacts.providers.phone_enrichment._http import PhoneEnrichmentHTTPClient
from universal_contacts.schemas.enrichment import EnrichmentResult, PhoneEntityType
from universal_contacts.schemas.errors import ProviderError
from universal_contacts.schemas.http import safe_error_fields
from universal_contacts.schemas.providers import ProviderAccessTier, ProviderManifest, ProviderType
from universal_contacts.schemas.secrets import SecretStore

logger = logging.getLogger("universal_contacts.provider.phone_enrichment.reverse_lookup")


class ReversePhoneLookupProvider:
    """Resolve a name + line type for US numbers via Whitepages Pro / Nextcaller."""

    MANIFEST: ProviderManifest = ProviderManifest(
        name="reverse_lookup",
        provider_type=ProviderType.unknown,
        access_tier=ProviderAccessTier.SIMPLE_AUTH,
        reads="reverse phone lookup (name, line type) via Whitepages Pro or Nextcaller",
        emits=["EnrichmentResult"],
        requires=["WHITEPAGES_API_KEY or NEXTCALLER_API_KEY+SECRET (via the secret store)"],
        self_identity_source="n/a — enrichment only runs for non-owner numbers",
    )

    def __init__(
        self,
        secret_store: SecretStore,
        backend: Literal["whitepages", "nextcaller"] = "whitepages",
    ) -> None:
        self._secrets = secret_store
        self._backend = backend
        self._http = PhoneEnrichmentHTTPClient()

    def enrich(
        self, number: str, context_messages: list[str], now: datetime
    ) -> EnrichmentResult | None:
        if not is_us_number(number):
            logger.debug("reverse lookup skipped for non-US number")
            return None
        parsed = self._fetch(number)
        if parsed is None:
            return None
        name = parsed.get("name")
        line_type = parsed.get("line_type")
        if not name and not line_type:
            return None
        evidence: list[str] = []
        city = parsed.get("city")
        has_address = bool(city)
        if line_type:
            evidence.append(f"reverse lookup line type: {line_type}")
        if not name:
            return None
        is_business = looks_like_business(str(name))
        confidence = 0.82 if has_address else 0.70
        if city:
            evidence.append(f"reverse lookup located in {city}")
        evidence.append(f"reverse lookup name: {name}")
        return EnrichmentResult(
            normalized_number=number,
            entity_type=PhoneEntityType.business if is_business else PhoneEntityType.person,
            category="",
            display_name=str(name),
            confidence=confidence,
            evidence=evidence,
            providers_used=["ReversePhoneLookupProvider"],
            line_type=str(line_type) if line_type else None,
            provisional=False,
            name_source="reverse_lookup",
            enriched_at=now,
        )

    def _fetch(self, number: str) -> dict[str, Any] | None:
        """Return {name, line_type, carrier, city} or None (no credential / error)."""
        if self._backend == "nextcaller":
            return self._fetch_nextcaller(number)
        return self._fetch_whitepages(number)

    def _fetch_whitepages(self, number: str) -> dict[str, Any] | None:
        key = self._secrets.get("WHITEPAGES_API_KEY")
        if not key:
            return None
        url = "https://proapi.whitepages.com/3.0/phone"
        try:
            data = self._http.get_json(url, params={"api_key": key, "phone": number})
        except (httpx.HTTPError, ProviderError) as exc:
            logger.warning("whitepages lookup failed", extra=safe_error_fields(exc))
            return None
        results = data.get("belongs_to") or []
        owner = results[0] if results else {}
        associated = (data.get("associated_locations") or [{}])[0]
        return {
            "name": owner.get("name"),
            "line_type": data.get("line_type"),
            "carrier": data.get("carrier"),
            "city": (associated.get("address") or {}).get("city"),
        }

    def _fetch_nextcaller(self, number: str) -> dict[str, Any] | None:
        key = self._secrets.get("NEXTCALLER_API_KEY")
        secret = self._secrets.get("NEXTCALLER_API_SECRET")
        if not (key and secret):
            return None
        url = "https://api.nextcaller.com/v2.1/records/"
        try:
            data = self._http.get_json(
                url, params={"phone": number, "format": "json"}, auth=(key, secret)
            )
        except (httpx.HTTPError, ProviderError) as exc:
            logger.warning("nextcaller lookup failed", extra=safe_error_fields(exc))
            return None
        records = data.get("records") or []
        rec = records[0] if records else {}
        return {
            "name": rec.get("name"),
            "line_type": rec.get("line_type"),
            "carrier": rec.get("carrier"),
            "city": (rec.get("address") or [{}])[0].get("city")
            if isinstance(rec.get("address"), list)
            else None,
        }
