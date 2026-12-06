"""Behavioural coverage for ``storage.py`` report, repair and review-surface paths.

Identity coverage, phone renormalization, title-pollution repair, directory activation stamps,
family suggestions and the idempotency/collision readers — against an in-memory store with
synthetic people (invented names, ``*.example`` domains, ``+1555-01xx`` numbers) only.
"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime

import pytest

from universal_contacts import storage
from universal_contacts.engine import PeopleEngine
from universal_contacts.schemas.enrichment import EnrichmentResult, PhoneEntityType

pytestmark = pytest.mark.unit

NOW = datetime(2026, 8, 26, 12, 0, 0, tzinfo=UTC)
NOW_S = NOW.isoformat()
JULY_S = datetime(2026, 7, 1, tzinfo=UTC).isoformat()

A = "00000000-0000-4000-8000-0000000000a1"
B = "00000000-0000-4000-8000-0000000000b2"
C = "00000000-0000-4000-8000-0000000000c3"
D = "00000000-0000-4000-8000-0000000000d4"


def _conn() -> sqlite3.Connection:
    engine = PeopleEngine(db_path=":memory:", now=NOW)
    engine.initialize()
    return engine._conn_or_raise()


def _raw_identifier(
    conn: sqlite3.Connection, cid: str, itype: str, value: str, norm: str, source: str = "test"
) -> None:
    """Pre-canonical rows as an older normalizer stored them (legacy-state fixture)."""
    conn.execute(
        "INSERT INTO identifiers (canonical_id, identifier_type, value, normalized_value, "
        "source, observed_at) VALUES (?, ?, ?, ?, ?, ?)",
        (cid, itype, value, norm, source, NOW_S),
    )


def _enrichment(number: str, **overrides: object) -> EnrichmentResult:
    base: dict[str, object] = {
        "normalized_number": number,
        "entity_type": PhoneEntityType.person,
        "category": "personal",
        "display_name": "Orlantha Brevik",
        "confidence": 0.9,
        "evidence": [],
        "providers_used": [],
        "geo_country": "US",
        "geo_region": None,
        "carrier": None,
        "timezones": [],
        "line_type": "mobile",
        "provisional": False,
        "name_source": "cnam",
        "enriched_at": NOW,
    }
    base.update(overrides)
    return EnrichmentResult(**base)  # type: ignore[arg-type]


# ── identity coverage ─────────────────────────────────────────────────────────


def test_identity_coverage_classifies_enriched_and_bare_people() -> None:
    conn = _conn()
    storage.create_person(conn, A, "+15550100101", NOW_S)
    storage.insert_identifier(conn, A, "phone_e164", "+15550100101", "+15550100101", "t", NOW_S)
    storage.save_enrichment(conn, _enrichment("+15550100101"))
    storage.create_person(conn, B, "+15550100102", NOW_S)
    storage.insert_identifier(conn, B, "phone_e164", "+15550100102", "+15550100102", "t", NOW_S)
    storage.save_enrichment(conn, _enrichment("+15550100102"))
    conn.execute("UPDATE phone_enrichment SET stale = 1 WHERE normalized_number = '+15550100102'")
    storage.create_person(conn, C, "+15550100103", NOW_S)
    storage.insert_identifier(conn, C, "phone_e164", "+15550100103", "+15550100103", "t", NOW_S)
    storage.save_enrichment(conn, _enrichment("+15550100103", name_source="inferred-from-greeting"))
    storage.create_person(conn, D, " ", NOW_S)  # no identifiers, blank name

    report = storage.identity_coverage(conn)
    assert report["counts"]["resolved"] == 2
    assert report["counts"]["stale"] == 1
    assert report["counts"]["name_poor"] == 1
    assert report["residuals"]["greeting_name_candidate_count"] == 1
    assert report["provenance"] == {"cnam": 2, "inferred-from-greeting": 1}


def test_identity_coverage_counts_phone_aliases_and_cross_provider_splits() -> None:
    conn = _conn()
    storage.create_person(conn, A, "Orlantha Brevik", NOW_S)
    _raw_identifier(conn, A, "phone_e164", "15550100111", "15550100111", source="apple_contacts")
    storage.create_person(conn, B, "Orlantha Brevik", NOW_S)
    storage.insert_identifier(
        conn, B, "email", "ob@quill.example", "ob@quill.example", "gmail", NOW_S
    )
    storage.insert_merge_candidate(conn, "mc-1", A, B, 0.8, {"normalized_name": "x"}, NOW_S)
    # Same provider on both sides: not a cross-provider split.
    storage.create_person(conn, C, "Orlantha Brevik", NOW_S)
    storage.insert_identifier(
        conn, C, "email", "o.b@quill.example", "o.b@quill.example", "gmail", NOW_S
    )
    storage.insert_merge_candidate(conn, "mc-2", B, C, 0.8, {"normalized_name": "x"}, NOW_S)

    report = storage.identity_coverage(conn)
    assert report["residuals"]["phone_identifier_alias_count"] == 1
    assert report["identity_review"]["cross_provider_split_suspicions"] == 1
    assert report["identity_review"]["status"] == "action_required"


@pytest.mark.parametrize(
    ("raw", "expected"), [(None, []), ("", []), ('{"a": 1}', []), ('["x", 2]', ["x", "2"])]
)
def test_json_string_lists_tolerate_absent_and_non_list_payloads(
    raw: str | None, expected: list[str]
) -> None:
    assert storage._json_str_list(raw) == expected


# ── phone renormalization ─────────────────────────────────────────────────────


def test_renormalize_dry_run_reports_without_writing() -> None:
    conn = _conn()
    storage.create_person(conn, A, "Orlantha Brevik", NOW_S)
    storage.create_person(conn, B, "Teodor Quill", NOW_S)
    _raw_identifier(conn, A, "phone_e164", "not a phone", "not a phone")
    _raw_identifier(conn, A, "phone_e164", "+15550100190", "+15550100190")
    _raw_identifier(conn, A, "phone_e164", "(555) 010-0190", "5550100190")  # same person
    _raw_identifier(conn, A, "phone_e164", "(555) 010-0191", "5550100191")  # key free
    _raw_identifier(conn, B, "phone_e164", "+15550100192", "+15550100192")
    _raw_identifier(conn, A, "phone_e164", "(555) 010-0192", "5550100192")  # other person
    before = conn.execute("SELECT * FROM identifiers ORDER BY seq").fetchall()

    counts = storage.renormalize_phone_identifiers(conn, now=NOW, apply=False)
    assert counts == {
        "scanned": 6,
        "rekeyed": 1,
        "collapsed_duplicates": 1,
        "cross_person_conflicts": 1,
        "unparseable": 1,
        "unchanged": 2,
    }
    assert conn.execute("SELECT * FROM identifiers ORDER BY seq").fetchall() == before


# ── title-pollution repair ────────────────────────────────────────────────────


def test_repair_counts_a_polluted_person_with_nothing_to_rename_to() -> None:
    conn = _conn()
    storage.create_person(conn, A, "QmxvYg==", NOW_S)
    conn.execute(
        "INSERT INTO name_variants (canonical_id, variant, source) VALUES (?, 'QmxvYg==', 'wa')",
        (A,),
    )
    counts = storage.repair_title_name_pollution(conn, now=NOW_S, apply=True)
    assert counts["blob_variants"] == 1
    assert counts["persons_unrenameable"] == 1
    assert counts["persons_renamed"] == 0
    assert storage.get_person(conn, A)["preferred_name"] == "QmxvYg=="


# ── directory activation stamps / family suggestions ──────────────────────────


def _card(conn: sqlite3.Connection, card_id: str, stamped: str) -> None:
    conn.execute(
        "INSERT INTO directory_cards (card_id, source, display_name, content_digest, "
        "ingested_at, activated_canonical_id, activation_provenance, first_seen_at, "
        "last_seen_at, created_at) VALUES (?, 'apple_contacts', 'Card', 'd', ?, ?, "
        "'interaction', ?, ?, ?)",
        (card_id, NOW_S, stamped, NOW_S, NOW_S, NOW_S),
    )


def test_stale_activation_stamps_are_cleared_and_current_ones_kept() -> None:
    conn = _conn()
    storage.create_person(conn, A, "Orlantha Brevik", NOW_S)
    storage.create_person(conn, B, "Teodor Quill", NOW_S)
    storage.insert_identifier(conn, A, "apple_contact_id", "card-keep", "card-keep", "t", NOW_S)
    storage.insert_identifier(conn, A, "apple_contact_id", "card-split", "card-split", "t", NOW_S)
    _card(conn, "card-keep", A)
    _card(conn, "card-split", B)  # the identifier now resolves to A: stale
    _card(conn, "card-gone", B)  # resolves to nobody: stale

    assert storage.clear_stale_activation_stamps(conn, as_of=NOW_S) == 2
    stamps = dict(conn.execute("SELECT card_id, activated_canonical_id FROM directory_cards"))
    assert stamps == {"card-keep": A, "card-split": None, "card-gone": None}


def test_resolving_family_suggestions_is_idempotent() -> None:
    conn = _conn()
    storage.upsert_family_candidate(
        conn,
        card_id="card-1",
        display_name="Ysolde Marrow",
        suggested_relation="sibling",
        score=0.8,
        evidence={"shared_surname": True},
        evidence_digest="dg-1",
        now=NOW_S,
    )
    [suggestion] = storage.list_family_candidates(conn)
    assert storage.resolve_family_candidate(conn, "missing", "confirmed", NOW_S) is None
    first = storage.resolve_family_candidate(conn, suggestion["id"], "confirmed", NOW_S)
    assert first is not None and first["changed"] is True
    again = storage.resolve_family_candidate(conn, suggestion["id"], "rejected", NOW_S)
    assert again is not None
    assert (again["status"], again["changed"]) == ("confirmed", False)


# ── readers ───────────────────────────────────────────────────────────────────


def test_correction_idempotency_round_trip() -> None:
    conn = _conn()
    assert storage.get_correction_idempotency(conn, "k-1") is None
    storage.put_correction_idempotency(conn, "k-1", "/correct", '{"ok": true}', NOW_S)
    assert storage.get_correction_idempotency(conn, "k-1") == '{"ok": true}'


def test_read_corrections_filters_by_type_alone() -> None:
    conn = _conn()
    storage.write_correction(conn, "alias", A, "r", "owner", NOW_S, field="alias", new_value="x")
    storage.write_correction(conn, "forget", B, "r", "forget", NOW_S)
    rows = storage.read_corrections(conn, correction_type="alias")
    assert [r["entity_canonical_id"] for r in rows] == [A]
    assert len(storage.read_corrections(conn)) == 2


def test_list_phone_numbers_and_all_enrichments() -> None:
    conn = _conn()
    storage.create_person(conn, A, "Orlantha Brevik", NOW_S)
    storage.insert_identifier(conn, A, "phone_e164", "+15550100122", "+15550100122", "t", NOW_S)
    storage.insert_identifier(conn, A, "phone_e164", "+15550100121", "+15550100121", "t", NOW_S)
    assert storage.list_phone_numbers(conn, limit=10) == ["+15550100121", "+15550100122"]
    assert storage.list_phone_numbers(conn, limit=1) == ["+15550100121"]
    storage.save_enrichment(conn, _enrichment("+15550100121"))
    assert [e.normalized_number for e in storage.list_enrichments(conn)] == ["+15550100121"]


def test_phone_held_by_successive_people_is_reported_as_a_collision() -> None:
    conn = _conn()
    storage.create_person(conn, A, "Orlantha Brevik", NOW_S)
    storage.create_person(conn, B, "Teodor Quill", NOW_S)
    storage.insert_identifier(conn, A, "phone_e164", "+15550100133", "+15550100133", "t", NOW_S)
    storage.record_identifier_transfer(
        conn, "phone_e164", "+15550100133", "+15550100133", B, JULY_S, NOW_S, "owner", "moved"
    )
    [hit] = storage.find_phone_collisions(conn)
    assert hit["value"] == "+15550100133"
    assert sorted(hit["canonical_ids"]) == sorted([A, B])
    assert sorted(hit["preferred_names"]) == ["Orlantha Brevik", "Teodor Quill"]
