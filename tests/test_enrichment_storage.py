"""Tests for the phone_enrichment cache table and PeopleEngine cache methods."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from click.testing import CliRunner

from universal_contacts.cli import cli
from universal_contacts.engine import PeopleEngine
from universal_contacts.schemas.enrichment import EnrichmentResult, PhoneEntityType
from universal_contacts.schemas.evidence import IdentitySignal
from universal_contacts.schemas.identity import IdentifierType, IdentityName, RawIdentifier

NOW = datetime(2026, 6, 14, tzinfo=UTC)


def _engine() -> PeopleEngine:
    engine = PeopleEngine(db_path=":memory:", now=NOW)
    engine.initialize()
    return engine


def _result(number: str = "+15555550100", **overrides: object) -> EnrichmentResult:
    base: dict[str, object] = {
        "normalized_number": number,
        "entity_type": PhoneEntityType.business,
        "category": "healthcare",
        "display_name": "Smith Dental",
        "confidence": 0.82,
        "evidence": ["cnam returned Smith Dental"],
        "providers_used": ["CallerNameProvider"],
        "geo_country": "US",
        "geo_region": "California",
        "carrier": "AT&T",
        "timezones": ["America/Los_Angeles"],
        "line_type": "fixed_line",
        "provisional": False,
        "name_source": "cnam",
        "enriched_at": NOW,
    }
    base.update(overrides)
    return EnrichmentResult(**base)  # type: ignore[arg-type]


def _phone_signal(number: str, display_name: str | None = None) -> IdentitySignal:
    return IdentitySignal(
        identifiers=[
            RawIdentifier(
                identifier_type=IdentifierType.phone_e164,
                value=number,
                source="test",
                observed_at=NOW,
            )
        ],
        co_occurrence_context="test phone identity",
        display_name=(
            IdentityName(value=display_name, source="test", confidence=0.8)
            if display_name
            else None
        ),
        source="test",
        observed_at=NOW,
    )


@pytest.mark.unit
def test_migration_creates_table() -> None:
    engine = _engine()
    conn = engine._conn_or_raise()
    cols = {row[1] for row in conn.execute("PRAGMA table_info(phone_enrichment)").fetchall()}
    expected = {
        "normalized_number",
        "entity_type",
        "category",
        "display_name",
        "confidence",
        "evidence_json",
        "providers_used_json",
        "geo_country",
        "geo_region",
        "carrier",
        "timezones_json",
        "line_type",
        "provisional",
        "name_source",
        "enriched_at",
        "stale",
    }
    assert expected <= cols


@pytest.mark.unit
def test_migration_idempotent() -> None:
    engine = PeopleEngine(db_path=":memory:", now=NOW)
    engine.initialize()
    engine.initialize()  # second migrate must not raise
    conn = engine._conn_or_raise()
    cols = {row[1] for row in conn.execute("PRAGMA table_info(phone_enrichment)").fetchall()}
    assert "normalized_number" in cols


@pytest.mark.unit
def test_save_and_get_roundtrip() -> None:
    engine = _engine()
    engine.save_enrichment(_result())
    got = engine.get_enrichment("+15555550100", NOW)
    assert got is not None
    assert got.display_name == "Smith Dental"
    assert got.entity_type is PhoneEntityType.business
    assert got.providers_used == ["CallerNameProvider"]
    assert got.timezones == ["America/Los_Angeles"]
    assert got.cached is True


@pytest.mark.unit
def test_get_miss_returns_none() -> None:
    engine = _engine()
    assert engine.get_enrichment("+15555559999", NOW) is None


@pytest.mark.unit
def test_stale_detection_marks_and_returns_cached() -> None:
    engine = _engine()
    old = NOW - timedelta(days=200)
    engine.save_enrichment(_result(enriched_at=old))
    got = engine.get_enrichment("+15555550100", NOW)
    assert got is not None
    assert got.cached is True
    conn = engine._conn_or_raise()
    stale = conn.execute(
        "SELECT stale FROM phone_enrichment WHERE normalized_number = ?", ("+15555550100",)
    ).fetchone()[0]
    assert stale == 1


@pytest.mark.unit
def test_fresh_record_not_marked_stale() -> None:
    engine = _engine()
    engine.save_enrichment(_result(enriched_at=NOW - timedelta(days=10)))
    engine.get_enrichment("+15555550100", NOW)
    conn = engine._conn_or_raise()
    stale = conn.execute(
        "SELECT stale FROM phone_enrichment WHERE normalized_number = ?", ("+15555550100",)
    ).fetchone()[0]
    assert stale == 0


@pytest.mark.unit
def test_override_sets_manual_sentinels() -> None:
    engine = _engine()
    engine.save_enrichment(_result(display_name=None, entity_type=PhoneEntityType.unknown))
    engine.override_enrichment(
        "+15555550100", "business", "healthcare", "Dr. Smith Orthodontics", 1.0, NOW
    )
    got = engine.get_enrichment("+15555550100", NOW)
    assert got is not None
    assert got.display_name == "Dr. Smith Orthodontics"
    assert got.entity_type is PhoneEntityType.business
    assert got.providers_used == ["manual_override"]
    assert got.name_source == "manual"
    # geolocation preserved from the prior record
    assert got.geo_country == "US"


@pytest.mark.unit
def test_get_unenriched_numbers_excludes_cached_and_non_phone() -> None:
    engine = _engine()
    engine.assert_identities(
        [
            IdentitySignal(
                identifiers=[
                    RawIdentifier(
                        identifier_type=IdentifierType.phone_e164,
                        value="+15555550100",
                        source="imessage",
                        observed_at=NOW,
                    )
                ],
                co_occurrence_context="texted owner",
                source="imessage",
                observed_at=NOW,
            ),
            IdentitySignal(
                identifiers=[
                    RawIdentifier(
                        identifier_type=IdentifierType.phone_e164,
                        value="+15555550200",
                        source="imessage",
                        observed_at=NOW,
                    )
                ],
                co_occurrence_context="texted owner",
                source="imessage",
                observed_at=NOW,
            ),
            IdentitySignal(
                identifiers=[
                    RawIdentifier(
                        identifier_type=IdentifierType.email,
                        value="bob@example.org",
                        source="gmail",
                        observed_at=NOW,
                    )
                ],
                co_occurrence_context="emailed owner",
                source="gmail",
                observed_at=NOW,
            ),
        ]
    )
    # cache one of the two phone numbers
    engine.save_enrichment(_result(number="+15555550100"))
    unenriched = engine.get_unenriched_numbers(limit=10)
    assert "+15555550200" in unenriched
    assert "+15555550100" not in unenriched  # already cached
    assert "bob@example.org" not in unenriched  # not a phone


@pytest.mark.unit
def test_list_and_stats() -> None:
    engine = _engine()
    engine.save_enrichment(_result(number="+15555550100"))
    engine.save_enrichment(
        _result(
            number="+15555550200",
            entity_type=PhoneEntityType.person,
            display_name="Jane Doe",
            confidence=0.70,
            name_source="reverse_lookup",
            providers_used=["ReversePhoneLookupProvider"],
        )
    )
    persons = engine.list_enrichments(filter_kind="person")
    assert len(persons) == 1
    assert persons[0].display_name == "Jane Doe"

    stats = engine.enrichment_stats()
    assert stats["total_cached"] == 2
    assert stats["entity_type_breakdown"]["business"] == 1
    assert stats["entity_type_breakdown"]["person"] == 1
    assert stats["provider_coverage"]["CallerNameProvider"] == 1


@pytest.mark.unit
def test_identity_coverage_classifies_label_statuses() -> None:
    engine = _engine()
    engine.assert_identities([_phone_signal("+15555550101", "Known Person")])
    engine.assert_identities([_phone_signal("+15555550102")])
    engine.save_enrichment(
        _result(
            number="+15555550102",
            display_name="+15555550102 · California · mobile",
            confidence=0.35,
            providers_used=["LocalHeuristicsProvider"],
            provisional=True,
            name_source="local_heuristics_geo",
            line_type="mobile",
        )
    )
    engine.assert_identities([_phone_signal("+15555550103")])
    engine.assert_identities([_phone_signal("+15555550104")])
    engine.save_enrichment(
        _result(
            number="+15555550104",
            display_name="Maybe Sam",
            confidence=0.45,
            providers_used=["WhatsAppPushNameProvider"],
            provisional=True,
            name_source="whatsapp_pushname",
        )
    )

    report = engine.identity_coverage(worklist_limit=10)

    assert report["counts"]["resolved"] == 1
    assert report["counts"]["geo_only"] == 1
    assert report["counts"]["name_poor"] == 1
    assert report["counts"]["degraded"] == 1
    assert report["counts"]["failed"] == 0
    assert report["provenance"]["people.preferred_name"] == 1
    assert report["provenance"]["local_heuristics_geo"] == 1
    assert report["residuals"]["phone_nodes_total"] == 4
    assert report["residuals"]["phone_nodes_missing_geo_label"] == 2
    assert report["residuals"]["malformed_phone_identifier_count"] == 0
    assert report["residuals"]["phone_identifier_alias_count"] == 0
    assert report["pending_merge_candidates"] == 0
    assert report["vetoed_pairs"] == 0
    assert report["unresolved_identifiers"] == 1
    assert report["held_opaque_identities"] == 0
    assert report["cross_provider_split_suspicions"] == 0
    assert report["identity_review"]["status"] == "action_required"
    assert {row["status"] for row in report["worklist"]} == {
        "geo_only",
        "name_poor",
        "degraded",
    }


@pytest.mark.unit
def test_identity_coverage_separates_malformed_phone_residuals() -> None:
    engine = _engine()
    engine.assert_identities([_phone_signal("+14155550106")])
    engine.assert_identities([_phone_signal("+100000000")])
    engine.save_enrichment(
        _result(
            number="+14155550106",
            display_name="+14155550106 · California · mobile",
            providers_used=["LocalHeuristicsProvider"],
            provisional=True,
            name_source="local_heuristics_geo",
            line_type="mobile",
        )
    )

    report = engine.identity_coverage(worklist_limit=10)

    assert report["residuals"]["phone_nodes_total"] == 1
    assert report["residuals"]["phone_nodes_missing_geo_label"] == 0
    assert report["residuals"]["malformed_phone_identifier_count"] == 1


@pytest.mark.unit
def test_coverage_cli_reads_live_db(tmp_path: Path) -> None:
    db_path = tmp_path / "people.db"
    engine = PeopleEngine(db_path=str(db_path), now=NOW)
    engine.initialize()
    engine.assert_identities([_phone_signal("+15555550105")])

    result = CliRunner().invoke(cli, ["--db", str(db_path), "coverage", "--json"])

    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["total"] == 1
    assert payload["counts"]["name_poor"] == 1
    assert payload["residuals"]["phone_nodes_missing_geo_label"] == 1
    assert payload["pending_merge_candidates"] == 0
    assert payload["identity_review"]["unresolved_identifiers"] == 1
    assert "worklist" not in payload


@pytest.mark.unit
def test_coverage_cli_text_is_bilingual(tmp_path: Path) -> None:
    db_path = tmp_path / "people.db"
    engine = PeopleEngine(db_path=str(db_path), now=NOW)
    engine.initialize()
    engine.assert_identities([_phone_signal("+15555550105")])

    result = CliRunner().invoke(cli, ["--db", str(db_path), "coverage"])

    assert result.exit_code == 0, result.output
    assert "identity coverage / cobertura de identidad" in result.output
    assert "name-poor / sin nombre" in result.output
    assert "named ratio / ratio con nombre" in result.output
    assert "identity review / revisión de identidad" in result.output
    assert "pending merge candidates / fusiones pendientes" in result.output
    assert "identity residuals / residuales de identidad" in result.output
