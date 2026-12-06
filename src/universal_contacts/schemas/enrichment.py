"""Phone-number enrichment vocabulary.

`EnrichmentResult` is the structured output of the phone-enrichment pipeline:
a name, an entity classification, free offline geolocation, and provenance for
any phone number. It is a Tier 1 cross-boundary model — frozen, strict,
extra-forbidden — and is cached forever in PeopleDB keyed on the normalized
E.164 number.

The geolocation fields (`geo_country`, `geo_region`, `carrier`, `timezones`,
`line_type`) are always populated by the free `LocalHeuristicsProvider` when the
number parses — they exist even with zero paid providers configured. The
`provisional` / `name_source` fields record whether a `display_name` is
self-reported (e.g. a WhatsApp pushname) or comes from an authoritative source.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class PhoneEntityType(StrEnum):
    """Coarse classification of who/what owns a phone number."""

    business = "business"
    person = "person"
    spam = "spam"
    unknown = "unknown"


class EnrichmentResult(BaseModel):
    """Structured enrichment for a single phone number (cache-forever)."""

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    normalized_number: str = Field(description="E.164-normalized phone number (cache key).")
    entity_type: PhoneEntityType = Field(description="Coarse classification of the number's owner.")
    category: str = Field(
        default="",
        description="Fine-grained category, e.g. 'healthcare', 'delivery', 'family', 'spam'.",
    )
    display_name: str | None = Field(
        default=None, description="Best resolved name for the number, or None if unknown."
    )
    confidence: float = Field(description="Aggregate confidence in this result, 0.0 to 1.0.")
    evidence: list[str] = Field(
        default_factory=list,
        description="Human-readable evidence strings contributed by all providers.",
    )
    providers_used: list[str] = Field(
        default_factory=list,
        description="Provider class names that returned non-None results (or sentinels).",
    )
    # --- free geolocation signals (always populated when libphonenumber can parse) ---
    geo_country: str | None = Field(
        default=None, description="ISO 3166-1 alpha-2 country code, derived from the country code."
    )
    geo_region: str | None = Field(
        default=None, description="City/state/province from geocoder.description_for_number."
    )
    carrier: str | None = Field(
        default=None,
        description="Carrier name from carrier.name_for_number (strongest for mobile).",
    )
    timezones: list[str] = Field(
        default_factory=list, description="IANA timezones from timezone.time_zones_for_number."
    )
    line_type: str | None = Field(
        default=None,
        description="mobile / fixed_line / voip / toll_free / premium_rate / unknown.",
    )
    # --- provisional/fragment provenance ---
    provisional: bool = Field(
        default=False,
        description="True when display_name is self-reported/unverified (pushname, signature).",
    )
    name_source: str | None = Field(
        default=None,
        description=(
            "Where display_name came from: 'cnam' | 'reverse_lookup' | 'serp' | 'contacts' "
            "| 'whatsapp_business' | 'whatsapp_pushname' | 'message_signature' | None."
        ),
    )
    cached: bool = Field(
        default=False, description="True when this result was served from the cache."
    )
    enriched_at: datetime = Field(description="When this enrichment was computed.")
