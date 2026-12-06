"""Unit + determinism tests for PhoneEnrichmentEngine aggregation."""

from datetime import UTC, datetime

import pytest

from universal_contacts.engine import PeopleEngine
from universal_contacts.enrichment import PhoneEnrichmentEngine
from universal_contacts.schemas.enrichment import EnrichmentResult, PhoneEntityType
from universal_contacts.schemas.providers import ProviderAccessTier, ProviderManifest, ProviderType

NOW = datetime(2026, 6, 14, tzinfo=UTC)
NUM = "+13105550100"  # valid US number


def _people() -> PeopleEngine:
    engine = PeopleEngine(db_path=":memory:", now=NOW)
    engine.initialize()
    return engine


class _StubBase:
    """A fake PhoneEnrichmentProvider returning a fixed result (or None/raise)."""

    MANIFEST = ProviderManifest(
        name="stub_phone_enrichment",
        provider_type=ProviderType.contacts,
        access_tier=ProviderAccessTier.MACOS_FREE_RIDE,
        reads="test phone enrichment",
        emits=["EnrichmentResult"],
        requires=[],
        self_identity_source="test fixture",
    )

    def __init__(self, result: EnrichmentResult | None, *, raises: bool = False) -> None:
        self._result = result
        self._raises = raises
        self.calls = 0

    def enrich(
        self, number: str, context_messages: list[str], now: datetime
    ) -> EnrichmentResult | None:
        self.calls += 1
        if self._raises:
            raise RuntimeError("boom")
        return self._result


def StubProvider(
    class_name: str, result: EnrichmentResult | None, *, raises: bool = False
) -> _StubBase:
    """Build a stub whose ``type(obj).__name__`` is ``class_name``.

    The engine categorizes providers by class name, so each stub must be a
    distinctly-named subclass for the spam short-circuit / geo merge to work.
    """
    cls = type(class_name, (_StubBase,), {})
    return cls(result, raises=raises)


def _phone_identity_count(people: PeopleEngine) -> int:
    conn = people._conn_or_raise()
    row = conn.execute(
        "SELECT COUNT(*) FROM identifiers WHERE identifier_type = 'phone_e164'"
    ).fetchone()
    return int(row[0])


def _res(
    *,
    name: str | None = None,
    entity: PhoneEntityType = PhoneEntityType.unknown,
    confidence: float = 0.0,
    name_source: str | None = None,
    provisional: bool = False,
    provider: str = "StubProvider",
    category: str = "",
    geo: bool = False,
) -> EnrichmentResult:
    return EnrichmentResult(
        normalized_number=NUM,
        entity_type=entity,
        category=category,
        display_name=name,
        confidence=confidence,
        evidence=[f"{provider} evidence"],
        providers_used=[provider],
        geo_country="US" if geo else None,
        geo_region="California" if geo else None,
        carrier="AT&T" if geo else None,
        timezones=["America/Los_Angeles"] if geo else [],
        line_type="mobile" if geo else None,
        provisional=provisional,
        name_source=name_source,
        enriched_at=NOW,
    )


def _engine(people: PeopleEngine, providers: list[object]) -> PhoneEnrichmentEngine:
    return PhoneEnrichmentEngine(
        db=people,
        identity_sink=people,
        providers=providers,
        now=NOW,  # type: ignore[arg-type]
    )


@pytest.mark.unit
def test_cache_hit_skips_all_providers() -> None:
    people = _people()
    people.save_enrichment(
        _res(
            name="Smith Dental",
            entity=PhoneEntityType.business,
            confidence=0.82,
            name_source="cnam",
            provider="CallerNameProvider",
        )
    )
    provider = StubProvider("CallerNameProvider", _res(name="x", confidence=0.9))
    engine = _engine(people, [provider])
    engine.enqueue_enrichment(NUM, [], "imessage")
    assert provider.calls == 0  # served from cache


@pytest.mark.unit
def test_all_providers_run_on_miss_and_aggregate() -> None:
    people = _people()
    p1 = StubProvider(
        "CallerNameProvider",
        _res(
            name="Smith Dental",
            entity=PhoneEntityType.business,
            confidence=0.80,
            name_source="cnam",
            provider="CallerNameProvider",
        ),
    )
    p2 = StubProvider(
        "SerpEnrichmentProvider",
        _res(
            name="Smith Dental",
            entity=PhoneEntityType.business,
            confidence=0.85,
            name_source="serp",
            provider="SerpEnrichmentProvider",
        ),
    )
    engine = _engine(people, [p1, p2])
    engine.enqueue_enrichment(NUM, [], "imessage")
    assert p1.calls == 1 and p2.calls == 1
    cached = people.get_enrichment(NUM, NOW)
    assert cached is not None
    assert set(cached.providers_used) == {"CallerNameProvider", "SerpEnrichmentProvider"}
    # corroborated name → confidence boosted: min(0.85 + 0.05, 0.95) = 0.90
    assert cached.confidence == pytest.approx(0.90)
    assert cached.display_name == "Smith Dental"


@pytest.mark.unit
def test_display_name_priority_cnam_over_serp() -> None:
    people = _people()
    p1 = StubProvider(
        "CallerNameProvider",
        _res(
            name="Smith Dental",
            entity=PhoneEntityType.business,
            confidence=0.80,
            name_source="cnam",
            provider="CallerNameProvider",
        ),
    )
    p2 = StubProvider(
        "SerpEnrichmentProvider",
        _res(
            name="John Smith",
            entity=PhoneEntityType.person,
            confidence=0.65,
            name_source="serp",
            provider="SerpEnrichmentProvider",
        ),
    )
    engine = _engine(people, [p1, p2])
    engine.enqueue_enrichment(NUM, [], "imessage")
    cached = people.get_enrichment(NUM, NOW)
    assert cached is not None
    assert cached.display_name == "Smith Dental"  # cnam priority
    assert cached.confidence == pytest.approx(0.80)  # no corroboration bonus


@pytest.mark.unit
def test_provider_exception_does_not_stop_pipeline() -> None:
    people = _people()
    bad = StubProvider("CallerNameProvider", None, raises=True)
    good = StubProvider(
        "SerpEnrichmentProvider",
        _res(
            name="Acme",
            entity=PhoneEntityType.business,
            confidence=0.85,
            name_source="serp",
            provider="SerpEnrichmentProvider",
        ),
    )
    engine = _engine(people, [bad, good])
    engine.enqueue_enrichment(NUM, [], "imessage")
    cached = people.get_enrichment(NUM, NOW)
    assert cached is not None
    assert cached.display_name == "Acme"
    assert cached.providers_used == ["SerpEnrichmentProvider"]


@pytest.mark.unit
def test_spam_short_circuits_name_lookups() -> None:
    people = _people()
    truecaller = StubProvider(
        "TruecallerProvider",
        _res(
            entity=PhoneEntityType.spam,
            confidence=0.85,
            category="spam",
            provider="TruecallerProvider",
        ),
    )
    telecom = StubProvider(
        "TwilioLookupProvider",
        _res(entity=PhoneEntityType.business, confidence=0.60, provider="TwilioLookupProvider"),
    )
    serp = StubProvider(
        "SerpEnrichmentProvider",
        _res(
            name="Should Not Run",
            confidence=0.85,
            name_source="serp",
            provider="SerpEnrichmentProvider",
        ),
    )
    engine = _engine(people, [truecaller, telecom, serp])
    engine.enqueue_enrichment(NUM, [], "imessage")
    assert serp.calls == 0  # name provider skipped
    assert telecom.calls == 1  # telecom still ran
    cached = people.get_enrichment(NUM, NOW)
    assert cached is not None
    assert cached.entity_type is PhoneEntityType.spam


@pytest.mark.unit
def test_no_signal_caches_unknown_no_emit() -> None:
    people = _people()
    p1 = StubProvider("CallerNameProvider", None)
    engine = _engine(people, [p1])
    engine.enqueue_enrichment(NUM, [], "imessage")
    cached = people.get_enrichment(NUM, NOW)
    assert cached is not None
    assert cached.entity_type is PhoneEntityType.unknown
    assert cached.confidence == 0.0
    assert cached.providers_used == []
    # no IdentitySignal emitted
    assert _phone_identity_count(people) == 0


@pytest.mark.unit
def test_empty_providers_list_no_crash() -> None:
    people = _people()
    engine = _engine(people, [])
    engine.enqueue_enrichment(NUM, [], "imessage")
    cached = people.get_enrichment(NUM, NOW)
    assert cached is not None
    assert cached.entity_type is PhoneEntityType.unknown


@pytest.mark.unit
def test_geo_merged_regardless_of_name() -> None:
    people = _people()
    local = StubProvider(
        "LocalHeuristicsProvider",
        _res(confidence=0.30, provider="LocalHeuristicsProvider", geo=True),
    )
    cnam = StubProvider(
        "CallerNameProvider",
        _res(
            name="Smith Dental",
            entity=PhoneEntityType.business,
            confidence=0.80,
            name_source="cnam",
            provider="CallerNameProvider",
        ),
    )
    engine = _engine(people, [local, cnam])
    engine.enqueue_enrichment(NUM, [], "imessage")
    cached = people.get_enrichment(NUM, NOW)
    assert cached is not None
    assert cached.geo_country == "US"
    assert cached.carrier == "AT&T"
    assert cached.display_name == "Smith Dental"


@pytest.mark.unit
def test_zero_paid_providers_free_tier_produces_fragment(caplog: pytest.LogCaptureFixture) -> None:
    people = _people()
    local = StubProvider(
        "LocalHeuristicsProvider",
        _res(
            name="Nova Skylark",
            entity=PhoneEntityType.person,
            confidence=0.40,
            name_source="whatsapp_pushname",
            provisional=True,
            provider="LocalHeuristicsProvider",
            geo=True,
        ),
    )
    engine = _engine(people, [local])
    with caplog.at_level("WARNING"):
        engine.enqueue_enrichment(NUM, [], "whatsapp")
    cached = people.get_enrichment(NUM, NOW)
    assert cached is not None
    assert cached.display_name == "Nova Skylark"
    assert cached.provisional is True
    assert cached.geo_country == "US"
    # no warning about missing paid providers
    assert not [r for r in caplog.records if "paid" in r.message.lower()]


@pytest.mark.unit
def test_provisional_fragment_upgraded_in_place() -> None:
    people = _people()
    # first pass: provisional pushname fragment
    local = StubProvider(
        "LocalHeuristicsProvider",
        _res(
            name="Nova Skylark",
            entity=PhoneEntityType.person,
            confidence=0.40,
            name_source="whatsapp_pushname",
            provisional=True,
            provider="LocalHeuristicsProvider",
            geo=True,
        ),
    )
    _engine(people, [local]).enqueue_enrichment(NUM, [], "whatsapp")
    first = people.get_enrichment(NUM, NOW)
    assert first is not None and first.provisional is True

    # later: authoritative CNAM name upgrades in place (same number)
    cnam = StubProvider(
        "CallerNameProvider",
        _res(
            name="Jane Doe",
            entity=PhoneEntityType.person,
            confidence=0.72,
            name_source="cnam",
            provider="CallerNameProvider",
        ),
    )
    # force re-enrichment by clearing cache freshness: use a fresh engine, but cache
    # already exists & is fresh, so it would short-circuit. Simulate stale re-run by
    # overwriting via the same path after deleting the cached row.
    people.override_enrichment(NUM, "unknown", "", None, 0.0, NOW)  # reset row name
    people._conn_or_raise().execute(
        "DELETE FROM phone_enrichment WHERE normalized_number = ?", (NUM,)
    )
    _engine(people, [local, cnam]).enqueue_enrichment(NUM, [], "imessage")
    upgraded = people.get_enrichment(NUM, NOW)
    assert upgraded is not None
    assert upgraded.display_name == "Jane Doe"
    assert upgraded.provisional is False
    assert upgraded.name_source == "cnam"
    assert upgraded.normalized_number == NUM


@pytest.mark.unit
def test_determinism_same_input_same_result() -> None:
    people_a = _people()
    people_b = _people()
    providers_a = [
        StubProvider(
            "CallerNameProvider",
            _res(
                name="Acme",
                entity=PhoneEntityType.business,
                confidence=0.80,
                name_source="cnam",
                provider="CallerNameProvider",
            ),
        ),
        StubProvider(
            "LocalHeuristicsProvider",
            _res(confidence=0.30, provider="LocalHeuristicsProvider", geo=True),
        ),
    ]
    providers_b = [
        StubProvider(
            "CallerNameProvider",
            _res(
                name="Acme",
                entity=PhoneEntityType.business,
                confidence=0.80,
                name_source="cnam",
                provider="CallerNameProvider",
            ),
        ),
        StubProvider(
            "LocalHeuristicsProvider",
            _res(confidence=0.30, provider="LocalHeuristicsProvider", geo=True),
        ),
    ]
    _engine(people_a, providers_a).enqueue_enrichment(NUM, [], "imessage")
    _engine(people_b, providers_b).enqueue_enrichment(NUM, [], "imessage")
    a = people_a.get_enrichment(NUM, NOW)
    b = people_b.get_enrichment(NUM, NOW)
    assert a is not None and b is not None
    assert a.model_dump(mode="json") == b.model_dump(mode="json")


@pytest.mark.unit
def test_geolocated_only_number_emits_geo_label() -> None:
    people = _people()
    local = StubProvider(
        "LocalHeuristicsProvider",
        _res(confidence=0.30, provider="LocalHeuristicsProvider", geo=True),
    )
    _engine(people, [local]).enqueue_enrichment(NUM, [], "imessage")
    cached = people.get_enrichment(NUM, NOW)
    assert cached is not None
    assert cached.display_name == f"{NUM} · California · AT&T · mobile"
    assert cached.name_source == "local_heuristics_geo"
    assert cached.provisional is True
    assert cached.geo_country == "US"
    assert cached.confidence >= 0.30
    assert _phone_identity_count(people) == 1


@pytest.mark.unit
def test_incomplete_cached_geolocation_row_is_repaired() -> None:
    people = _people()
    people.save_enrichment(
        _res(confidence=0.30, provider="LocalHeuristicsProvider", geo=True),
    )
    local = StubProvider(
        "LocalHeuristicsProvider",
        _res(confidence=0.30, provider="LocalHeuristicsProvider", geo=True),
    )

    engine = _engine(people, [local])
    assert engine.is_enriched(NUM) is False
    engine.enqueue_enrichment(NUM, [], "people_cli_re_enrich")

    cached = people.get_enrichment(NUM, NOW)
    assert local.calls == 1
    assert cached is not None
    assert cached.display_name == f"{NUM} · California · AT&T · mobile"
    assert cached.name_source == "local_heuristics_geo"
    assert engine.is_enriched(NUM) is True
    assert _phone_identity_count(people) == 1


@pytest.mark.unit
def test_unparseable_number_is_discarded_without_provider_calls() -> None:
    people = _people()
    provider = StubProvider("CallerNameProvider", _res(name="Orvane Dental", confidence=0.9))
    engine = _engine(people, [provider])
    engine.enqueue_enrichment("not-a-phone", [], "imessage")
    assert provider.calls == 0
    assert engine.is_enriched("not-a-phone") is False
    assert _phone_identity_count(people) == 0


@pytest.mark.unit
def test_reemit_identity_uses_cache_and_is_noop_when_uncached() -> None:
    people = _people()
    engine = _engine(people, [])
    engine.reemit_identity(NUM)  # nothing cached → nothing emitted
    assert _phone_identity_count(people) == 0

    people.save_enrichment(
        _res(name="Orvane Dental", confidence=0.82, name_source="cnam", provider="CallerName")
    )
    engine.reemit_identity(NUM)
    assert _phone_identity_count(people) == 1


@pytest.mark.unit
def test_category_prefers_specific_over_suspicious() -> None:
    people = _people()
    suspicious = StubProvider(
        "TruecallerProvider", _res(confidence=0.4, provider="Truecaller", category="suspicious")
    )
    specific = StubProvider(
        "SerpProvider", _res(confidence=0.4, provider="Serp", category="dentist")
    )
    _engine(people, [suspicious, specific]).enqueue_enrichment(NUM, [], "imessage")
    cached = people.get_enrichment(NUM, NOW)
    assert cached is not None
    assert cached.category == "dentist"


@pytest.mark.unit
def test_category_falls_back_to_suspicious_when_only_label() -> None:
    people = _people()
    suspicious = StubProvider(
        "TruecallerProvider", _res(confidence=0.4, provider="Truecaller", category="suspicious")
    )
    _engine(people, [suspicious]).enqueue_enrichment(NUM, [], "imessage")
    cached = people.get_enrichment(NUM, NOW)
    assert cached is not None
    assert cached.category == "suspicious"
