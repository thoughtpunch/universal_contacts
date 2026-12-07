"""TwilioLookupProvider — telecom line-type classification (no name).

Supplements the name providers with authoritative line-type and carrier signal
from Twilio Lookup v2. Never sets a display name. Credentials are fetched from
the injected ``SecretStore`` by name at call time.
"""

from __future__ import annotations

import logging
from datetime import datetime

import httpx

from universal_contacts.providers.phone_enrichment._http import PhoneEnrichmentHTTPClient
from universal_contacts.schemas.enrichment import EnrichmentResult, PhoneEntityType
from universal_contacts.schemas.errors import ProviderError
from universal_contacts.schemas.http import safe_error_fields
from universal_contacts.schemas.providers import ProviderAccessTier, ProviderManifest, ProviderType
from universal_contacts.schemas.secrets import SecretStore

logger = logging.getLogger("universal_contacts.provider.phone_enrichment.twilio_lookup")

#: line_type → (entity_type, category, confidence)
_LINE_TYPE_CLASSIFICATION: dict[str, tuple[PhoneEntityType, str, float]] = {
    "tollFree": (PhoneEntityType.business, "service", 0.60),
    "toll_free": (PhoneEntityType.business, "service", 0.60),
    "voip": (PhoneEntityType.unknown, "suspicious", 0.50),
    "nonFixedVoip": (PhoneEntityType.unknown, "suspicious", 0.50),
    "fixedVoip": (PhoneEntityType.unknown, "suspicious", 0.50),
    "mobile": (PhoneEntityType.person, "personal", 0.45),
    "landline": (PhoneEntityType.person, "personal", 0.45),
}


class TwilioLookupProvider:
    """Classify a number's line type via Twilio Lookup v2."""

    MANIFEST: ProviderManifest = ProviderManifest(
        name="twilio_lookup",
        provider_type=ProviderType.unknown,
        access_tier=ProviderAccessTier.SIMPLE_AUTH,
        reads="telecom line-type intelligence + carrier via Twilio Lookup v2",
        emits=["EnrichmentResult"],
        requires=["TWILIO_ACCOUNT_SID + TWILIO_AUTH_TOKEN (via the secret store)"],
        self_identity_source="n/a — enrichment only runs for non-owner numbers",
    )

    def __init__(self, secret_store: SecretStore) -> None:
        self._secrets = secret_store
        self._http = PhoneEnrichmentHTTPClient()

    def enrich(
        self, number: str, context_messages: list[str], now: datetime
    ) -> EnrichmentResult | None:
        sid = self._secrets.get("TWILIO_ACCOUNT_SID")
        token = self._secrets.get("TWILIO_AUTH_TOKEN")
        if not (sid and token):
            return None
        url = f"https://lookups.twilio.com/v2/PhoneNumbers/{number}"
        try:
            data = self._http.get_json(
                url, params={"Fields": "line_type_intelligence"}, auth=(sid, token)
            )
        except (httpx.HTTPError, ProviderError) as exc:
            logger.warning("twilio lookup failed", extra=safe_error_fields(exc))
            return None
        lti = data.get("line_type_intelligence") or {}
        line_type = lti.get("type")
        carrier_name = lti.get("carrier_name")
        if not line_type:
            return None
        entity_type, category, confidence = _LINE_TYPE_CLASSIFICATION.get(
            str(line_type), (PhoneEntityType.unknown, "", 0.40)
        )
        evidence = [f"telecom line type: {line_type}"]
        if carrier_name:
            evidence.append(f"carrier: {carrier_name}")
        return EnrichmentResult(
            normalized_number=number,
            entity_type=entity_type,
            category=category,
            display_name=None,
            confidence=confidence,
            evidence=evidence,
            providers_used=["TwilioLookupProvider"],
            carrier=str(carrier_name) if carrier_name else None,
            line_type=_normalize_line_type(str(line_type)),
            provisional=False,
            name_source=None,
            enriched_at=now,
        )


def _normalize_line_type(twilio_type: str) -> str:
    mapping = {
        "tollFree": "toll_free",
        "nonFixedVoip": "voip",
        "fixedVoip": "voip",
        "landline": "fixed_line",
    }
    return mapping.get(twilio_type, twilio_type)
