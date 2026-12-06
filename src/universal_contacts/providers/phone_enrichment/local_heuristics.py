"""LocalHeuristicsProvider — the free, always-on enrichment tier.

Performs no network I/O and needs no credentials. For any parseable number it
derives offline geolocation (country, region, carrier, timezones, line type)
from libphonenumber's bundled datasets, then layers on any name it can find from
free signals: a WhatsApp Business profile, a message signature, or a WhatsApp
public pushname. Geolocation alone does not claim a resolved identity name; the
aggregator materializes it as a provisional geo label for coverage/admin.
"""

from __future__ import annotations

import json
import logging
import re
from datetime import datetime

import phonenumbers
from phonenumbers import PhoneNumberType, carrier, geocoder, timezone

from universal_contacts.providers.phone_enrichment._common import BUSINESS_TOKENS
from universal_contacts.schemas.enrichment import EnrichmentResult, PhoneEntityType
from universal_contacts.schemas.phone import normalize_phone_e164
from universal_contacts.schemas.providers import (
    ProviderAccessTier,
    ProviderManifest,
    ProviderType,
)

logger = logging.getLogger("universal_contacts.provider.phone_enrichment.local_heuristics")

#: Sentinel keys recognised in context_messages[0].
_PUSHNAME_KEY = "__whatsapp_pushname__"
_BUSINESS_KEY = "__whatsapp_business__"

#: Geolocation establishes this confidence floor for any parseable number.
_GEO_FLOOR = 0.30

_LINE_TYPE_MAP: dict[int, str] = {
    PhoneNumberType.MOBILE: "mobile",
    PhoneNumberType.FIXED_LINE: "fixed_line",
    PhoneNumberType.FIXED_LINE_OR_MOBILE: "mobile",
    PhoneNumberType.TOLL_FREE: "toll_free",
    PhoneNumberType.PREMIUM_RATE: "premium_rate",
    PhoneNumberType.VOIP: "voip",
    PhoneNumberType.SHARED_COST: "fixed_line",
    PhoneNumberType.PERSONAL_NUMBER: "mobile",
    PhoneNumberType.PAGER: "fixed_line",
    PhoneNumberType.UAN: "fixed_line",
    PhoneNumberType.VOICEMAIL: "voip",
}

#: Trailing signature after an en/em/hyphen dash: "Thanks, - Dr. Smith" / "- Jane Doe"
_DASH_SIGNATURE = re.compile(r"[–—-]\s*([A-Z][A-Za-z0-9.'&\- ]{1,60})\s*$")  # noqa: RUF001 — intentionally matches en/em dashes
#: "Sent from John" / "Regards, Jane Doe" / "Thanks, Bob"
_LEADIN_SIGNATURE = re.compile(
    r"^(?:Sent from|Regards,?|Best,?|Thanks,?|Cheers,?)\s+([A-Z][A-Za-z0-9.'&\- ]{1,60})\s*$"
)
#: "Name | Title | Company"
_PIPE_SIGNATURE = re.compile(r"^([A-Z][A-Za-z0-9.'&\- ]{1,60})\s*\|\s*.+\|\s*.+$")
#: company token like "Acme Inc." / "Foo LLC"
_COMPANY_TOKEN = re.compile(
    r"\b([A-Z][A-Za-z0-9&'\- ]{1,40}?\s(?:Inc\.?|LLC|Ltd\.?|Corp\.?|S\.A\.?|GmbH))",
)


class LocalHeuristicsProvider:
    """Free offline enrichment: geolocation + message heuristics + WhatsApp signals."""

    MANIFEST: ProviderManifest = ProviderManifest(
        name="local_heuristics",
        provider_type=ProviderType.unknown,
        access_tier=ProviderAccessTier.MACOS_FREE_RIDE,
        reads=(
            "phone number geolocation via offline libphonenumber datasets, plus "
            "message-content heuristics and WhatsApp pushname/business metadata"
        ),
        emits=["EnrichmentResult"],
        requires=[],
        self_identity_source="n/a — enrichment only runs for non-owner numbers",
    )

    def __init__(self, default_country: str = "US") -> None:
        self._default_country = default_country

    # ── public protocol method ────────────────────────────────────────────────

    def enrich(
        self,
        number: str,
        context_messages: list[str],
        now: datetime,
    ) -> EnrichmentResult | None:
        """Return geolocation + best free name for ``number``, or None if unparseable."""
        try:
            parsed = phonenumbers.parse(number, self._default_country)
        except phonenumbers.NumberParseException:
            logger.debug("local_heuristics: unparseable number", extra={"number": number})
            return None
        if not phonenumbers.is_possible_number(parsed):
            return None

        # E.164 key via the single canonical normalizer (RZI-014/E029) so the enrichment key
        # equals the people-engine stored key. parsed is still used below for geo/carrier/tz
        # lookups (those phonenumbers uses are not E.164 formatting and are not centralized).
        normalized = normalize_phone_e164(number, default_region=self._default_country)
        if normalized is None:
            return None
        geo_country = phonenumbers.region_code_for_number(parsed)
        geo_region = geocoder.description_for_number(parsed, "en") or None
        carrier_name = carrier.name_for_number(parsed, "en") or None
        tzs = [t for t in timezone.time_zones_for_number(parsed) if t != "Etc/Unknown"]
        line_type = _LINE_TYPE_MAP.get(phonenumbers.number_type(parsed), "unknown")

        evidence: list[str] = []
        geo_bits = [b for b in (geo_region, geo_country) if b]
        geo_desc = ", ".join(geo_bits) if geo_bits else "an unknown location"
        carrier_suffix = f" · {carrier_name}" if carrier_name else ""
        evidence.append(f"geolocates to {geo_desc}{carrier_suffix} · {line_type}")

        entity_type = PhoneEntityType.unknown
        category = ""
        confidence = _GEO_FLOOR
        display_name: str | None = None
        name_source: str | None = None
        provisional = False

        # Number-type classification (no name).
        if line_type in ("toll_free", "premium_rate"):
            entity_type = PhoneEntityType.business
            category = "service"
            confidence = max(confidence, 0.60)
            evidence.append(f"{line_type} line type indicates a business")
        elif line_type == "voip":
            category = "suspicious"
            confidence = max(confidence, 0.50)
            evidence.append("VoIP line type (suspicious signal)")

        # Name resolution, in precedence order: business > signature > pushname.
        name_hit = self._resolve_name(context_messages)
        if name_hit is not None:
            display_name = name_hit.name
            name_source = name_hit.source
            provisional = name_hit.provisional
            confidence = max(confidence, name_hit.confidence)
            if name_hit.entity_type is not PhoneEntityType.unknown:
                entity_type = name_hit.entity_type
            if name_hit.category:
                category = name_hit.category
            evidence.extend(name_hit.evidence)

        return EnrichmentResult(
            normalized_number=normalized,
            entity_type=entity_type,
            category=category,
            display_name=display_name,
            confidence=round(confidence, 4),
            evidence=evidence,
            providers_used=["LocalHeuristicsProvider"],
            geo_country=geo_country,
            geo_region=geo_region,
            carrier=carrier_name,
            timezones=tzs,
            line_type=line_type,
            provisional=provisional,
            name_source=name_source,
            enriched_at=now,
        )

    # ── name resolution helpers ───────────────────────────────────────────────

    def _resolve_name(self, context_messages: list[str]) -> _NameHit | None:
        business = self._parse_business(context_messages)
        if business is not None:
            return business
        signature = self._parse_signature(context_messages)
        if signature is not None:
            return signature
        return self._parse_pushname(context_messages)

    @staticmethod
    def _first_entry_json(context_messages: list[str]) -> dict[str, object] | None:
        if not context_messages:
            return None
        first = context_messages[0].strip()
        if not first.startswith("{"):
            return None
        try:
            data = json.loads(first)
        except (ValueError, TypeError):
            return None
        return data if isinstance(data, dict) else None

    def _parse_business(self, context_messages: list[str]) -> _NameHit | None:
        data = self._first_entry_json(context_messages)
        if data is None or not data.get(_BUSINESS_KEY):
            return None
        name = str(data.get("name") or "").strip()
        if not name:
            return None
        raw_category = str(data.get("category") or "").strip()
        website = str(data.get("website") or "").strip()
        if raw_category and website:
            confidence = 0.80
        elif raw_category or website:
            confidence = 0.70
        else:
            confidence = 0.60
        return _NameHit(
            name=name,
            source="whatsapp_business",
            provisional=False,
            confidence=confidence,
            entity_type=PhoneEntityType.business,
            category=raw_category.lower(),
            evidence=[f"WhatsApp Business profile: {name}"],
        )

    def _parse_pushname(self, context_messages: list[str]) -> _NameHit | None:
        data = self._first_entry_json(context_messages)
        if data is None or _PUSHNAME_KEY not in data:
            return None
        raw = str(data.get(_PUSHNAME_KEY) or "").strip()
        name = raw.lstrip("~").strip()
        if not name:
            return None
        entity = (
            PhoneEntityType.business if BUSINESS_TOKENS.search(name) else PhoneEntityType.person
        )
        return _NameHit(
            name=name,
            source="whatsapp_pushname",
            provisional=True,
            confidence=0.40,
            entity_type=entity,
            category="" if entity is PhoneEntityType.business else "personal",
            evidence=[f"WhatsApp pushname: {name} (self-reported)"],
        )

    def _parse_signature(self, context_messages: list[str]) -> _NameHit | None:
        # Skip a structured metadata entry at index 0 if present.
        texts = list(context_messages)
        if texts and texts[0].strip().startswith("{"):
            texts = texts[1:]
        for text in reversed(texts):  # most recent message first
            for raw_line in reversed(text.splitlines()):
                line = raw_line.strip()
                if not line:
                    continue
                name = self._match_signature_line(line)
                if name:
                    entity = (
                        PhoneEntityType.business
                        if BUSINESS_TOKENS.search(name)
                        else PhoneEntityType.person
                    )
                    return _NameHit(
                        name=name,
                        source="message_signature",
                        provisional=True,
                        confidence=0.55,
                        entity_type=entity,
                        category="" if entity is PhoneEntityType.business else "personal",
                        evidence=["signature extracted from message"],
                    )
        return None

    @staticmethod
    def _match_signature_line(line: str) -> str | None:
        for pattern in (_LEADIN_SIGNATURE, _PIPE_SIGNATURE, _DASH_SIGNATURE):
            m = pattern.search(line)
            if m:
                return m.group(1).strip()
        m = _COMPANY_TOKEN.search(line)
        if m:
            return m.group(1).strip()
        return None


class _NameHit:
    """Internal value object for a resolved name candidate."""

    __slots__ = (
        "category",
        "confidence",
        "entity_type",
        "evidence",
        "name",
        "provisional",
        "source",
    )

    def __init__(
        self,
        *,
        name: str,
        source: str,
        provisional: bool,
        confidence: float,
        entity_type: PhoneEntityType,
        category: str,
        evidence: list[str],
    ) -> None:
        self.name = name
        self.source = source
        self.provisional = provisional
        self.confidence = confidence
        self.entity_type = entity_type
        self.category = category
        self.evidence = evidence
