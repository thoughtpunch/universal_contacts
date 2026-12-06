"""Behavioural coverage for ``storage.py`` paths the scenario suites do not reach.

Every test runs real storage functions against an in-memory ``PeopleEngine`` store (or a bare
SQLite connection for migration guards) with synthetic records — invented rare names,
``*.example`` domains, ``+1555-01xx`` numbers — and asserts persisted state or return values.
"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime

import pytest

from universal_contacts import storage
from universal_contacts.engine import PeopleEngine
from universal_contacts.errors import PeopleError
from universal_contacts.schemas.enrichment import EnrichmentResult, PhoneEntityType
from universal_contacts.schemas.errors import StorageError
from universal_contacts.schemas.identity import IdentifierType
from universal_contacts.testing.factories import make_identifier, make_identity_signal

pytestmark = pytest.mark.unit

NOW = datetime(2026, 8, 26, 12, 0, 0, tzinfo=UTC)
NOW_S = NOW.isoformat()
JUNE = datetime(2026, 6, 1, tzinfo=UTC)
JULY = datetime(2026, 7, 1, tzinfo=UTC)


def _engine() -> PeopleEngine:
    engine = PeopleEngine(db_path=":memory:", now=NOW)
    engine.initialize()
    return engine


def _person(conn: sqlite3.Connection, pid: str, name: str, *idents: tuple[str, str]) -> str:
    storage.create_person(conn, pid, name, NOW_S)
    for itype, value in idents:
        storage.insert_identifier(conn, pid, itype, value, value, "test_source", NOW_S)
    return pid


A = "00000000-0000-4000-8000-0000000000a1"
B = "00000000-0000-4000-8000-0000000000b2"
C = "00000000-0000-4000-8000-0000000000c3"


# ── migration guards (bare connections / legacy shapes) ───────────────────────


def test_table_migrations_are_no_ops_on_a_store_without_their_tables() -> None:
    conn = sqlite3.connect(":memory:")
    storage._migrate_directory_provider_qualified(conn)
    storage._migrate_merge_candidate_canonical_pair_key(conn)
    storage._migrate_identity_projection_replay_columns(conn)
    assert storage.supersede_dead_candidates(conn) == 0
    tables = conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
    assert tables == []


def test_legacy_contact_relation_column_is_dropped_on_open() -> None:
    engine = _engine()
    conn = engine._conn_or_raise()
    conn.execute("ALTER TABLE persons ADD COLUMN contact_relation TEXT")
    storage.create_tables(conn)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(persons)").fetchall()}
    assert "contact_relation" not in cols


def test_non_integer_owner_flag_is_canonicalized_to_integer() -> None:
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE persons (id TEXT PRIMARY KEY, is_owner BOOLEAN)")
    conn.execute("INSERT INTO persons VALUES ('p-owner', 1), ('p-other', 0)")
    storage._coerce_persons_owner_flag_type(conn)
    cols = {r[1]: str(r[2]).upper() for r in conn.execute("PRAGMA table_info(persons)")}
    assert cols["is_owner"] == "INTEGER"
    rows = dict(conn.execute("SELECT id, is_owner FROM persons").fetchall())
    assert rows == {"p-owner": 1, "p-other": 0}
    # Idempotent once canonical.
    storage._coerce_persons_owner_flag_type(conn)
    assert dict(conn.execute("SELECT id, is_owner FROM persons").fetchall()) == rows


def test_owner_flag_canonicalization_refuses_a_leftover_temp_column() -> None:
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE persons (id TEXT, is_owner BOOLEAN, is_owner_integer INTEGER)")
    with pytest.raises(sqlite3.OperationalError, match="is_owner_integer already exists"):
        storage._coerce_persons_owner_flag_type(conn)


# ── identity-candidate projection log ─────────────────────────────────────────


def _signal(value: str, observed_at: datetime = NOW):
    return make_identity_signal(
        [make_identifier(value, source="test_source", observed_at=observed_at)],
        source="test_source",
        observed_at=observed_at,
    )


def test_listing_candidate_findings_by_id_and_including_projected() -> None:
    engine = _engine()
    conn = engine._conn_or_raise()
    first = storage.append_identity_candidate_finding(conn, _signal("a@quill.example"), NOW_S)
    second = storage.append_identity_candidate_finding(conn, _signal("b@quill.example"), NOW_S)
    storage.mark_identity_projected(conn, first, A, NOW_S, input_digest="d1")

    every = storage.list_identity_candidate_findings(conn, unprojected_only=False)
    assert {r["id"] for r in every} == {first, second}
    pending = storage.list_identity_candidate_findings(conn)
    assert [r["id"] for r in pending] == [second]
    chosen = storage.list_identity_candidate_findings(
        conn, finding_ids=[first], unprojected_only=False
    )
    assert [r["id"] for r in chosen] == [first]
    assert storage.list_identity_candidate_findings(conn, finding_ids=[]) == []


def test_digest_of_a_sliced_value_depends_on_the_observation_day() -> None:
    engine = _engine()
    addr = "handover@quill.example"
    [alex] = engine.assert_identities([_signal(addr, JUNE)])
    [jordan] = engine.assert_identities([_signal("jordan@quill.example")])
    conn = engine._conn_or_raise()
    unsliced_june = storage.identity_signal_input_digest(_signal(addr, JUNE), conn)
    unsliced_aug = storage.identity_signal_input_digest(_signal(addr, NOW), conn)
    assert unsliced_june == unsliced_aug
    engine.record_identifier_transfer(
        IdentifierType.email, addr, str(jordan.value), boundary_at=JULY, now=NOW
    )
    june = storage.identity_signal_input_digest(_signal(addr, JUNE), conn)
    aug = storage.identity_signal_input_digest(_signal(addr, NOW), conn)
    assert june != aug
    assert storage.identity_signal_input_digest(_signal(addr, JUNE)) == unsliced_june
    assert str(alex.value) != str(jordan.value)


def test_empty_batches_touch_nothing() -> None:
    engine = _engine()
    conn = engine._conn_or_raise()
    storage.record_identity_replay_hits(conn, [], NOW_S)
    assert storage.invalidate_identity_projections_for_canonicals(conn, []) == 0
    assert storage.get_pending_candidates_matching_identifiers(conn, []) == []
    assert storage.get_pending_candidates_matching_identifiers(conn, ["nobody@x.example"]) == []
    assert storage.lookup_opaque_name_stubs(conn, "   ") == []
    assert storage.find_live_ids_by_name_variant(conn, "  ", exact=True, limit=5) == []
    assert storage.remove_absent_directory_cards(conn, "apple_contacts", set()) == 0


def test_reset_projection_without_fts_clears_canonical_tables() -> None:
    engine = _engine()
    engine.assert_identities([_signal("a@quill.example")])
    conn = engine._conn_or_raise()
    storage.reset_identity_projection(conn, now=NOW_S, fts_available=False)
    assert storage.count_persons(conn) == 0
    assert conn.execute("SELECT COUNT(*) FROM identifiers").fetchone()[0] == 0
    assert storage.count_identity_candidates(conn) == 1  # the log is retained


def test_trim_with_room_left_and_with_nothing_to_trim() -> None:
    engine = _engine()
    conn = engine._conn_or_raise()
    storage.append_identity_candidate_finding(conn, _signal("a@quill.example"), NOW_S)
    assert storage.trim_identity_candidate_findings(conn, max_rows=5) == 0
    conn.execute("DELETE FROM identity_projection_state")
    conn.execute("DELETE FROM identity_candidate_findings")
    # A bound below zero on an empty log selects no rows: nothing is deleted.
    assert storage.trim_identity_candidate_findings(conn, max_rows=-1) == 0


# ── store maintenance ─────────────────────────────────────────────────────────


class _NoDbstatConnection(sqlite3.Connection):
    """A SQLite build without the ``dbstat`` virtual table (system boundary)."""

    def execute(self, sql: str, *args: object) -> sqlite3.Cursor:  # type: ignore[override]
        if "dbstat" in sql:
            raise sqlite3.OperationalError("no such table: dbstat")
        return super().execute(sql, *args)


def test_store_stats_fall_back_to_counts_without_dbstat() -> None:
    conn = sqlite3.connect(":memory:", factory=_NoDbstatConnection)
    storage.create_tables(conn)
    storage.create_person(conn, A, "Orlantha Brevik", NOW_S)
    stats = storage.people_store_stats(conn)
    assert stats["dbstat_available"] is False
    persons = next(t for t in stats["tables"] if t["table"] == "persons")
    assert persons == {"table": "persons", "rows": 1, "size_bytes": None}


def test_vacuum_succeeds_and_reports_a_blocked_vacuum(tmp_path) -> None:
    conn = sqlite3.connect(tmp_path / "store.db")
    storage.create_tables(conn)
    assert storage.vacuum_store(conn) is True
    conn.execute(
        "INSERT INTO persons (id, preferred_name, created_at, updated_at) "
        "VALUES ('p1', 'n', 'x', 'x'), ('p2', 'n', 'x', 'x')"
    )
    conn.commit()
    reader = conn.execute("SELECT id FROM persons")
    reader.fetchone()  # an in-flight statement blocks VACUUM
    assert storage.vacuum_store(conn) is False


# ── review / name-candidate surfaces ──────────────────────────────────────────


def test_list_name_candidates_filters_by_status_person_and_limit() -> None:
    engine = _engine()
    conn = engine._conn_or_raise()
    _person(conn, A, "a@quill.example", ("email", "a@quill.example"))
    _person(conn, B, "b@quill.example", ("email", "b@quill.example"))
    storage.enqueue_name_candidate(conn, A, ["a@quill.example"], "fp-a", NOW_S, source="t")
    storage.enqueue_name_candidate(conn, B, ["b@quill.example"], "fp-b", NOW_S, source="t")
    assert len(storage.list_name_candidates(conn, status="queued")) == 2
    assert [r["canonical_id"] for r in storage.list_name_candidates(conn, canonical_id=A)] == [A]
    assert len(storage.list_name_candidates(conn, limit=1)) == 1
    assert storage.list_name_candidates(conn, status="accepted") == []


def test_name_poor_selection_requires_an_email_backing() -> None:
    engine = _engine()
    conn = engine._conn_or_raise()
    _person(conn, A, "+15550100123", ("phone_e164", "+15550100123"))
    _person(conn, B, "b@quill.example", ("email", "b@quill.example"))
    picked = storage.select_name_poor_candidates(conn, limit=10)
    assert [p.canonical_id for p in picked] == [B]


@pytest.mark.parametrize("raw", [None, "", "not-a-timestamp"])
def test_unparseable_stamps_are_absent(raw: str | None) -> None:
    assert storage._parse_stamp(raw) is None


def test_naive_stamp_is_read_as_utc() -> None:
    assert storage._parse_stamp("2026-01-02T03:04:05") == datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)


# ── vetoes ─────────────────────────────────────────────────────────────────────


def test_person_veto_is_not_duplicated_and_carry_skips_known_pairs() -> None:
    engine = _engine()
    conn = engine._conn_or_raise()
    for pid in (A, B, C):
        _person(conn, pid, f"Person {pid[-2:]}")
    storage.record_person_veto(conn, A, B, "distinct", NOW_S)
    storage.record_person_veto(conn, A, B, "distinct again", NOW_S)
    assert conn.execute("SELECT COUNT(*) FROM veto_pairs").fetchone()[0] == 1

    # Loser B carries vetoes against A (the winner itself) and C (already vetoed with A).
    storage.veto_pair(conn, B, C, "b-c", NOW_S)
    storage.veto_pair(conn, A, C, "a-c", NOW_S)
    storage.carry_person_vetoes(conn, A, B, NOW_S)
    pairs = {
        tuple(r) for r in conn.execute("SELECT a_canonical_id, b_canonical_id FROM veto_pairs")
    }
    assert pairs == {(A, B), (B, C), (A, C)}


# ── search index ──────────────────────────────────────────────────────────────


def test_fts_helpers_are_no_ops_without_fts_and_drop_non_live_rows() -> None:
    engine = _engine()
    conn = engine._conn_or_raise()
    _person(conn, A, "Orlantha Brevik", ("email", "ob@quill.example"))
    storage.refresh_fts_for_person(conn, A, True)
    assert conn.execute("SELECT COUNT(*) FROM persons_fts").fetchone()[0] == 1

    storage.update_fts(conn, A, "ignored", "ignored", False)
    storage.delete_fts_for_person(conn, A, False)
    assert conn.execute("SELECT COUNT(*) FROM persons_fts").fetchone()[0] == 1

    conn.execute("UPDATE persons SET is_active = 0 WHERE id = ?", (A,))
    storage.refresh_fts_for_person(conn, A, True)
    assert conn.execute("SELECT COUNT(*) FROM persons_fts").fetchone()[0] == 0


# ── corrections ───────────────────────────────────────────────────────────────


def test_count_corrections_matches_read_filters() -> None:
    engine = _engine()
    conn = engine._conn_or_raise()
    storage.write_correction(conn, "alias", A, "r", "owner", NOW_S, field="alias", new_value="x")
    storage.write_correction(conn, "alias", B, "r", "owner", NOW_S, field="alias", new_value="y")
    storage.write_correction(conn, "forget", A, "r", "forget", NOW_S)
    assert storage.count_corrections(conn) == 3
    assert storage.count_corrections(conn, entity_canonical_id=A) == 2
    assert storage.count_corrections(conn, correction_type="alias") == 2
    assert storage.count_corrections(conn, entity_canonical_id=A, correction_type="forget") == 1


def test_update_person_field_refuses_non_column_fields() -> None:
    engine = _engine()
    conn = engine._conn_or_raise()
    _person(conn, A, "Orlantha Brevik")
    with pytest.raises(PeopleError, match="not a direct persons column"):
        storage.update_person_field(conn, A, "sphere", "work", NOW_S)
    storage.update_person_field(conn, A, "preferred_name", "Orla Brevik", NOW_S)
    assert storage.get_person(conn, A)["preferred_name"] == "Orla Brevik"


def test_standing_releases_and_removals_ignore_incomplete_rows() -> None:
    engine = _engine()
    conn = engine._conn_or_raise()
    w = storage.write_correction
    # Incomplete rows: no value to key on.
    w(conn, "identifier_release", A, "r", "owner", NOW_S, field="email", new_value="b")
    w(conn, "identifier_add", A, "r", "owner", NOW_S, field="email")
    w(conn, "identifier_remove", A, "r", "owner", NOW_S, field=None, old_value="x")
    assert storage.standing_identifier_releases(conn, A) == {}
    # Typed (non-email) removal, then a later explicit add supersedes it.
    w(conn, "identifier_remove", A, "r", "owner", NOW_S, field="slack_uid", old_value="UQ1")
    assert storage.standing_identifier_removals(conn, A) == (set(), {("slack_uid", "UQ1")})
    w(conn, "identifier_add", A, "r", "owner", NOW_S, field="slack_uid", new_value="UQ1")
    assert storage.standing_identifier_removals(conn, A) == (set(), set())


# ── phone enrichment cache ────────────────────────────────────────────────────


def _enrichment(number: str, **overrides: object) -> EnrichmentResult:
    base: dict[str, object] = {
        "normalized_number": number,
        "entity_type": PhoneEntityType.person,
        "category": "personal",
        "display_name": "Orlantha Brevik",
        "confidence": 0.9,
        "evidence": [],
        "providers_used": ["LocalHeuristicsProvider"],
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


def test_enrichment_filters_and_confidence_buckets() -> None:
    engine = _engine()
    conn = engine._conn_or_raise()
    storage.save_enrichment(conn, _enrichment("+15550100101"))
    storage.save_enrichment(conn, _enrichment("+15550100102", provisional=True, confidence=0.4))
    storage.save_enrichment(
        conn, _enrichment("+15550100103", entity_type=PhoneEntityType.unknown, display_name=None)
    )
    conn.execute("UPDATE phone_enrichment SET stale = 1 WHERE normalized_number = '+15550100101'")
    stale = storage.list_enrichments(conn, filter_kind="stale")
    assert [e.normalized_number for e in stale] == ["+15550100101"]
    provisional = storage.list_enrichments(conn, filter_kind="provisional")
    assert [e.normalized_number for e in provisional] == ["+15550100102"]
    stats = storage.enrichment_stats(conn)
    assert stats["confidence_distribution"] == {"high": 1, "medium": 0, "low": 1, "unknown": 1}


def test_unenriched_numbers_list_phones_without_a_cache_row() -> None:
    engine = _engine()
    conn = engine._conn_or_raise()
    _person(conn, A, "Orlantha Brevik", ("phone_e164", "+15550100104"))
    _person(conn, B, "Teodor Quill", ("phone_e164", "+15550100105"))
    storage.save_enrichment(conn, _enrichment("+15550100105"))
    assert storage.get_unenriched_numbers(conn, 10) == ["+15550100104"]


# ── interval helpers ──────────────────────────────────────────────────────────


def test_require_one_row_faults_on_any_other_rowcount() -> None:
    storage._require_one_row(1, "step")
    with pytest.raises(StorageError, match="unexpected number of rows"):
        storage._require_one_row(0, "step")


# ── post-migration enforcement guards ─────────────────────────────────────────


def _deny_index_and_trigger_creation(conn: sqlite3.Connection, *names: str) -> None:
    """A locked-down connection: SQLite's authorizer silently skips these CREATE INDEX/TRIGGERs."""

    def authorizer(action: int, name: str | None, *_args: object) -> int:
        creating = action in (sqlite3.SQLITE_CREATE_INDEX, sqlite3.SQLITE_CREATE_TRIGGER)
        if creating and name in names:
            return sqlite3.SQLITE_IGNORE
        return sqlite3.SQLITE_OK

    conn.set_authorizer(authorizer)


def test_directory_migration_fails_loud_when_its_lookup_index_cannot_be_built() -> None:
    conn = sqlite3.connect(":memory:")
    conn.executescript(
        """CREATE TABLE directory_cards (
               card_id TEXT PRIMARY KEY NOT NULL, source TEXT NOT NULL,
               display_name TEXT NOT NULL DEFAULT '', relation_labels TEXT NOT NULL DEFAULT '[]',
               relation_names TEXT NOT NULL DEFAULT '[]', is_me INTEGER NOT NULL DEFAULT 0,
               content_digest TEXT NOT NULL, ingested_at TEXT NOT NULL,
               activated_canonical_id TEXT, activation_provenance TEXT,
               first_seen_at TEXT NOT NULL, last_seen_at TEXT NOT NULL,
               created_at TEXT NOT NULL, updated_at TEXT NOT NULL DEFAULT '');
           CREATE TABLE directory_identifiers (
               card_id TEXT NOT NULL, identifier_type TEXT NOT NULL, value TEXT NOT NULL,
               normalized_value TEXT NOT NULL, ingested_at TEXT NOT NULL,
               created_at TEXT NOT NULL, updated_at TEXT NOT NULL DEFAULT '',
               PRIMARY KEY (card_id, identifier_type, normalized_value));"""
    )
    _deny_index_and_trigger_creation(conn, "idx_directory_identifiers_lookup")
    with pytest.raises(StorageError, match="without its identifier lookup index"):
        storage._migrate_directory_provider_qualified(conn)


def test_ownership_migration_fails_loud_when_enforcement_objects_are_missing() -> None:
    conn = sqlite3.connect(":memory:")
    storage.create_tables(conn)
    conn.execute("DROP TRIGGER trg_identifiers_no_overlap_insert")
    conn.execute("DROP INDEX idx_identifiers_open_holder")
    _deny_index_and_trigger_creation(
        conn, "idx_identifiers_open_holder", "trg_identifiers_no_overlap_insert"
    )
    with pytest.raises(StorageError, match="enforcement objects missing") as excinfo:
        storage._migrate_identifier_ownership_intervals(conn)
    assert excinfo.value.details["missing"] == [
        "idx_identifiers_open_holder",
        "trg_identifiers_no_overlap_insert",
    ]
