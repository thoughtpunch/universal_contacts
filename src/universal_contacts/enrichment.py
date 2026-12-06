"""PhoneEnrichmentEngine — exhaustive first-encounter phone enrichment.

Lives inside universal-contacts because phone enrichment IS identity resolution: it
produces IdentitySignals that PeopleEngine consumes. On the first encounter of an
unknown number ALL configured providers run and their results are aggregated into
the richest possible EnrichmentResult, cached forever. Every later encounter is a
pure cache hit. Implements the PhoneEnrichmentSink protocol so chat/contacts
providers can submit numbers without importing universal-contacts.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta

from universal_contacts.storage import ENRICHMENT_STALE_DAYS
from universal_contacts.schemas.enrichment import EnrichmentResult, PhoneEntityType
from universal_contacts.schemas.evidence import IdentitySignal
from universal_contacts.schemas.identity import IdentifierType, IdentityName, IdentityNameKind, RawIdentifier
from universal_contacts.schemas.observability import log_boundary
from universal_contacts.schemas.phone import normalize_phone_e164
from universal_contacts.schemas.protocols import IdentitySink, PhoneEnrichmentProvider, PhoneEnrichmentStore

logger = logging.getLogger("universal_contacts.enrichment")

#: Providers that always run, even after a confirmed-spam short-circuit.
_ALWAYS_RUN = frozenset(
    {
        "LocalHeuristicsProvider",
        "TwilioLookupProvider",
        "WhatsAppPushNameProvider",
        "GroupMemberNameProvider",
    }
)
#: The crowd-reputation provider whose spam verdict triggers the short-circuit.
_SPAM_DETECTOR = "TruecallerProvider"

#: display_name precedence by name_source (lower = higher priority).
_NAME_SOURCE_PRIORITY: dict[str, int] = {
    "manual": -1,
    "cnam": 0,
    "reverse_lookup": 1,
    "serp": 2,
    "truecaller": 3,
    "contacts": 3,
    "whatsapp_business": 4,
    "message_signature": 5,
    "whatsapp_group_member": 6,
    "whatsapp_pushname": 7,
    "local_heuristics_geo": 90,
}

_SPAM_CONFIDENCE = 0.80
_GEO_NAME_SOURCE = "local_heuristics_geo"


@dataclass(frozen=True)
class _Geo:
    """Geolocation fields merged from the free LocalHeuristicsProvider result."""

    geo_country: str | None
    geo_region: str | None
    carrier: str | None
    timezones: list[str]
    line_type: str | None


class PhoneEnrichmentEngine:
    """Aggregates all providers' signal for a number and caches the result forever."""

    def __init__(
        self,
        db: PhoneEnrichmentStore,
        identity_sink: IdentitySink,
        providers: list[PhoneEnrichmentProvider],
        now: datetime,
    ) -> None:
        self._db = db
        self._identity_sink = identity_sink
        self._providers = providers
        self._now = now

    # ── PhoneEnrichmentSink protocol ──────────────────────────────────────────

    @log_boundary
    def enqueue_enrichment(self, number: str, context_messages: list[str], source: str) -> None:
        """Normalize, cache-check, run all providers, aggregate, cache, emit."""
        normalized = self._normalize(number)
        if normalized is None:
            logger.info(
                "phone_enrichment: discarding unparseable number",
                extra={"source": source},
            )
            return

        cached = self._db.get_enrichment(normalized, self._now)
        if cached is not None and not self._is_stale(cached):
            if self._is_complete_cached_result(cached):
                self._emit_identity(cached)
                return
            logger.info(
                "phone_enrichment: repairing incomplete cached result",
                extra={"source": source},
            )

        result = self._run_providers(normalized, context_messages)
        self._db.save_enrichment(result)
        self._emit_identity(result)

    def is_enriched(self, number: str) -> bool:
        """Return True if ``number`` has a non-stale cache entry."""
        normalized = self._normalize(number)
        if normalized is None:
            return False
        cached = self._db.get_enrichment(normalized, self._now)
        return (
            cached is not None
            and not self._is_stale(cached)
            and self._is_complete_cached_result(cached)
        )

    def reemit_identity(self, number: str) -> None:
        """Re-emit an IdentitySignal from the cached result (e.g. after an override)."""
        normalized = self._normalize(number) or number
        cached = self._db.get_enrichment(normalized, self._now)
        if cached is not None:
            self._emit_identity(cached)

    # ── normalization / staleness ─────────────────────────────────────────────

    @staticmethod
    def _normalize(number: str) -> str | None:
        # Single canonical E.164 normalizer (RZI-014/E029) so the enrichment cache key equals
        # the people-engine stored key for the same number.
        return normalize_phone_e164(number)

    def _is_stale(self, result: EnrichmentResult) -> bool:
        return self._now - result.enriched_at > timedelta(days=ENRICHMENT_STALE_DAYS)

    @staticmethod
    def _is_complete_cached_result(result: EnrichmentResult) -> bool:
        """Return True when a cached result already has the identity label contract.

        Older pre-accretion cache rows may contain only geolocation fields with no
        persisted label. Those rows must flow through aggregation again so the
        cache itself carries the geo-label provenance used by coverage/admin.
        """
        if result.display_name and result.display_name.strip():
            return True
        return "manual_override" in result.providers_used

    # ── provider execution + aggregation ──────────────────────────────────────

    def _run_providers(self, number: str, context_messages: list[str]) -> EnrichmentResult:
        collected: list[EnrichmentResult] = []
        spam_confirmed = False
        for provider in self._ordered_providers():
            cls = type(provider).__name__
            skippable = cls not in _ALWAYS_RUN and cls != _SPAM_DETECTOR
            if spam_confirmed and skippable:
                logger.info(
                    "phone_enrichment: skipping name provider after spam",
                    extra={"provider": cls, "number": number},
                )
                continue
            try:
                result = provider.enrich(number, context_messages, self._now)
            except Exception as exc:
                logger.warning(
                    "phone_enrichment: provider raised; continuing",
                    extra={"provider": cls, "error": str(exc)},
                )
                continue
            if result is None:
                continue
            collected.append(result)
            if (
                cls == _SPAM_DETECTOR
                and result.entity_type is PhoneEntityType.spam
                and result.confidence >= _SPAM_CONFIDENCE
            ):
                spam_confirmed = True
        return self._aggregate(number, collected, spam_confirmed)

    def _ordered_providers(self) -> list[PhoneEnrichmentProvider]:
        """Run always-run + spam detector first, then skippable name providers.

        Putting the spam detector before name providers is what makes the
        confirmed-spam short-circuit actually skip the (expensive) name lookups.
        """
        early: list[PhoneEnrichmentProvider] = []
        late: list[PhoneEnrichmentProvider] = []
        for provider in self._providers:
            cls = type(provider).__name__
            if cls in _ALWAYS_RUN or cls == _SPAM_DETECTOR:
                early.append(provider)
            else:
                late.append(provider)
        return early + late

    def _aggregate(
        self, number: str, results: list[EnrichmentResult], spam_confirmed: bool
    ) -> EnrichmentResult:
        if not results:
            return EnrichmentResult(
                normalized_number=number,
                entity_type=PhoneEntityType.unknown,
                confidence=0.0,
                providers_used=[],
                enriched_at=self._now,
            )

        display_name, name_source, provisional = self._pick_name(results)
        entity_type = self._vote_entity_type(results, spam_confirmed)
        confidence = self._aggregate_confidence(results, display_name, entity_type)
        category = self._pick_category(results, entity_type)
        evidence = [e for r in results for e in r.evidence]
        providers_used = [name for r in results for name in r.providers_used]
        geo = self._geo_fields(results)
        if display_name is None:
            display_name = self._geo_label(number, geo)
            if display_name is not None:
                name_source = _GEO_NAME_SOURCE
                provisional = True

        return EnrichmentResult(
            normalized_number=number,
            entity_type=entity_type,
            category=category,
            display_name=display_name,
            confidence=round(confidence, 4),
            evidence=evidence,
            providers_used=providers_used,
            geo_country=geo.geo_country,
            geo_region=geo.geo_region,
            carrier=geo.carrier,
            timezones=geo.timezones,
            line_type=geo.line_type,
            provisional=provisional,
            name_source=name_source,
            enriched_at=self._now,
        )

    @staticmethod
    def _pick_name(results: list[EnrichmentResult]) -> tuple[str | None, str | None, bool]:
        named = [r for r in results if r.display_name and r.display_name.strip()]
        if not named:
            return (None, None, False)
        winner = min(
            named,
            key=lambda r: (
                _NAME_SOURCE_PRIORITY.get(r.name_source or "", 99),
                -r.confidence,
            ),
        )
        return (
            winner.display_name.strip() if winner.display_name else None,
            winner.name_source,
            winner.provisional,
        )

    @staticmethod
    def _vote_entity_type(results: list[EnrichmentResult], spam_confirmed: bool) -> PhoneEntityType:
        if spam_confirmed:
            return PhoneEntityType.spam
        votes: dict[PhoneEntityType, float] = {}
        for r in results:
            if r.entity_type is PhoneEntityType.unknown:
                continue
            votes[r.entity_type] = votes.get(r.entity_type, 0.0) + 1.0
        if not votes:
            return PhoneEntityType.unknown
        top = max(votes.values())
        tied = [et for et, count in votes.items() if count == top]
        if len(tied) == 1:
            return tied[0]
        # tie → highest-confidence provider among the tied types
        best = max(
            (r for r in results if r.entity_type in tied),
            key=lambda r: r.confidence,
        )
        return best.entity_type

    @staticmethod
    def _aggregate_confidence(
        results: list[EnrichmentResult],
        display_name: str | None,
        entity_type: PhoneEntityType,
    ) -> float:
        scores = [r.confidence for r in results]
        base = max(scores) if scores else 0.0
        if display_name:
            corroborating = sum(
                1
                for r in results
                if r.display_name and r.display_name.lower() == display_name.lower()
            )
        elif entity_type is not PhoneEntityType.unknown:
            corroborating = sum(1 for r in results if r.entity_type is entity_type)
        else:
            corroborating = 1
        return min(base + 0.05 * (corroborating - 1), 0.95)

    @staticmethod
    def _pick_category(results: list[EnrichmentResult], entity_type: PhoneEntityType) -> str:
        if entity_type is PhoneEntityType.spam:
            return "spam"
        for r in results:
            if r.category and r.category != "suspicious":
                return r.category
        for r in results:
            if r.category:
                return r.category
        return ""

    @staticmethod
    def _geo_fields(results: list[EnrichmentResult]) -> _Geo:
        for r in results:
            if "LocalHeuristicsProvider" in r.providers_used:
                return _Geo(
                    geo_country=r.geo_country,
                    geo_region=r.geo_region,
                    carrier=r.carrier,
                    timezones=r.timezones,
                    line_type=r.line_type,
                )
        # No local heuristics result — salvage any geo/line/carrier signal present.
        country: str | None = None
        region: str | None = None
        carrier: str | None = None
        line_type: str | None = None
        timezones: list[str] = []
        for r in results:
            country = country or r.geo_country
            region = region or r.geo_region
            carrier = carrier or r.carrier
            line_type = line_type or r.line_type
            timezones = timezones or r.timezones
        return _Geo(country, region, carrier, timezones, line_type)

    @staticmethod
    def _geo_label(number: str, geo: _Geo) -> str | None:
        parts = [number]
        location = geo.geo_region or geo.geo_country
        if location:
            parts.append(location)
        if geo.carrier:
            parts.append(geo.carrier)
        if geo.line_type:
            parts.append(geo.line_type)
        if len(parts) == 1:
            return None
        return " · ".join(parts)

    # ── identity emission ─────────────────────────────────────────────────────

    def _emit_identity(self, result: EnrichmentResult) -> None:
        """Emit an IdentitySignal with the best available name or geo label."""
        if not result.display_name or not result.display_name.strip():
            return
        if result.name_source == _GEO_NAME_SOURCE:
            kind = IdentityNameKind.geo_label
            context = "phone enrichment geo label"
        elif result.provisional:
            kind = IdentityNameKind.candidate
            context = f"phone enrichment provisional label ({result.name_source})"
        else:
            kind = IdentityNameKind.display_name
            context = "phone enrichment resolved label"
        signal = IdentitySignal(
            identifiers=[
                RawIdentifier(
                    identifier_type=IdentifierType.phone_e164,
                    value=result.normalized_number,
                    source="phone_enrichment",
                    observed_at=result.enriched_at,
                )
            ],
            co_occurrence_context=context,
            display_name=IdentityName(
                value=result.display_name.strip(),
                source=result.name_source or "phone_enrichment",
                confidence=result.confidence,
                kind=kind,
            ),
            source="phone_enrichment",
            observed_at=result.enriched_at,
            is_self=False,
        )
        self._identity_sink.assert_identities([signal])
