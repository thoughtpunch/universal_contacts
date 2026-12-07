"""CallerNameProvider — CNAM (telecom caller-ID name) lookup.

CNAM is the SS7-network name database that powers caller ID. It is the cheapest
structured name source and has strong coverage for US landlines, toll-free, and
registered business numbers. Prefers Telnyx (cheaper); falls back to Twilio
Lookup v2 ``caller_name`` when only Twilio credentials are present.

Credentials come exclusively from the injected ``SecretStore`` by
name at call time — never from env, config, or constructor plaintext.
"""

from __future__ import annotations

import logging
from datetime import datetime

import httpx

from universal_contacts.providers.phone_enrichment._common import (
    looks_like_business,
    title_case_if_caps,
)
from universal_contacts.providers.phone_enrichment._http import PhoneEnrichmentHTTPClient
from universal_contacts.schemas.enrichment import EnrichmentResult, PhoneEntityType
from universal_contacts.schemas.errors import ProviderError
from universal_contacts.schemas.http import safe_error_fields
from universal_contacts.schemas.providers import ProviderAccessTier, ProviderManifest, ProviderType
from universal_contacts.schemas.secrets import SecretStore

logger = logging.getLogger("universal_contacts.provider.phone_enrichment.caller_name")

#: Telecom placeholder strings that carry no real identity.
_PLACEHOLDERS = frozenset(
    {"", "WIRELESS CALLER", "UNKNOWN", "UNAVAILABLE", "UNALLOCATED", "TOLL FREE", "CELL PHONE"}
)


class CallerNameProvider:
    """Resolve a caller-ID (CNAM) name for a number via Telnyx or Twilio."""

    MANIFEST: ProviderManifest = ProviderManifest(
        name="caller_name",
        provider_type=ProviderType.unknown,
        access_tier=ProviderAccessTier.SIMPLE_AUTH,
        reads="telecom CNAM caller-ID name via Telnyx or Twilio Lookup v2",
        emits=["EnrichmentResult"],
        requires=["TELNYX_API_KEY or TWILIO_ACCOUNT_SID + TWILIO_AUTH_TOKEN (via the secret store)"],
        self_identity_source="n/a — enrichment only runs for non-owner numbers",
    )

    def __init__(self, secret_store: SecretStore) -> None:
        self._secrets = secret_store
        self._http = PhoneEnrichmentHTTPClient()

    def enrich(
        self, number: str, context_messages: list[str], now: datetime
    ) -> EnrichmentResult | None:
        caller_name = self._fetch_caller_name(number)
        if caller_name is None:
            return None
        cleaned = caller_name.strip()
        if cleaned.upper() in _PLACEHOLDERS:
            return None
        display = title_case_if_caps(cleaned)
        is_business = looks_like_business(display)
        return EnrichmentResult(
            normalized_number=number,
            entity_type=PhoneEntityType.business if is_business else PhoneEntityType.person,
            category="",
            display_name=display,
            confidence=0.80 if is_business else 0.72,
            evidence=[f"CNAM caller name: {display}"],
            providers_used=["CallerNameProvider"],
            provisional=False,
            name_source="cnam",
            enriched_at=now,
        )

    def _fetch_caller_name(self, number: str) -> str | None:
        """Return the raw CNAM string, or None (no credential / no record / error)."""
        telnyx_key = self._secrets.get("TELNYX_API_KEY")
        if telnyx_key:
            return self._fetch_telnyx(number, telnyx_key)
        sid = self._secrets.get("TWILIO_ACCOUNT_SID")
        token = self._secrets.get("TWILIO_AUTH_TOKEN")
        if sid and token:
            return self._fetch_twilio(number, sid, token)
        return None

    def _fetch_telnyx(self, number: str, api_key: str) -> str | None:
        url = f"https://api.telnyx.com/v2/number_lookup/{number}"
        try:
            data = self._http.get_json(
                url,
                headers={"Authorization": f"Bearer {api_key}"},
                params={"type": "caller-name"},
            )
        except (httpx.HTTPError, ProviderError) as exc:
            logger.warning("telnyx CNAM lookup failed", extra=safe_error_fields(exc))
            return None
        caller = (data.get("data") or {}).get("caller_name") or {}
        value = caller.get("caller_name")
        return str(value) if value else None

    def _fetch_twilio(self, number: str, sid: str, token: str) -> str | None:
        url = f"https://lookups.twilio.com/v2/PhoneNumbers/{number}"
        try:
            data = self._http.get_json(url, params={"Fields": "caller_name"}, auth=(sid, token))
        except (httpx.HTTPError, ProviderError) as exc:
            logger.warning("twilio CNAM lookup failed", extra=safe_error_fields(exc))
            return None
        caller = data.get("caller_name") or {}
        value = caller.get("caller_name")
        return str(value) if value else None
