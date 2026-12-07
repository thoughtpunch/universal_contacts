"""Low-level database read/write helpers for PeopleEngine.

No domain logic — pure SQL. All functions accept a sqlite3.Connection as
their first parameter. Callers own the transaction.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import sqlite3
import typing
import unicodedata
import uuid
from collections.abc import Collection, Iterable, Iterator, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any, ClassVar

from nameparser import HumanName

from universal_contacts.normalization import (
    current_key,
    is_usable_key,
    normalize,
    normalize_email,
)
from universal_contacts.schemas.db import BaseDB, TableCategory
from universal_contacts.schemas.enrichment import EnrichmentResult, PhoneEntityType
from universal_contacts.schemas.evidence import IdentitySignal
from universal_contacts.schemas.identity import is_opaque_identity_name, is_opaque_provider_handle
from universal_contacts.schemas.name_inference import (
    EMAIL_FAMILY_IDENTIFIER_TYPES,
    LLM_NAME_INFERENCE_SOURCE,
    NameCandidateInput,
    name_candidate_fingerprint,
)
from universal_contacts.schemas.phone import normalize_phone_e164
from universal_contacts.schemas.timestamps import iso_utc

logger = logging.getLogger("universal_contacts.storage")

_LOG = logging.getLogger("universal_contacts.storage")

# Time-sliced identifier ownership (time-sliced-identifier-ownership): a mapping row carries a
# half-open validity interval [valid_from, valid_until). OWNERSHIP_EPOCH-from + NULL-until is the
# migrated meaning of every legacy row ("held since before anything we know, still held"), so no
# attribution changes on migration. ONE holder at any instant is enforced by the DB layer (RZI-019):
# a partial UNIQUE index keeps writer INSERT-OR-IGNORE dedup semantics for open rows, and the
# non-overlap triggers refuse any interval that shares an instant with an existing one — the
# schema, not only the writer, guards the invariant. Interval arithmetic single home:
# universal_contacts.schemas.identifier_ownership.
_IDENTIFIERS_DDL = """CREATE TABLE IF NOT EXISTS identifiers (
        seq INTEGER PRIMARY KEY AUTOINCREMENT,
        canonical_id TEXT NOT NULL REFERENCES persons(id) CHECK (canonical_id <> ''),
        identifier_type TEXT NOT NULL CHECK (identifier_type <> ''),
        value TEXT NOT NULL CHECK (value <> ''),
        normalized_value TEXT NOT NULL CHECK (normalized_value <> ''),
        source TEXT NOT NULL CHECK (source <> ''),
        observed_at TEXT NOT NULL,
        created_at TEXT NOT NULL DEFAULT '',
        updated_at TEXT NOT NULL DEFAULT '',
        ingested_at TEXT NOT NULL DEFAULT '',
        valid_from TEXT NOT NULL DEFAULT '0001-01-01T00:00:00+00:00' CHECK (valid_from <> ''),
        valid_until TEXT CHECK (valid_until IS NULL OR valid_until > valid_from)
    )"""

#: One CURRENT holder per (type, value): the partial index preserves open-row dedup while
#: allowing closed historical intervals to coexist.
_IDENTIFIERS_OPEN_HOLDER_INDEX = (
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_identifiers_open_holder "
    "ON identifiers(identifier_type, normalized_value) WHERE valid_until IS NULL"
)

#: The as-of lookup probe index. The legacy UNIQUE(type, value) constraint doubled as the lookup
#: index; its partial replacement above cannot serve a query without the IS NULL predicate, so
#: without this the family/value probes degrade to table scans (E080 — caught by the query-plan
#: test the moment the constraint changed).
_IDENTIFIERS_LOOKUP_INDEX = (
    "CREATE INDEX IF NOT EXISTS idx_identifiers_lookup "
    "ON identifiers(identifier_type, normalized_value)"
)

_IDENTIFIERS_OVERLAP_TRIGGERS = """
    CREATE TRIGGER IF NOT EXISTS trg_identifiers_no_overlap_insert
    BEFORE INSERT ON identifiers
    WHEN EXISTS (
        SELECT 1 FROM identifiers i
        WHERE i.identifier_type = NEW.identifier_type
          AND i.normalized_value = NEW.normalized_value
          AND (NEW.valid_until IS NULL OR i.valid_from < NEW.valid_until)
          AND (i.valid_until IS NULL OR NEW.valid_from < i.valid_until)
    )
    BEGIN
        SELECT RAISE(ABORT, 'identifier ownership intervals overlap');
    END;

    CREATE TRIGGER IF NOT EXISTS trg_identifiers_no_overlap_update
    BEFORE UPDATE OF valid_from, valid_until, identifier_type, normalized_value ON identifiers
    WHEN EXISTS (
        SELECT 1 FROM identifiers i
        WHERE i.seq <> NEW.seq
          AND i.identifier_type = NEW.identifier_type
          AND i.normalized_value = NEW.normalized_value
          AND (NEW.valid_until IS NULL OR i.valid_from < NEW.valid_until)
          AND (i.valid_until IS NULL OR NEW.valid_from < i.valid_until)
    )
    BEGIN
        SELECT RAISE(ABORT, 'identifier ownership intervals overlap');
    END;
"""

_SCHEMA_TEMPLATE = """
    CREATE TABLE IF NOT EXISTS persons (
        id TEXT PRIMARY KEY NOT NULL CHECK (id <> ''),
        preferred_name TEXT NOT NULL,
        is_owner INTEGER NOT NULL DEFAULT 0,
        owner_source TEXT,
        owner_confirmed_at TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );

    {identifiers_ddl};

    CREATE TABLE IF NOT EXISTS merge_log (
        seq INTEGER PRIMARY KEY AUTOINCREMENT,
        merged_from_canonical_id TEXT NOT NULL CHECK (merged_from_canonical_id <> ''),
        merged_into_canonical_id TEXT NOT NULL CHECK (merged_into_canonical_id <> ''),
        reason TEXT NOT NULL CHECK (reason <> ''),
        merged_at TEXT NOT NULL,
        created_at TEXT NOT NULL DEFAULT '',
        updated_at TEXT NOT NULL DEFAULT ''
    );

    CREATE TABLE IF NOT EXISTS soft_match_log (
        id TEXT PRIMARY KEY NOT NULL CHECK (id <> ''),
        a_canonical_id TEXT NOT NULL CHECK (a_canonical_id <> ''),
        b_canonical_id TEXT NOT NULL CHECK (b_canonical_id <> ''),
        score REAL NOT NULL,
        reasons TEXT NOT NULL,
        logged_at TEXT NOT NULL,
        created_at TEXT NOT NULL DEFAULT '',
        updated_at TEXT NOT NULL DEFAULT ''
    );

    CREATE TABLE IF NOT EXISTS merge_veto (
        seq INTEGER PRIMARY KEY AUTOINCREMENT,
        a_source_item_id TEXT NOT NULL CHECK (a_source_item_id <> ''),
        b_source_item_id TEXT NOT NULL CHECK (b_source_item_id <> ''),
        vetoed_at TEXT NOT NULL,
        reason TEXT,
        created_at TEXT NOT NULL DEFAULT '',
        updated_at TEXT NOT NULL DEFAULT '',
        UNIQUE(a_source_item_id, b_source_item_id)
    );

    CREATE TABLE IF NOT EXISTS merge_candidates (
        id TEXT PRIMARY KEY NOT NULL CHECK (id <> ''),
        a_canonical_id TEXT NOT NULL CHECK (a_canonical_id <> ''),
        b_canonical_id TEXT NOT NULL CHECK (b_canonical_id <> ''),
        score REAL NOT NULL,
        reasons TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'pending',
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL DEFAULT '',
        attempted_at TEXT
    );

    CREATE TABLE IF NOT EXISTS name_variants (
        seq INTEGER PRIMARY KEY AUTOINCREMENT,
        canonical_id TEXT NOT NULL REFERENCES persons(id) ON DELETE CASCADE
            CHECK (canonical_id <> ''),
        variant TEXT NOT NULL CHECK (variant <> ''),
        source TEXT NOT NULL CHECK (source <> ''),
        observed_count INTEGER NOT NULL DEFAULT 1,
        created_at TEXT NOT NULL DEFAULT '',
        updated_at TEXT NOT NULL DEFAULT '',
        UNIQUE(canonical_id, variant)
    );

    CREATE TABLE IF NOT EXISTS family_candidate_suggestions (
        id TEXT PRIMARY KEY NOT NULL CHECK (id <> ''),
        card_id TEXT NOT NULL CHECK (card_id <> ''),
        source TEXT NOT NULL DEFAULT 'apple_contacts' CHECK (source <> ''),
        display_name TEXT NOT NULL DEFAULT '',
        suggested_relation TEXT NOT NULL CHECK (suggested_relation <> ''),
        score REAL NOT NULL,
        evidence_json TEXT NOT NULL DEFAULT '{}',
        evidence_digest TEXT NOT NULL UNIQUE CHECK (evidence_digest <> ''),
        status TEXT NOT NULL DEFAULT 'pending'
            CHECK (status IN ('pending', 'confirmed', 'rejected')),
        resolved_at TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL DEFAULT ''
    );

    CREATE TABLE IF NOT EXISTS directory_cards (
        card_id TEXT NOT NULL CHECK (card_id <> ''),
        source TEXT NOT NULL CHECK (source <> ''),
        display_name TEXT NOT NULL DEFAULT '',
        relation_labels TEXT NOT NULL DEFAULT '[]',
        relation_names TEXT NOT NULL DEFAULT '[]',
        is_me INTEGER NOT NULL DEFAULT 0,
        content_digest TEXT NOT NULL CHECK (content_digest <> ''),
        ingested_at TEXT NOT NULL,
        activated_canonical_id TEXT,
        activation_provenance TEXT
            CHECK (activation_provenance IN ('interaction', 'owner_pick', 'relation_seed')
                   OR activation_provenance IS NULL),
        first_seen_at TEXT NOT NULL,
        last_seen_at TEXT NOT NULL,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL DEFAULT '',
        PRIMARY KEY (source, card_id)
    );

    CREATE TABLE IF NOT EXISTS directory_identifiers (
        source TEXT NOT NULL CHECK (source <> ''),
        card_id TEXT NOT NULL CHECK (card_id <> ''),
        identifier_type TEXT NOT NULL CHECK (identifier_type <> ''),
        value TEXT NOT NULL CHECK (value <> ''),
        normalized_value TEXT NOT NULL CHECK (normalized_value <> ''),
        ingested_at TEXT NOT NULL,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL DEFAULT '',
        PRIMARY KEY (source, card_id, identifier_type, normalized_value),
        FOREIGN KEY (source, card_id)
            REFERENCES directory_cards(source, card_id) ON DELETE CASCADE
    );

    CREATE INDEX IF NOT EXISTS idx_directory_identifiers_lookup
        ON directory_identifiers(identifier_type, normalized_value);

    CREATE TABLE IF NOT EXISTS sync_state (
        source       TEXT PRIMARY KEY NOT NULL CHECK (source <> ''),
        watermark    TEXT,
        last_sync_at TEXT NOT NULL,
        created_at   TEXT NOT NULL DEFAULT '',
        updated_at   TEXT NOT NULL DEFAULT ''
    );

    CREATE TABLE IF NOT EXISTS phone_enrichment (
        normalized_number   TEXT PRIMARY KEY NOT NULL CHECK (normalized_number <> ''),
        entity_type         TEXT NOT NULL CHECK (entity_type <> ''),
        category            TEXT NOT NULL DEFAULT '',
        display_name        TEXT,
        confidence          REAL NOT NULL,
        evidence_json       TEXT NOT NULL DEFAULT '[]',
        providers_used_json TEXT NOT NULL DEFAULT '[]',
        geo_country         TEXT,
        geo_region          TEXT,
        carrier             TEXT,
        timezones_json      TEXT NOT NULL DEFAULT '[]',
        line_type           TEXT,
        provisional         INTEGER NOT NULL DEFAULT 0,
        name_source         TEXT,
        enriched_at         TEXT NOT NULL,
        stale               INTEGER NOT NULL DEFAULT 0,
        created_at          TEXT NOT NULL DEFAULT '',
        updated_at          TEXT NOT NULL DEFAULT ''
    );

    CREATE TABLE IF NOT EXISTS identity_candidate_findings (
        id              TEXT PRIMARY KEY NOT NULL CHECK (id <> ''),
        content_hash    TEXT NOT NULL CHECK (content_hash <> ''),
        signal_json     TEXT NOT NULL CHECK (signal_json <> ''),
        source          TEXT NOT NULL CHECK (source <> ''),
        observed_at     TEXT NOT NULL,
        emitted_at      TEXT NOT NULL,
        created_at      TEXT NOT NULL DEFAULT '',
        updated_at      TEXT NOT NULL DEFAULT ''
    );

    CREATE TABLE IF NOT EXISTS identity_projection_state (
        finding_id      TEXT PRIMARY KEY NOT NULL REFERENCES identity_candidate_findings(id)
                        CHECK (finding_id <> ''),
        canonical_id    TEXT,
        status          TEXT NOT NULL CHECK (status <> ''),
        projected_at    TEXT NOT NULL,
        error           TEXT,
        input_digest       TEXT,
        projection_version INTEGER,
        replay_hits        INTEGER NOT NULL DEFAULT 0,
        resolve_count      INTEGER NOT NULL DEFAULT 1,
        last_replayed_at   TEXT,
        created_at      TEXT NOT NULL DEFAULT '',
        updated_at      TEXT NOT NULL DEFAULT ''
    );

    CREATE TABLE IF NOT EXISTS name_candidates (
        id              TEXT PRIMARY KEY NOT NULL CHECK (id <> ''),
        canonical_id    TEXT NOT NULL REFERENCES persons(id) ON DELETE CASCADE
                        CHECK (canonical_id <> ''),
        fingerprint     TEXT NOT NULL CHECK (fingerprint <> ''),
        evidence_ids    TEXT NOT NULL DEFAULT '[]',
        candidate_name  TEXT,
        confidence      REAL,
        rationale_code  TEXT,
        abstain_reason  TEXT,
        source          TEXT NOT NULL CHECK (source <> ''),
        status          TEXT NOT NULL DEFAULT 'queued' CHECK (status <> ''),
        run_id          TEXT,
        enqueued_at     TEXT NOT NULL,
        observed_at     TEXT,
        created_at      TEXT NOT NULL DEFAULT '',
        updated_at      TEXT NOT NULL DEFAULT '',
        UNIQUE(canonical_id, fingerprint)
    );

    CREATE INDEX IF NOT EXISTS idx_identifiers_canonical ON identifiers(canonical_id);
    CREATE INDEX IF NOT EXISTS idx_phone_enrichment_entity ON phone_enrichment(entity_type);
    CREATE INDEX IF NOT EXISTS idx_phone_enrichment_stale ON phone_enrichment(stale);
    CREATE INDEX IF NOT EXISTS idx_identity_candidate_emitted_at
        ON identity_candidate_findings(emitted_at);
    CREATE INDEX IF NOT EXISTS idx_identity_projection_status
        ON identity_projection_state(status);
    CREATE INDEX IF NOT EXISTS idx_name_candidates_status ON name_candidates(status);
    CREATE INDEX IF NOT EXISTS idx_name_candidates_canonical ON name_candidates(canonical_id);
"""

SCHEMA = _SCHEMA_TEMPLATE.replace("{identifiers_ddl}", _IDENTIFIERS_DDL)


_CORRECTIONS_TABLE = """
    CREATE TABLE IF NOT EXISTS corrections (
        correction_id    TEXT PRIMARY KEY NOT NULL CHECK (correction_id <> ''),
        corrected_by     TEXT NOT NULL DEFAULT 'owner',
        correction_type  TEXT NOT NULL CHECK (correction_type <> ''),
        entity_canonical_id        TEXT NOT NULL CHECK (entity_canonical_id <> ''),
        entity_b_canonical_id      TEXT,
        field            TEXT,
        old_value        TEXT,
        new_value        TEXT,
        reason           TEXT NOT NULL CHECK (reason <> ''),
        source           TEXT NOT NULL CHECK (source <> ''),
        applied_at       TEXT NOT NULL,
        created_at       TEXT NOT NULL DEFAULT '',
        updated_at       TEXT NOT NULL DEFAULT ''
    )
"""

_CORRECTIONS_INDEXES = """
    CREATE INDEX IF NOT EXISTS idx_corrections_entity ON corrections(entity_canonical_id);
    CREATE INDEX IF NOT EXISTS idx_corrections_applied ON corrections(applied_at);
"""


def _migrate_directory_provider_qualified(conn: sqlite3.Connection) -> None:
    """Rebuild the directory tables onto (source, card_id) keys (idempotent, guarded).

    Detects the legacy shape via PRAGMA pk flags. Identifiers inherit their card's source
    (exactly one source exists pre-migration, so the join is total)."""
    info = conn.execute("PRAGMA table_info(directory_cards)").fetchall()
    if not info:
        return
    pk_cols = [str(r[1]) for r in sorted((r for r in info if r[5]), key=lambda r: r[5])]
    if pk_cols == ["source", "card_id"]:
        return
    conn.execute("ALTER TABLE directory_cards RENAME TO _directory_cards_legacy")
    conn.execute("ALTER TABLE directory_identifiers RENAME TO _directory_identifiers_legacy")
    # Recreate through the canonical DDL (single source of truth), then copy.
    conn.executescript(SCHEMA)
    conn.execute(
        """INSERT INTO directory_cards
           SELECT card_id, source, display_name, relation_labels, relation_names, is_me,
                  content_digest, ingested_at, activated_canonical_id, activation_provenance,
                  first_seen_at, last_seen_at, created_at, updated_at
           FROM _directory_cards_legacy"""
    )
    conn.execute(
        """INSERT OR IGNORE INTO directory_identifiers
             (source, card_id, identifier_type, value, normalized_value, ingested_at,
              created_at, updated_at)
           SELECT c.source, i.card_id, i.identifier_type, i.value, i.normalized_value,
                  i.ingested_at, i.created_at, i.updated_at
           FROM _directory_identifiers_legacy i
           JOIN _directory_cards_legacy c ON c.card_id = i.card_id"""
    )
    conn.execute("DROP TABLE _directory_identifiers_legacy")
    conn.execute("DROP TABLE _directory_cards_legacy")
    # Finding 4 (first-run-supervision-corrections): renaming the legacy tables kept their
    # index NAMES registered, so the canonical CREATE INDEX IF NOT EXISTS above was SKIPPED —
    # and dropping the legacy tables then dropped the indexes. Recreate them now over the
    # rebuilt tables and ASSERT presence, so the first post-upgrade refresh never runs
    # identifier matching unindexed (the "why is Contacts slow" incident class).
    conn.execute(
        """CREATE INDEX IF NOT EXISTS idx_directory_identifiers_lookup
           ON directory_identifiers(identifier_type, normalized_value)"""
    )
    present = {
        str(r[0])
        for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'index' AND name LIKE 'idx_directory%'"
        )
    }
    if "idx_directory_identifiers_lookup" not in present:
        from universal_contacts.schemas.errors import StorageError

        raise StorageError(
            "Directory migration finished without its identifier lookup index.",
            details={
                "step": "directory_provider_qualified_migration",
                "present_indexes": sorted(present),
                "user_action": "Open the database again with universal-contacts health to retry.",
                "fix_commands": ["universal-contacts health"],
            },
        )


def _migrate_identifier_ownership_intervals(conn: sqlite3.Connection) -> None:
    """Time-sliced identifier ownership: rebuild legacy `identifiers` onto interval columns.

    A legacy table (no ``valid_from``) still carries the eternal
    ``UNIQUE(identifier_type, normalized_value)`` constraint inside its DDL, which SQLite cannot
    drop in place — so the migration is a guarded pre-v1 table rebuild (the
    ``_migrate_directory_provider_qualified`` pattern). Every legacy row becomes
    ``[OWNERSHIP_EPOCH, open)`` — exactly what an unqualified mapping already meant — so NO
    attribution changes on migration. ``seq`` is preserved. Idempotent: a table that already has
    the column is untouched. The open-holder index + non-overlap triggers are (re)created for
    every DB — fresh or migrated — and asserted present the SAME boot (a rename keeps index
    names registered, so IF NOT EXISTS alone can strand them; first-run-supervision lesson).
    """
    from universal_contacts.schemas.identifier_ownership import OWNERSHIP_EPOCH

    cols = {row[1] for row in conn.execute("PRAGMA table_info(identifiers)").fetchall()}
    if cols and "valid_from" not in cols:
        conn.execute("ALTER TABLE identifiers RENAME TO _identifiers_legacy")
        conn.execute(_IDENTIFIERS_DDL)
        conn.execute(
            """INSERT INTO identifiers
               (seq, canonical_id, identifier_type, value, normalized_value, source,
                observed_at, created_at, updated_at, ingested_at, valid_from, valid_until)
               SELECT seq, canonical_id, identifier_type, value, normalized_value, source,
                      observed_at, created_at, updated_at, ingested_at, ?, NULL
               FROM _identifiers_legacy""",
            (OWNERSHIP_EPOCH,),
        )
        conn.execute("DROP TABLE _identifiers_legacy")
    # Fresh and migrated DBs alike: enforcement objects + the canonical lookup index.
    conn.execute(_IDENTIFIERS_OPEN_HOLDER_INDEX)
    conn.execute(_IDENTIFIERS_LOOKUP_INDEX)
    conn.executescript(_IDENTIFIERS_OVERLAP_TRIGGERS)
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_identifiers_canonical ON identifiers(canonical_id)"
    )
    present = {
        row[0]
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type IN ('index', 'trigger')"
        ).fetchall()
    }
    required = {
        "idx_identifiers_open_holder",
        "idx_identifiers_lookup",
        "trg_identifiers_no_overlap_insert",
        "trg_identifiers_no_overlap_update",
        "idx_identifiers_canonical",
    }
    missing = required - present
    if missing:
        from universal_contacts.schemas.errors import StorageError

        raise StorageError(
            "identifier-ownership migration left enforcement objects missing",
            details={
                "step": "identifier_ownership_migration",
                "missing": sorted(missing),
                "user_action": "Report this; the people store cannot enforce interval ownership.",
                "fix_commands": ["universal-contacts sync"],
            },
        )


def create_tables(conn: sqlite3.Connection) -> None:
    """Create all tables idempotently. Does NOT commit — caller owns the transaction."""
    conn.executescript(SCHEMA)
    _apply_schema_vocabulary_migrations(conn)

    # Idempotent migrations for merge_log provenance columns
    import contextlib

    for col_def in (
        "merge_type TEXT",
        "confidence REAL",
        "source_identifiers_snapshot TEXT",
    ):
        with contextlib.suppress(sqlite3.OperationalError):
            conn.execute(f"ALTER TABLE merge_log ADD COLUMN {col_def}")
    _migrate_merge_log_provenance(conn)

    # Migration (first-run-integrity-hardening, audit finding 5): provider-qualified
    # directory identity — rebuild directory_cards/-identifiers onto the (source, card_id)
    # key when the legacy single-column PK is detected. Pre-v1 idempotent table rebuild.
    _migrate_directory_provider_qualified(conn)

    # Time-sliced identifier ownership: interval columns + DB-layer non-overlap enforcement.
    _migrate_identifier_ownership_intervals(conn)

    # Migration: adjudication rotation cursor (owner-crm-mutations / RZI-037 clause 3 —
    # bounded batch needs durable continuation, or ambiguous head-of-queue candidates
    # monopolize every batch and the tail starves forever).
    BaseDB.add_column_if_missing(conn, "merge_candidates", "attempted_at", "TEXT")

    # first-run-integrity-hardening: suggestions reference provider-qualified cards.
    BaseDB.add_column_if_missing(
        conn,
        "family_candidate_suggestions",
        "source",
        "TEXT NOT NULL DEFAULT 'apple_contacts'",
    )

    # Migration: add is_owner to persons (existing DBs created before this column)
    BaseDB.add_column_if_missing(conn, "persons", "is_owner", "INTEGER NOT NULL DEFAULT 0")
    # Partial unique index must be created after the column exists (idempotent)
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS persons_owner_unique "
        "ON persons(is_owner) WHERE is_owner = 1",
    )

    # Migration: owner provenance (explicit-owner-self-identification). A "confirmed
    # owner" is is_owner=1 AND owner_source='user_confirmed'. Pre-existing inferred
    # owner rows are migrated to 'inferred_legacy' (NOT auto-promoted to confirmed).
    existing_cols = {row[1] for row in conn.execute("PRAGMA table_info(persons)").fetchall()}
    if "owner_source" not in existing_cols:
        conn.execute("ALTER TABLE persons ADD COLUMN owner_source TEXT")
        # Any owner already stamped on this (pre-migration) DB was established by
        # inference — mark it inferred_legacy so the gate treats it as unconfirmed.
        conn.execute(
            "UPDATE persons SET owner_source = 'inferred_legacy' "
            "WHERE is_owner = 1 AND owner_source IS NULL",
        )
    BaseDB.add_column_if_missing(conn, "persons", "owner_confirmed_at", "TEXT")

    # Migration: add is_active, merged_into_canonical_id, merged_at to persons (task 2.5)
    BaseDB.add_column_if_missing(conn, "persons", "is_active", "INTEGER NOT NULL DEFAULT 1")
    BaseDB.add_column_if_missing(conn, "persons", "merged_into_canonical_id", "TEXT")
    BaseDB.add_column_if_missing(conn, "persons", "merged_at", "TEXT")

    # Migration: add birth_year to persons
    BaseDB.add_column_if_missing(conn, "persons", "birth_year", "INTEGER")

    # Migration: person-forget tombstone (soft-delete, RZI-022 single truth). Nullable columns —
    # NULL = not forgotten; ISO-8601 UTC `forgotten_at` = tombstone. No NOT NULL/CHECK, so the
    # E046 required-column crawl is unaffected. The row is KEPT (never hard-deleted) so merge_log /
    # corrections / veto provenance still joins (RZI-001). The `identifiers` table IS the
    # identifier suppression set: on forget the identifier rows stay pointing at the tombstoned
    # canonical, so a re-observed handle still resolves to C and `is_forgotten(C)` holds it — no
    # separate suppression table needed (storage-and-predicate-design D1).
    BaseDB.add_column_if_missing(conn, "persons", "forgotten_at", "TEXT")
    BaseDB.add_column_if_missing(conn, "persons", "forgotten_reason", "TEXT")
    BaseDB.add_column_if_missing(conn, "persons", "forgotten_scope", "TEXT")
    # Partial index so forgotten_ids() is an index-only scan of just the tombstoned rows.
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_persons_forgotten "
        "ON persons(id) WHERE forgotten_at IS NOT NULL",
    )

    # Migration: drop contact_relation column and family_anchor table (owner-signal-rewrite)
    existing_cols = {row[1] for row in conn.execute("PRAGMA table_info(persons)").fetchall()}
    if "contact_relation" in existing_cols:
        conn.execute("ALTER TABLE persons DROP COLUMN contact_relation")
    conn.execute("DROP TABLE IF EXISTS family_anchor")

    # Migration: add evidence-accumulation columns to merge_candidates (llm-enrichment-pipeline)
    BaseDB.add_column_if_missing(conn, "merge_candidates", "evidence_log", "TEXT")
    BaseDB.add_column_if_missing(conn, "merge_candidates", "re_evaluated_at", "TEXT")
    BaseDB.add_column_if_missing(conn, "merge_candidates", "veto_reason", "TEXT")

    # Migration: canonical_pair_key dedup contract (identity-idempotency-scan-hardening, E080).
    # A merge candidate is an UNORDERED pair {a, b}; deduping it with a bidirectional-OR existence
    # probe over an un-indexed table is a full SCAN. Add a stable canonical key (min\x1fmax) under a
    # UNIQUE index so dedup is a single index lookup. Idempotent + guarded on table existence.
    _migrate_merge_candidate_canonical_pair_key(conn)
    # Repair: retire open merge questions left pointing at a merged-away/forgotten person
    # (accepting one crashed on the winner lookup; reviewing one rendered a dead record).
    supersede_dead_candidates(conn)

    # Migration: projection replay contract (identity-projection-replay-contract, RZI-037
    # adopter). Adds the semantic-input-digest / projection-version replay columns + the
    # indexed digest lookup so replay hit-testing is a bounded index probe, never a scan of
    # the encrypted store. Idempotent + guarded on table existence via add_column_if_missing.
    _migrate_identity_projection_replay_columns(conn)

    # veto_pairs table — canonical-ID-level veto ledger (llm-enrichment-pipeline)
    conn.execute(
        """CREATE TABLE IF NOT EXISTS veto_pairs (
            a_canonical_id TEXT NOT NULL CHECK (a_canonical_id <> ''),
            b_canonical_id TEXT NOT NULL CHECK (b_canonical_id <> ''),
            vetoed_at TEXT NOT NULL,
            reason TEXT NOT NULL CHECK (reason <> ''),
            created_at TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL DEFAULT '',
            PRIMARY KEY (a_canonical_id, b_canonical_id)
        )"""
    )
    _migrate_veto_pair_origin(conn)

    # Migration: entity-kind facet (pre-launch-daily-report-trust). 'person' | 'organization'
    # | 'service'; org/service entities are excluded by default from person-relationship
    # surfaces (temperature/pulse/nudges) — a bank is never a warming friendship.
    BaseDB.add_column_if_missing(conn, "persons", "entity_kind", "TEXT NOT NULL DEFAULT 'person'")
    BaseDB.add_column_if_missing(conn, "persons", "entity_kind_source", "TEXT")

    # entity_kind_assertions — the owner's durable person↔service reclassification ledger.
    # Deliberately NOT cleared by reset_identity_projection (same survival contract as
    # veto_pairs): the post-projection reclassify pass re-applies these, so an owner
    # "that's a person, not a service" sticks through every future sync and reproject.
    conn.execute(
        """CREATE TABLE IF NOT EXISTS entity_kind_assertions (
            canonical_id TEXT PRIMARY KEY NOT NULL CHECK (canonical_id <> ''),
            entity_kind TEXT NOT NULL CHECK (entity_kind <> ''),
            asserted_at TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL DEFAULT ''
        )"""
    )

    # Corrections audit table (task 3.1)
    conn.executescript(_CORRECTIONS_TABLE)
    conn.executescript(_CORRECTIONS_INDEXES)

    # Correction idempotency store (forget-erasure-read-closure): Stripe-style
    # `Idempotency-Key` → cached response, so a network-retried correction POST replays the
    # original result instead of double-applying the mutation. Durable, keyed by the client key.
    conn.execute(
        """CREATE TABLE IF NOT EXISTS correction_idempotency_keys (
            idempotency_key TEXT PRIMARY KEY NOT NULL CHECK (idempotency_key <> ''),
            endpoint        TEXT NOT NULL CHECK (endpoint <> ''),
            response_json   TEXT NOT NULL CHECK (response_json <> ''),
            created_at      TEXT NOT NULL DEFAULT '',
            updated_at      TEXT NOT NULL DEFAULT ''
        )"""
    )

    # Migration: timestamp-column-naming contract — add created_at/updated_at on every
    # table (and ingested_at on the INGESTED_RAW `identifiers` table) for DBs created
    # before this contract. NOT NULL DEFAULT '' so any un-stamped legacy row stays valid.
    # Idempotent: ADD COLUMN raises OperationalError if the column already exists.
    _add_contract_columns(conn)

    # Source-provenance views (global-provenance §2.3). Created LAST so every referenced
    # base column is already in canonical form (post vocabulary-migration + contract columns).
    _create_source_provenance_views(conn)


#: merge_log provenance + undo columns (merge-provenance-undo). All nullable: a row written
#: before the migration keeps working, gets ``event_id = 'legacy-<seq>'`` and has no snapshot.
_MERGE_LOG_PROVENANCE_COLUMNS: tuple[tuple[str, str], ...] = (
    ("event_id", "TEXT"),
    ("source", "TEXT"),
    ("confirmation_token", "TEXT"),
    ("snapshot_version", "INTEGER"),
    ("pre_merge_snapshot_json", "TEXT"),
    ("undoes_seq", "INTEGER REFERENCES merge_log(seq)"),
)


def _migrate_merge_log_provenance(conn: sqlite3.Connection) -> None:
    """Additive, idempotent: provenance + snapshot + undo columns and their indexes."""
    for name, ddl in _MERGE_LOG_PROVENANCE_COLUMNS:
        BaseDB.add_column_if_missing(conn, "merge_log", name, ddl)
    conn.execute("UPDATE merge_log SET event_id = 'legacy-' || seq WHERE event_id IS NULL")
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_merge_log_event_id "
        "ON merge_log(event_id) WHERE event_id IS NOT NULL"
    )
    # One undo per merge, enforced by the database even under concurrent writers.
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_merge_log_undoes_seq "
        "ON merge_log(undoes_seq) WHERE undoes_seq IS NOT NULL"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_merge_log_into ON merge_log(merged_into_canonical_id)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_merge_log_from ON merge_log(merged_from_canonical_id)"
    )


#: ``veto_pairs.origin`` for a veto that stands on a person only because a merge carried it
#: over from someone they absorbed. ``NULL`` is a veto asserted directly on the pair.
VETO_ORIGIN_MERGE = "merge"


def _migrate_veto_pair_origin(conn: sqlite3.Connection) -> None:
    """Additive, idempotent: record who put each canonical veto there (``origin``, nullable).

    An undo may take back only a veto its merge carried over, never one the owner asserted.
    Rows written before this column are marked as carried when they still read exactly as a
    standing merge's snapshot wrote them (the only evidence older stores kept); every other
    existing row stays ``NULL`` — asserted — and is never removed by an undo.
    """
    if "origin" in {row[1] for row in conn.execute('PRAGMA table_info("veto_pairs")')}:
        return
    BaseDB.add_column_if_missing(conn, "veto_pairs", "origin", "TEXT")
    rows = conn.execute(
        "SELECT m.merged_into_canonical_id, m.pre_merge_snapshot_json FROM merge_log m "
        f"WHERE m.pre_merge_snapshot_json IS NOT NULL AND {ACTIVE_MERGE_SQL.format(m='m')}"
    ).fetchall()
    for survivor_id, snapshot_json in rows:
        for veto in json.loads(snapshot_json)["carried_vetoes"]:
            min_id, max_id = sorted((str(survivor_id), str(veto["other_canonical_id"])))
            conn.execute(
                "UPDATE veto_pairs SET origin = ? WHERE a_canonical_id = ? "
                "AND b_canonical_id = ? AND reason = ? AND vetoed_at = ?",
                (VETO_ORIGIN_MERGE, min_id, max_id, veto["reason"], veto["vetoed_at"]),
            )


def _create_source_provenance_views(conn: sqlite3.Connection) -> None:
    """Expose the people store's source-backed relations as ``<name>_by_source`` views (§2.3).

    The people store's identity relations are **provider-grain only**: a canonical identity spans
    sources by construction (the same person's email arrives from ``apple_contacts``, ``gmail``,
    and ``imessage``), so no single mailbox / thread / channel "owns" an identifier, name variant,
    or identity-candidate finding — the honest source-config grain is the PROVIDER that vacuumed the
    row (the ``source`` column). Rather than invent a fake finer physical ``source_id`` (a hollow
    write), each relation is exposed through an indexed view aliasing ``source`` to both
    ``provider`` and ``source_id`` so ``SELECT ... WHERE source_id = ?`` (queried by provider) is
    uniform with the rest of the system. The base ``source`` column is indexed so that predicate is
    index-backed. Registered in ``completeness_contracts.source_backed_relations()`` (E045).
    Idempotent (``CREATE INDEX/VIEW IF NOT EXISTS``).
    """
    conn.executescript(
        """
        CREATE INDEX IF NOT EXISTS idx_identifiers_source ON identifiers(source);
        CREATE INDEX IF NOT EXISTS idx_name_variants_source ON name_variants(source);
        CREATE INDEX IF NOT EXISTS idx_identity_candidate_findings_source
            ON identity_candidate_findings(source);

        CREATE VIEW IF NOT EXISTS identifiers_by_source AS
            SELECT source AS provider, source AS source_id,
                   canonical_id, identifier_type, value, normalized_value, observed_at
            FROM identifiers;

        CREATE VIEW IF NOT EXISTS name_variants_by_source AS
            SELECT source AS provider, source AS source_id,
                   canonical_id, variant, observed_count
            FROM name_variants;

        CREATE VIEW IF NOT EXISTS identity_candidate_findings_by_source AS
            SELECT source AS provider, source AS source_id,
                   id, content_hash, observed_at, emitted_at
            FROM identity_candidate_findings;
        """
    )


def _apply_schema_vocabulary_migrations(conn: sqlite3.Connection) -> None:
    """Rename old DB vocabulary into the canonical schema vocabulary."""

    owner_index = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'index' AND name = 'persons_owner_unique'",
    ).fetchone()
    if owner_index is not None:
        conn.execute("DROP INDEX persons_owner_unique")
    _coerce_persons_owner_flag_type(conn)
    for table, old_name, new_name in (
        ("persons", "merged_into_id", "merged_into_canonical_id"),
        ("identifiers", "id", "seq"),
        ("merge_log", "id", "seq"),
        ("merge_log", "merged_from_id", "merged_from_canonical_id"),
        ("merge_log", "merged_into_id", "merged_into_canonical_id"),
        ("soft_match_log", "canonical_a", "a_canonical_id"),
        ("soft_match_log", "canonical_b", "b_canonical_id"),
        ("merge_veto", "id", "seq"),
        ("merge_veto", "contact_id_a", "a_source_item_id"),
        ("merge_veto", "contact_id_b", "b_source_item_id"),
        ("merge_candidates", "canonical_a", "a_canonical_id"),
        ("merge_candidates", "canonical_b", "b_canonical_id"),
        ("name_variants", "id", "seq"),
        ("corrections", "entity_id", "entity_canonical_id"),
        ("corrections", "entity_id_b", "entity_b_canonical_id"),
        ("veto_pairs", "entity_a_id", "a_canonical_id"),
        ("veto_pairs", "entity_b_id", "b_canonical_id"),
    ):
        BaseDB.rename_column_if_exists(conn, table, old_name, new_name)


def _coerce_persons_owner_flag_type(conn: sqlite3.Connection) -> None:
    cols = {
        row[1]: str(row[2]).upper() for row in conn.execute("PRAGMA table_info(persons)").fetchall()
    }
    if "is_owner" not in cols or "INT" in cols["is_owner"]:
        return
    if "is_owner_integer" in cols:
        raise sqlite3.OperationalError(
            "Cannot canonicalize persons.is_owner: temporary is_owner_integer already exists",
        )
    conn.execute("ALTER TABLE persons ADD COLUMN is_owner_integer INTEGER NOT NULL DEFAULT 0")
    conn.execute(
        "UPDATE persons SET is_owner_integer = CASE WHEN is_owner THEN 1 ELSE 0 END",
    )
    conn.execute("ALTER TABLE persons DROP COLUMN is_owner")
    conn.execute('ALTER TABLE persons RENAME COLUMN "is_owner_integer" TO "is_owner"')


_CONTRACT_AUDIT_COLUMNS: dict[str, tuple[str, ...]] = {
    "persons": (),  # already carried created_at/updated_at from the original schema
    "identifiers": ("created_at", "updated_at", "ingested_at"),
    "merge_log": ("created_at", "updated_at"),
    "soft_match_log": ("created_at", "updated_at"),
    "merge_veto": ("created_at", "updated_at"),
    "merge_candidates": ("updated_at",),  # created_at predates the contract
    "name_variants": ("created_at", "updated_at"),
    "sync_state": ("created_at", "updated_at"),
    "phone_enrichment": ("created_at", "updated_at"),
    "veto_pairs": ("created_at", "updated_at"),
    "corrections": ("created_at", "updated_at"),
    "identity_candidate_findings": ("created_at", "updated_at"),
    "identity_projection_state": ("created_at", "updated_at"),
    "name_candidates": ("created_at", "updated_at"),
}


def _add_contract_columns(conn: sqlite3.Connection) -> None:
    """Idempotently ALTER each table to carry the contract-owned timestamp columns."""
    import contextlib

    for table, columns in _CONTRACT_AUDIT_COLUMNS.items():
        for col in columns:
            with contextlib.suppress(sqlite3.OperationalError):
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} TEXT NOT NULL DEFAULT ''")


class PeopleDB(BaseDB):
    """Timestamp-column-naming contract declaration for PeopleEngine's schema.

    PeopleEngine manages its own sqlite3 connection and writes through the
    free functions in this module (it does not use the BaseDB connection
    machinery). This subclass exists to declare every table's
    :class:`TableCategory` so the contract gate and
    :meth:`BaseDB.assert_table_categories` can validate the live schema, and to
    expose ``now_stamp``/``with_audit_columns`` to the engine's write paths.
    """

    engine_name: ClassVar[str] = "people"

    TABLE_CATEGORIES: ClassVar[dict[str, TableCategory]] = {
        # canonicalized entity — derived from ingested identifiers, not raw
        "persons": TableCategory.DERIVED,
        # raw identifier rows vacuumed from each source
        "identifiers": TableCategory.INGESTED_RAW,
        # append-only audit / ledger tables
        "merge_log": TableCategory.LOG_APPEND,
        "soft_match_log": TableCategory.LOG_APPEND,
        "merge_veto": TableCategory.LOG_APPEND,
        "veto_pairs": TableCategory.LOG_APPEND,
        "entity_kind_assertions": TableCategory.LOG_APPEND,
        "corrections": TableCategory.LOG_APPEND,
        # computed/projected candidate + variant tables
        "merge_candidates": TableCategory.DERIVED,
        "name_variants": TableCategory.DERIVED,
        # candidate-only LLM name-inference queue + review store (perception, never canonical)
        "name_candidates": TableCategory.DERIVED,
        # raw directory index (first-run-critical-path D1): address-book cards as DATA,
        # never People — activation mints canonicals elsewhere
        "directory_cards": TableCategory.INGESTED_RAW,
        # Deterministic owner-confirmable family candidates (first-run-critical-path D10):
        # suggestions only — never asserted truth, never an activation by themselves.
        "family_candidate_suggestions": TableCategory.DERIVED,
        "directory_identifiers": TableCategory.INGESTED_RAW,
        # watermark / cache metadata
        "sync_state": TableCategory.STATE_META,
        "phone_enrichment": TableCategory.STATE_META,
        "identity_candidate_findings": TableCategory.LOG_APPEND,
        "identity_projection_state": TableCategory.STATE_META,
        # HTTP-boundary correction idempotency store (key → cached response)
        "correction_idempotency_keys": TableCategory.STATE_META,
        # FTS5 virtual table + its shadow tables — structurally cannot take the
        # extra columns (their schema is owned by the fts5 module).
        "persons_fts": TableCategory.STRUCTURAL_EXCEPTION,
        "persons_fts_config": TableCategory.STRUCTURAL_EXCEPTION,
        "persons_fts_content": TableCategory.STRUCTURAL_EXCEPTION,
        "persons_fts_data": TableCategory.STRUCTURAL_EXCEPTION,
        "persons_fts_docsize": TableCategory.STRUCTURAL_EXCEPTION,
        "persons_fts_idx": TableCategory.STRUCTURAL_EXCEPTION,
    }


# Module-level handle used purely for its contract helpers (now_stamp / with_audit_columns).
# It owns no connection — every storage function receives the caller's sqlite3.Connection.
_PEOPLE_DB = PeopleDB(":memory:")


# ── Persons ───────────────────────────────────────────────────────────────────


#: Upper bound on the bound variables one statement's ``IN`` list may carry. SQLite refuses a
#: statement with more variables than the connection limit (999 on older builds), so every
#: variable-length ``IN`` list goes through :func:`in_chunks`.
SQL_IN_CHUNK = 500

_T = typing.TypeVar("_T")


# PEP 695 type parameters break beartype's import hook here, hence the TypeVar.
def in_chunks(  # noqa: UP047
    values: Iterable[_T], size: int = SQL_IN_CHUNK
) -> Iterator[list[_T]]:
    """Yield ``values`` in order, in batches no statement's variable limit can refuse."""
    batch: list[_T] = []
    for value in values:
        batch.append(value)
        if len(batch) == size:
            yield batch
            batch = []
    if batch:
        yield batch


def _marks(count: int) -> str:
    return ",".join("?" * count)


def create_person(conn: sqlite3.Connection, person_id: str, preferred_name: str, now: str) -> None:
    conn.execute(
        "INSERT INTO persons (id, preferred_name, created_at, updated_at) VALUES (?, ?, ?, ?)",
        (person_id, preferred_name, now, now),
    )


def get_person(conn: sqlite3.Connection, canonical_id: str) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT id, preferred_name, created_at, updated_at, is_active, entity_kind "
        "FROM persons WHERE id = ?",
        (canonical_id,),
    ).fetchone()
    if row is None:
        return None
    return {
        "id": row[0],
        "preferred_name": row[1],
        "created_at": row[2],
        "updated_at": row[3],
        "is_active": row[4] if row[4] is not None else 1,
        "entity_kind": row[5] or "person",
    }


def get_owner_id(conn: sqlite3.Connection) -> str | None:
    """Return the canonical_id of the owner row (is_owner=1), or None if not stamped.

    NOTE: this returns ANY owner row regardless of provenance — including an
    inferred/unconfirmed one. Callers gating owner-scoped work MUST use
    ``get_confirmed_owner_id`` / ``has_confirmed_owner`` instead.
    """
    row = conn.execute("SELECT id FROM persons WHERE is_owner = 1 LIMIT 1").fetchone()
    return row[0] if row else None


def get_owner_confirmation(conn: sqlite3.Connection) -> tuple[str, str | None] | None:
    """``(canonical_id, confirmed_at)`` of the user-confirmed owner, or ``None``."""
    row = conn.execute(
        "SELECT id, owner_confirmed_at FROM persons "
        "WHERE is_owner = 1 AND owner_source = 'user_confirmed' LIMIT 1"
    ).fetchone()
    return (str(row[0]), row[1]) if row is not None else None


def get_owner_source(conn: sqlite3.Connection) -> str | None:
    """Return the owner row's provenance ('user_confirmed' / 'inferred' /
    'inferred_legacy'), or None if no owner is stamped."""
    row = conn.execute(
        "SELECT owner_source FROM persons WHERE is_owner = 1 LIMIT 1",
    ).fetchone()
    return row[0] if row else None


def get_confirmed_owner_id(conn: sqlite3.Connection) -> str | None:
    """Return the canonical_id of the *confirmed* owner, or None.

    A confirmed owner is ``is_owner = 1 AND owner_source = 'user_confirmed'``.
    An inferred-but-unconfirmed owner row does not satisfy this.
    """
    row = conn.execute(
        "SELECT id FROM persons WHERE is_owner = 1 AND owner_source = 'user_confirmed' LIMIT 1",
    ).fetchone()
    return row[0] if row else None


def has_confirmed_owner(conn: sqlite3.Connection) -> bool:
    """True iff a user-confirmed owner exists."""
    return get_confirmed_owner_id(conn) is not None


def set_owner(
    conn: sqlite3.Connection,
    canonical_id: str,
    *,
    source: str = "inferred",
    confirmed_at: str | None = None,
) -> None:
    """Stamp canonical_id as the owner with provenance. Clears any prior owner atomically.

    ``source`` records HOW the owner was established. Only ``'user_confirmed'`` (written
    by an explicit user confirmation) makes the row count as *the* owner for the
    owner-scoped gate. Inference paths pass ``'inferred'`` and never satisfy the gate.
    """
    conn.execute("UPDATE persons SET is_owner = 0 WHERE is_owner = 1")
    conn.execute(
        "UPDATE persons SET is_owner = 1, owner_source = ?, owner_confirmed_at = ? WHERE id = ?",
        (source, confirmed_at, canonical_id),
    )


def clear_owner(conn: sqlite3.Connection) -> None:
    """Un-stamp the owner (onboarding "start over"): no confirmed owner remains.

    Clears the ``is_owner`` flag + provenance so activation returns to ``needs_owner`` and the
    confirm step re-presents the detected identity cards. Merged identifiers are left intact (a
    re-confirm re-links them); nothing is deleted.
    """
    conn.execute(
        "UPDATE persons SET is_owner = 0, owner_source = NULL, owner_confirmed_at = NULL "
        "WHERE is_owner = 1"
    )


def get_all_persons(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    # Forgotten people are excluded from the primary surfacing list (RZI-022 read choke-point).
    rows = conn.execute(
        "SELECT id, preferred_name, entity_kind FROM persons "
        "WHERE is_active = 1 AND forgotten_at IS NULL ORDER BY preferred_name",
    ).fetchall()
    return [{"id": r[0], "preferred_name": r[1], "entity_kind": r[2] or "person"} for r in rows]


# ── person-forget tombstone (soft-delete, RZI-022) — the single predicate home ──────────────────
# These are the ONLY functions that read/write the `forgotten_at`/`forgotten_reason`/
# `forgotten_scope` columns for a decision (E053 Arm A). Every surface consults
# `is_person_forgotten` / `get_forgotten_ids` via the engine resolver — never a local filter.


def set_person_forgotten(
    conn: sqlite3.Connection,
    canonical_id: str,
    *,
    forgotten_at: str,
    reason: str | None,
    scope: str,
    now: str,
) -> None:
    """Tombstone a person (idempotent — re-forget overwrites the same row's tombstone)."""
    conn.execute(
        "UPDATE persons SET forgotten_at = ?, forgotten_reason = ?, forgotten_scope = ?, "
        "updated_at = ? WHERE id = ?",
        (forgotten_at, reason, scope, now, canonical_id),
    )
    supersede_candidates_for(conn, canonical_id)


def clear_person_forgotten(conn: sqlite3.Connection, canonical_id: str, *, now: str) -> None:
    """Clear the tombstone (undo). Idempotent — re-undo is a no-op UPDATE."""
    conn.execute(
        "UPDATE persons SET forgotten_at = NULL, forgotten_reason = NULL, forgotten_scope = NULL, "
        "updated_at = ? WHERE id = ?",
        (now, canonical_id),
    )


def is_person_forgotten(conn: sqlite3.Connection, canonical_id: str) -> bool:
    """True when the person carries a forget tombstone."""
    row = conn.execute(
        "SELECT 1 FROM persons WHERE id = ? AND forgotten_at IS NOT NULL",
        (canonical_id,),
    ).fetchone()
    return row is not None


def get_forgotten_ids(conn: sqlite3.Connection) -> set[str]:
    """The materialize-once exclusion set of every forgotten canonical id."""
    rows = conn.execute(
        "SELECT id FROM persons WHERE forgotten_at IS NOT NULL",
    ).fetchall()
    return {r[0] for r in rows}


def get_forgotten_persons(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """The forget/list read-model rows — display-safe, ordered most-recent first."""
    rows = conn.execute(
        "SELECT id, preferred_name, forgotten_at, forgotten_reason, forgotten_scope "
        "FROM persons WHERE forgotten_at IS NOT NULL ORDER BY forgotten_at DESC",
    ).fetchall()
    return [
        {
            "id": r[0],
            "preferred_name": r[1],
            "forgotten_at": r[2],
            "forgotten_reason": r[3],
            "forgotten_scope": r[4] or "whole_person",
        }
        for r in rows
    ]


def touch_person(conn: sqlite3.Connection, canonical_id: str, now: str) -> None:
    conn.execute("UPDATE persons SET updated_at = ? WHERE id = ?", (now, canonical_id))


def update_preferred_name(conn: sqlite3.Connection, canonical_id: str, name: str) -> None:
    conn.execute("UPDATE persons SET preferred_name = ? WHERE id = ?", (name, canonical_id))


def delete_person(conn: sqlite3.Connection, canonical_id: str) -> None:
    conn.execute("DELETE FROM persons WHERE id = ?", (canonical_id,))


def count_persons(conn: sqlite3.Connection) -> int:
    row = conn.execute("SELECT COUNT(*) FROM persons WHERE is_active = 1").fetchone()
    return row[0] if row else 0


def count_identifiers(conn: sqlite3.Connection) -> int:
    row = conn.execute("SELECT COUNT(*) FROM identifiers").fetchone()
    return row[0] if row else 0


# ── Hot idempotency / existence statements (query-plan gated by E080) ──────────
# These are the EXACT statements the write paths issue. Gate E080 (scripts/check_imports.py)
# EXPLAIN-QUERY-PLANs them against the real schema and FAILS the build if any plan full-scans
# an encrypted identity table. Keep them as named constants so the gate checks the real SQL,
# never a copy (RZI-012/RZI-019).
#
# identity_candidate_findings: the row's PRIMARY KEY is `id = 'identity-' || content_hash`, so
# idempotency is a pure deterministic-key write. INSERT OR IGNORE dedups on the PK B-tree — no
# existence preselect, no `SCAN identity_candidate_findings` (the 3.93 s/no-hit encrypted-page
# decrypt that pinned a CPU core on the real 172k-row / 216 MB store).
APPEND_IDENTITY_FINDING_SQL = """INSERT OR IGNORE INTO identity_candidate_findings
    (id, content_hash, signal_json, source, observed_at, emitted_at, created_at, updated_at)
    VALUES (?, ?, ?, ?, ?, ?, ?, ?)"""

# The only sanctioned pre-check (rarely needed): probe the PRIMARY KEY, never `content_hash`.
IDENTITY_FINDING_EXISTS_SQL = "SELECT 1 FROM identity_candidate_findings WHERE id = ?"


def append_identity_candidate_finding(
    conn: sqlite3.Connection,
    signal: IdentitySignal,
    emitted_at: str,
) -> str:
    """Append an identity-candidate finding, idempotent by its deterministic PRIMARY KEY.

    The finding id is ``"identity-" + content_hash`` — a pure function of the signal — so an
    ``INSERT OR IGNORE`` on the PK deduplicates without any existence preselect. Re-appending the
    identical signal is a no-op (a PK collision is a true content duplicate by construction). This
    is the RZI-019 hardening: a projection log is written idempotently by its deterministic key,
    never rediscovered by scanning the encrypted log.
    """
    signal_json = signal.model_dump_json()
    content_hash = _identity_signal_content_hash(signal)
    finding_id = f"identity-{content_hash}"
    stamp = _PEOPLE_DB.now_stamp()
    conn.execute(
        APPEND_IDENTITY_FINDING_SQL,
        (
            finding_id,
            content_hash,
            signal_json,
            signal.source,
            signal.observed_at.isoformat(),
            emitted_at,
            stamp,
            stamp,
        ),
    )
    return finding_id


def list_identity_candidate_findings(
    conn: sqlite3.Connection,
    *,
    finding_ids: list[str] | None = None,
    unprojected_only: bool = True,
) -> list[dict[str, Any]]:
    """Return identity-candidate findings in deterministic append order."""
    where: list[str] = []
    join = ""
    if unprojected_only:
        join = " LEFT JOIN identity_projection_state ips ON ips.finding_id = icf.id"
        where.append("ips.finding_id IS NULL")
    select = (
        "SELECT icf.id, icf.signal_json, icf.source, icf.observed_at, icf.emitted_at, icf.rowid"
        f" FROM identity_candidate_findings icf{join}"
    )
    # Append order: within one ``emitted_at`` (a batch shares its clock) the insertion order
    # decides, as it did live. Ordering by the content-hash ID instead would replay a signal
    # that links two records before the signals that created them.
    if finding_ids is None:
        sql = select + (" WHERE " + " AND ".join(where) if where else "")
        rows = conn.execute(sql + " ORDER BY icf.emitted_at ASC, icf.rowid ASC").fetchall()
    else:
        rows = []
        for chunk in in_chunks(dict.fromkeys(finding_ids)):
            clauses = [*where, f"icf.id IN ({_marks(len(chunk))})"]
            rows.extend(conn.execute(select + " WHERE " + " AND ".join(clauses), chunk).fetchall())
        # One global append order across batches — the order replay folds findings in.
        rows.sort(key=lambda row: (row[4], row[5]))
    return [
        {
            "id": row[0],
            "signal": IdentitySignal.model_validate_json(row[1]),
            "source": row[2],
            "observed_at": row[3],
            "emitted_at": row[4],
        }
        for row in rows
    ]


# Resolver/projection logic version (identity-projection-replay-contract). Bump this ONLY when a
# resolver/projection change can alter the canonical outcome for an unchanged input signal —
# a version mismatch is the single automatic reprocess trigger for already-projected findings.
#
# 2: ambiguous hard matches no longer merge, malformed values are not keys, the email family
#    shares one normalizer, and a sliced value's digest is bound to the as-of tenure (the
#    date-only form let two same-day observations either side of a transfer share an outcome).
IDENTITY_PROJECTION_VERSION = 2


def identity_signal_input_digest(
    signal: IdentitySignal, conn: sqlite3.Connection | None = None
) -> str:
    """The per-finding semantic input digest — the imported RZI-037 primitive, never a local hash.

    Computed from the signal's output-determining content ONLY: identifiers (type/value/source),
    display name, co-occurrence context, source, and is_self. The volatile observation stamps
    (signal + per-identifier ``observed_at``) are excluded — a re-sync re-emitting identical
    semantic content at a later time MUST digest identically or the replay cache never hits.

    Time-sliced exception: for a value whose ownership has provably changed hands
    (``value_has_sliced_ownership``), WHEN it was observed became output-determining — the
    same address resolves to different people either side of the transfer, even within one
    day. The digest is therefore bound to the tenure the observation falls in (that
    interval's bounds, or none), so two observations share an outcome only when the same
    holder answers for both. The value is probed under its lookup key (``normalize``), so an
    alias spelling of a transferred mailbox is caught too. Un-sliced values keep the
    stamp-free digest, so ordinary re-sync replay is untouched. ``conn=None`` (no store in
    scope) keeps the stamp-free form.
    """
    from universal_contacts.schemas.work_ledger import compute_semantic_input_digest

    payload = signal.model_dump(mode="json")
    payload.pop("observed_at", None)
    for raw, identifier in zip(signal.identifiers, payload["identifiers"], strict=True):
        identifier.pop("observed_at")
        if conn is None:
            continue
        id_type, key = raw.identifier_type.value, normalize(raw)
        if value_has_sliced_ownership(conn, id_type, key):
            identifier["tenure"] = tenure_at(conn, id_type, key, iso_utc(raw.observed_at))
    return compute_semantic_input_digest(payload)


def mark_identity_projected(
    conn: sqlite3.Connection,
    finding_id: str,
    canonical_id: str,
    projected_at: str,
    *,
    input_digest: str,
    projection_version: int = IDENTITY_PROJECTION_VERSION,
) -> None:
    """Record one resolver projection outcome, stamped with its replay digest + version.

    On conflict (re-projection of an existing finding: stale-version reprocess, quarantine
    recovery, or an operator reproject) the row is overwritten and ``resolve_count`` increments —
    the durable resolver-invocation aggregate `universal-contacts stats` reports.
    """
    stamp = _PEOPLE_DB.now_stamp()
    conn.execute(
        """INSERT INTO identity_projection_state
           (finding_id, canonical_id, status, projected_at, error,
            input_digest, projection_version, created_at, updated_at)
           VALUES (?, ?, 'projected', ?, NULL, ?, ?, ?, ?)
           ON CONFLICT(finding_id) DO UPDATE SET
              canonical_id = excluded.canonical_id,
              status = 'projected',
              projected_at = excluded.projected_at,
              error = NULL,
              input_digest = excluded.input_digest,
              projection_version = excluded.projection_version,
              resolve_count = resolve_count + 1,
              updated_at = excluded.updated_at""",
        (finding_id, canonical_id, projected_at, input_digest, projection_version, stamp, stamp),
    )


# Single-digest probe shape of the bulk replay lookup — named so the query-plan test (E080
# recurrence class) can EXPLAIN the exact statement the hot path issues.
IDENTITY_PROJECTION_DIGEST_PROBE_SQL = (
    "SELECT ips.finding_id, ips.input_digest, ips.canonical_id, ips.status, "
    "ips.projection_version, ips.projected_at, "
    "(p.id IS NOT NULL AND p.is_active = 1) AS canonical_valid "
    "FROM identity_projection_state ips "
    "LEFT JOIN persons p ON p.id = ips.canonical_id "
    "WHERE ips.input_digest IN (?)"
)

def bulk_load_identity_projection_states(
    conn: sqlite3.Connection,
    input_digests: list[str],
) -> dict[str, dict[str, Any]]:
    """Bulk-load the stored projection per input digest via the indexed digest probe.

    Returns ``{input_digest: row}`` where row carries finding_id / canonical_id / status /
    projection_version / canonical_valid. When several finding rows share a semantic digest
    (same content observed at different times), the latest ``projected_at`` wins. Chunked
    ``IN (...)`` on the digest index — work is proportional to the batch, never to the total
    history of the encrypted store.
    """
    if not input_digests:
        return {}
    unique = list(dict.fromkeys(input_digests))
    out: dict[str, dict[str, Any]] = {}
    base = IDENTITY_PROJECTION_DIGEST_PROBE_SQL
    for chunk in in_chunks(unique):
        sql = base.replace("IN (?)", f"IN ({_marks(len(chunk))})")
        sql += " ORDER BY ips.projected_at ASC, ips.finding_id ASC"
        for row in conn.execute(sql, chunk).fetchall():
            out[str(row[1])] = {
                "finding_id": row[0],
                "input_digest": row[1],
                "canonical_id": row[2],
                "status": row[3],
                "projection_version": row[4],
                "projected_at": row[5],
                "canonical_valid": bool(row[6]),
            }
    return out


def record_identity_replay_hits(
    conn: sqlite3.Connection,
    finding_ids: list[str],
    now: str,
) -> None:
    """Bump the durable replay-hit counter for the rows a batch replayed (PK-keyed, bounded)."""
    if not finding_ids:
        return
    conn.executemany(
        "UPDATE identity_projection_state "
        "SET replay_hits = replay_hits + 1, last_replayed_at = ? WHERE finding_id = ?",
        [(now, finding_id) for finding_id in finding_ids],
    )


def quarantine_identity_projection(
    conn: sqlite3.Connection,
    finding_id: str,
    error: str,
    now: str,
) -> None:
    """Mark a corrupt projection row quarantined (typed, counted) — never silently reused."""
    stamp = _PEOPLE_DB.now_stamp()
    conn.execute(
        "UPDATE identity_projection_state "
        "SET status = 'quarantined', error = ?, projected_at = ?, updated_at = ? "
        "WHERE finding_id = ?",
        (error, now, stamp, finding_id),
    )


def repoint_identity_projections(
    conn: sqlite3.Connection,
    from_canonical_id: str,
    to_canonical_id: str,
    now: str,
) -> None:
    """Repoint stored projections when a merge collapses ``from`` into ``to``.

    Keeps the replay cache truthful through a merge: a replayed unchanged finding for the
    absorbed person returns the winner — exactly what re-running the resolver would return,
    without running it. Uses idx_identity_projection_canonical (bounded, indexed).
    """
    stamp = now
    conn.execute(
        "UPDATE identity_projection_state SET canonical_id = ?, updated_at = ? "
        "WHERE canonical_id = ?",
        (to_canonical_id, stamp, from_canonical_id),
    )


def invalidate_identity_projections_for_canonicals(
    conn: sqlite3.Connection,
    canonical_ids: list[str],
) -> int:
    """Drop stored projections for canonicals whose identifier bindings were rebound (split).

    A split re-points identifier rows, so a stored outcome for the affected person may no longer
    match what the resolver would decide — the honest cache answer is "unknown": delete the rows
    so the next assertion re-resolves. Returns the number of invalidated rows.
    """
    return sum(
        int(
            conn.execute(
                "DELETE FROM identity_projection_state "
                f"WHERE canonical_id IN ({_marks(len(chunk))})",
                chunk,
            ).rowcount
        )
        for chunk in in_chunks(dict.fromkeys(canonical_ids))
    )


def identity_projection_replay_stats(conn: sqlite3.Connection) -> dict[str, Any]:
    """Aggregate replay-efficiency counters for `universal-contacts stats` (aggregates only, no PII)."""
    row = conn.execute(
        "SELECT COALESCE(SUM(replay_hits), 0), "
        "COUNT(*), "
        "COALESCE(SUM(resolve_count), 0) - COUNT(*), "
        "SUM(CASE WHEN status = 'projected' AND (input_digest IS NULL "
        "     OR projection_version IS NOT ? ) THEN 1 ELSE 0 END), "
        "SUM(CASE WHEN status = 'quarantined' THEN 1 ELSE 0 END), "
        "MAX(last_replayed_at) "
        "FROM identity_projection_state",
        (IDENTITY_PROJECTION_VERSION,),
    ).fetchone()
    hits = int(row[0])
    rows_total = int(row[1])
    reprocesses = int(row[2])
    return {
        "projection_hits": hits,
        # every projection row began life as exactly one cache miss (its first resolve)
        "projection_misses": rows_total,
        "projection_stale_version": int(row[3] or 0),
        "projection_quarantined": int(row[4] or 0),
        # first resolves + stale/quarantine reprocesses — the durable resolver-work aggregate
        "resolver_invocations": rows_total + reprocesses,
        "projection_last_replayed_at": row[5],
        "projection_version": IDENTITY_PROJECTION_VERSION,
    }


def reset_identity_projection(
    conn: sqlite3.Connection, *, now: str, fts_available: bool
) -> None:
    """Clear rebuildable identity projections while retaining every ledger.

    ``merge_log`` is provenance and is never deleted from: every merge, split and undo event
    stays, with its snapshot, as do the vetoes and corrections. One ``rebuild`` marker event
    is appended instead. Events before the marker name people as they were before the rebuild
    (a replay mints new records), so they are history: listed, never undoable, and reported
    as ``superseded_by_rebuild``. Merges a replay re-derives are appended after the marker.
    """
    conn.execute("DELETE FROM identity_projection_state")
    conn.execute("DELETE FROM identifiers")
    conn.execute("DELETE FROM name_variants")
    insert_merge_log_row(
        conn,
        REBUILD_MARKER_ID,
        REBUILD_MARKER_ID,
        "identity projection rebuilt; earlier events name the records as they were before",
        now,
        "rebuild",
        None,
        None,
        source="rebuild",
    )
    conn.execute("DELETE FROM soft_match_log")
    conn.execute("DELETE FROM merge_candidates")
    conn.execute("DELETE FROM persons")
    if fts_available:
        import contextlib

        with contextlib.suppress(sqlite3.OperationalError):
            conn.execute("DELETE FROM persons_fts")


def count_identity_candidates(conn: sqlite3.Connection) -> int:
    row = conn.execute("SELECT COUNT(*) FROM identity_candidate_findings").fetchone()
    return row[0] if row else 0


def count_projected_identity_candidates(conn: sqlite3.Connection) -> int:
    row = conn.execute(
        "SELECT COUNT(*) FROM identity_projection_state WHERE status = 'projected'"
    ).fetchone()
    return row[0] if row else 0


# Retention bound for the identity-candidate projection log. It is a rebuildable append-only
# projection (RZI-010) — trimming the oldest rows loses no canonical identity state (persons /
# identifiers / merge_log are the canonical read models). The bound keeps the encrypted log from
# growing unbounded and re-inflating any future scan. Conservative default; safe to tune because
# the log is re-derivable from source.
IDENTITY_CANDIDATE_FINDINGS_MAX_ROWS = 50_000


def trim_identity_candidate_findings(
    conn: sqlite3.Connection,
    *,
    max_rows: int = IDENTITY_CANDIDATE_FINDINGS_MAX_ROWS,
) -> int:
    """Trim the identity-candidate projection log to its retention bound (oldest-first).

    Deletes the projection-state rows for the trimmed findings first (FK integrity), then the
    findings themselves. Returns the number of findings removed. Rebuildable projection (RZI-010):
    no canonical identity state is lost. Does NOT commit — caller owns the transaction.
    """
    total = count_identity_candidates(conn)
    overflow = total - max_rows
    if overflow <= 0:
        return 0
    # Oldest by emitted_at (stable tiebreak on id) — the same order list_identity_candidate_findings
    # replays. Delete their projection-state rows first (identity_projection_state.finding_id FKs
    # identity_candidate_findings.id), then the findings.
    # The doomed set is a subquery, never a bound list: retention must work at any overflow.
    doomed = (
        "SELECT id FROM identity_candidate_findings ORDER BY emitted_at ASC, id ASC LIMIT ?"
    )
    conn.execute(
        f"DELETE FROM identity_projection_state WHERE finding_id IN ({doomed})", (overflow,)
    )
    cur = conn.execute(
        f"DELETE FROM identity_candidate_findings WHERE id IN ({doomed})", (overflow,)
    )
    return int(cur.rowcount)


def people_store_stats(conn: sqlite3.Connection) -> dict[str, Any]:
    """Report per-table rowcount + on-disk footprint WITHOUT a content scan (RZI-007).

    Total DB size comes from ``PRAGMA page_count`` * ``PRAGMA page_size`` (pure metadata).
    Per-table rowcount + byte footprint come from the ``dbstat`` page-metadata vtab when the build
    exposes it (``SUM(ncell)`` over the table btree's leaf pages is the exact rowcount;
    ``SUM(pgsize)`` the byte footprint) — neither decrypts row *content*. When ``dbstat`` is
    unavailable the per-table rows fall back to a keyed ``COUNT(*)`` and the size is reported as
    unavailable. Aggregates only — no row content, no PII.
    """
    page_size = int(conn.execute("PRAGMA page_size").fetchone()[0])
    page_count = int(conn.execute("PRAGMA page_count").fetchone()[0])
    total_bytes = page_size * page_count

    tables = [
        row[0]
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' "
            "AND name NOT LIKE 'sqlite_%' AND name NOT LIKE '%_fts%' ORDER BY name",
        ).fetchall()
    ]

    dbstat_available = True
    try:
        conn.execute("SELECT 1 FROM dbstat LIMIT 1").fetchone()
    except sqlite3.OperationalError:
        dbstat_available = False

    per_table: list[dict[str, Any]] = []
    for table in tables:
        rows: int
        size_bytes: int | None
        if dbstat_available:
            stat = conn.execute(
                "SELECT COALESCE(SUM(pgsize), 0), "
                "COALESCE(SUM(CASE WHEN pagetype = 'leaf' THEN ncell ELSE 0 END), 0) "
                "FROM dbstat WHERE name = ?",
                (table,),
            ).fetchone()
            size_bytes = int(stat[0])
            rows = int(stat[1])
        else:
            rows = int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
            size_bytes = None
        per_table.append({"table": table, "rows": rows, "size_bytes": size_bytes})

    findings_rows = next(
        (t["rows"] for t in per_table if t["table"] == "identity_candidate_findings"),
        0,
    )
    over_bound = findings_rows > IDENTITY_CANDIDATE_FINDINGS_MAX_ROWS
    return {
        "total_bytes": total_bytes,
        "page_size": page_size,
        "page_count": page_count,
        "dbstat_available": dbstat_available,
        "tables": per_table,
        "identity_candidate_findings_bound": IDENTITY_CANDIDATE_FINDINGS_MAX_ROWS,
        "identity_candidate_findings_over_bound": over_bound,
        # Replay-efficiency aggregates (identity-projection-replay-contract) — cache misses are
        # visible operational debt, never hidden behind a long spinner (RZI-007).
        "projection_replay": identity_projection_replay_stats(conn),
    }


def vacuum_store(conn: sqlite3.Connection) -> bool:
    """Reclaim freed pages on the keyed store via VACUUM. Returns True on success.

    Typed + non-fatal: the indexes are the real fix for the scan; the reclaim is a bonus. A VACUUM
    failure (e.g. an open transaction or a lock) is logged and swallowed to a False return rather
    than aborting the migration. Runs through the caller's keyed SQLCipher connection (RZI-027).
    """
    import contextlib

    # VACUUM cannot run inside a transaction — commit any pending work first.
    with contextlib.suppress(sqlite3.OperationalError):
        conn.commit()
    try:
        conn.execute("VACUUM")
    except sqlite3.OperationalError as exc:
        _LOG.warning("people_store_vacuum_skipped", extra={"error": str(exc)})
        return False
    return True


def _identity_signal_content_hash(signal: IdentitySignal) -> str:
    payload = json.dumps(
        signal.model_dump(mode="json"),
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def get_all_persons_for_rescore(conn: sqlite3.Connection) -> list[tuple[str, str]]:
    """Return [(id, preferred_name)] ordered by id — deterministic for testing."""
    rows = conn.execute(
        "SELECT id, preferred_name FROM persons WHERE is_active = 1 ORDER BY id"
    ).fetchall()
    return [(row[0], row[1]) for row in rows]


def soft_delete_person(
    conn: sqlite3.Connection,
    canonical_id: str,
    merged_into_canonical_id: str,
    merged_at: str,
) -> None:
    """Soft-delete a person by marking is_active=0 and recording the merge target.

    Retires every open merge question naming the absorbed person in the same transaction —
    a question about a record that no longer exists on its own is not askable.
    """
    conn.execute(
        "UPDATE persons SET is_active = 0, merged_into_canonical_id = ?, "
        "merged_at = ? WHERE id = ?",
        (merged_into_canonical_id, merged_at, canonical_id),
    )
    supersede_candidates_for(conn, canonical_id)


# ── Entity kind (person | organization | service) ────────────────────────────


def set_person_entity_kind(
    conn: sqlite3.Connection,
    canonical_id: str,
    entity_kind: str,
    source: str,
    now: str,
) -> None:
    """Stamp the entity-kind facet on a person row (source: 'classifier' | 'owner')."""
    conn.execute(
        "UPDATE persons SET entity_kind = ?, entity_kind_source = ?, updated_at = ? WHERE id = ?",
        (entity_kind, source, now, canonical_id),
    )


def upsert_entity_kind_assertion(
    conn: sqlite3.Connection,
    canonical_id: str,
    entity_kind: str,
    now: str,
) -> None:
    """Record the owner's durable person↔service reclassification (latest wins)."""
    conn.execute(
        """INSERT INTO entity_kind_assertions
               (canonical_id, entity_kind, asserted_at, created_at, updated_at)
           VALUES (?, ?, ?, ?, ?)
           ON CONFLICT(canonical_id) DO UPDATE SET
               entity_kind = excluded.entity_kind,
               asserted_at = excluded.asserted_at,
               updated_at = excluded.updated_at""",
        (canonical_id, entity_kind, now, now, now),
    )


def get_entity_kind_assertions(conn: sqlite3.Connection) -> dict[str, str]:
    """All owner entity-kind assertions: canonical_id -> entity_kind."""
    rows = conn.execute("SELECT canonical_id, entity_kind FROM entity_kind_assertions").fetchall()
    return {str(r[0]): str(r[1]) for r in rows}


def list_persons_for_classification(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Active persons with their current facet state, for the reclassify pass."""
    rows = conn.execute(
        "SELECT id, preferred_name, entity_kind, entity_kind_source "
        "FROM persons WHERE is_active = 1 ORDER BY id",
    ).fetchall()
    return [
        {
            "id": r[0],
            "preferred_name": r[1],
            "entity_kind": r[2] or "person",
            "entity_kind_source": r[3],
        }
        for r in rows
    ]


def classification_watermark(conn: sqlite3.Connection) -> str:
    """Watermark of entity-kind state — changes whenever a reclassification lands.

    ``max_assertion_stamp|assertion_count|non_person_count`` so both an owner assertion
    and a classifier shift invalidate cached temperature surfaces.
    """
    assertion = conn.execute(
        "SELECT COALESCE(MAX(updated_at), ''), COUNT(*) FROM entity_kind_assertions"
    ).fetchone()
    non_person = conn.execute(
        "SELECT COUNT(*) FROM persons WHERE is_active = 1 AND entity_kind != 'person'"
    ).fetchone()
    return f"{assertion[0]}|{assertion[1]}|{non_person[0]}"


# ── Identifiers ───────────────────────────────────────────────────────────────


def insert_identifier(
    conn: sqlite3.Connection,
    canonical_id: str,
    identifier_type: str,
    value: str,
    normalized_value: str,
    source: str,
    observed_at: str,
) -> None:
    # INGESTED_RAW: stamp created_at/updated_at at the write boundary and ingested_at
    # from the observed/ingest time threaded in by the caller (falls back to observed_at).
    #
    # Dedup guard (time-sliced-identifier-ownership): the legacy INSERT OR IGNORE deduped on
    # the eternal UNIQUE(type, value). Ownership is now interval-sliced, and the non-overlap
    # trigger's RAISE(ABORT) overrides an OR IGNORE — so the "already mapped" case is guarded
    # explicitly: an OPEN row for this key means the value is currently held (by whomever) and
    # a re-observation records nothing, exactly as before. A genuine interval violation (e.g.
    # inserting an epoch-from row over a closed historical interval) still ABORTs loudly at
    # the schema — that is a real conflict, never a silent ignore.
    stamp = _PEOPLE_DB.now_stamp()
    # Family grain: one address, one tenure — an open row under ANY email-family type means
    # the value is currently held, and the successor bound reads the family's last close.
    if identifier_type in EMAIL_FAMILY_IDENTIFIER_TYPES:
        family_placeholders = ",".join("?" for _ in EMAIL_FAMILY_IDENTIFIER_TYPES)
        open_row = conn.execute(
            "SELECT canonical_id FROM identifiers "
            f"WHERE identifier_type IN ({family_placeholders}) "
            "AND normalized_value = ? AND valid_until IS NULL LIMIT 1",
            (*EMAIL_FAMILY_IDENTIFIER_TYPES, normalized_value),
        ).fetchone()
    else:
        open_row = conn.execute(
            "SELECT canonical_id FROM identifiers "
            "WHERE identifier_type = ? AND normalized_value = ? "
            "AND valid_until IS NULL LIMIT 1",
            (identifier_type, normalized_value),
        ).fetchone()
    if open_row is not None:
        if str(open_row[0]) == canonical_id:
            # The HOLDER re-observed under a family sibling type: record the sibling row too
            # (provenance), aligned to the holder's open interval, never a divergent one.
            sibling = conn.execute(
                "SELECT 1 FROM identifiers WHERE identifier_type = ? AND normalized_value = ? "
                "AND canonical_id = ? AND valid_until IS NULL LIMIT 1",
                (identifier_type, normalized_value, canonical_id),
            ).fetchone()
            if sibling is None:
                open_from = conn.execute(
                    "SELECT MIN(valid_from) FROM identifiers WHERE normalized_value = ? "
                    "AND canonical_id = ? AND valid_until IS NULL",
                    (normalized_value, canonical_id),
                ).fetchone()[0]
                conn.execute(
                    """INSERT INTO identifiers
                       (canonical_id, identifier_type, value, normalized_value, source,
                        observed_at, created_at, updated_at, ingested_at, valid_from, valid_until)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)""",
                    (
                        canonical_id,
                        identifier_type,
                        value,
                        normalized_value,
                        source,
                        observed_at,
                        stamp,
                        stamp,
                        observed_at or stamp,
                        open_from,
                    ),
                )
        return
    # A value with CLOSED history (a released/transferred tenure) re-observed with a person
    # opens the successor interval AT the recorded boundary — the succession point comes from
    # the recorded close, never from a guess (a fresh value still opens since-forever).
    if identifier_type in EMAIL_FAMILY_IDENTIFIER_TYPES:
        last_until = conn.execute(
            f"SELECT MAX(valid_until) FROM identifiers "
            f"WHERE identifier_type IN ({family_placeholders}) AND normalized_value = ?",
            (*EMAIL_FAMILY_IDENTIFIER_TYPES, normalized_value),
        ).fetchone()[0]
    else:
        last_until = conn.execute(
            "SELECT MAX(valid_until) FROM identifiers "
            "WHERE identifier_type = ? AND normalized_value = ?",
            (identifier_type, normalized_value),
        ).fetchone()[0]
    from universal_contacts.schemas.identifier_ownership import OWNERSHIP_EPOCH

    conn.execute(
        """INSERT INTO identifiers
           (canonical_id, identifier_type, value, normalized_value, source, observed_at,
            created_at, updated_at, ingested_at, valid_from, valid_until)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)""",
        (
            canonical_id,
            identifier_type,
            value,
            normalized_value,
            source,
            observed_at,
            stamp,
            stamp,
            observed_at or stamp,
            last_until if last_until is not None else OWNERSHIP_EPOCH,
        ),
    )


def get_identifiers_for_canonical(
    conn: sqlite3.Connection,
    canonical_id: str,
    *,
    include_closed: bool = False,
) -> list[dict[str, Any]]:
    """A person's identifiers — CURRENT holdings by default (open intervals only).

    A released/transferred value's closed interval is real history kept for as-of
    resolution, but it is no longer this person's contact point: profile/summary reads
    must not present it as one. ``include_closed=True`` returns the full tenure record.
    """
    closed_clause = "" if include_closed else " AND valid_until IS NULL"
    rows = conn.execute(
        "SELECT identifier_type, value, source, observed_at, normalized_value"
        f" FROM identifiers WHERE canonical_id = ?{closed_clause}",
        (canonical_id,),
    ).fetchall()
    return [
        {
            "identifier_type": r[0],
            "value": r[1],
            "source": r[2],
            "observed_at": r[3],
            "normalized_value": r[4],
        }
        for r in rows
    ]


def get_identifier_rows_with_id(
    conn: sqlite3.Connection,
    canonical_id: str,
) -> list[dict[str, str]]:
    """Return a person's identifiers WITH their opaque row id (the ``seq`` PK).

    The product dossier needs the identifier row handle so ``remove_identifier`` /
    ``merge_persons_split_person`` (both keyed on ``identifiers.seq``) can target a specific row.
    The id is an opaque action handle (not PII, RZI-008-safe) — used only as a correction target,
    never displayed as an evidence trail.
    """
    # Current holdings only: a closed (released/transferred) interval is history, not a
    # contact point — it must not offer a remove/split control or read as still-attached.
    rows = conn.execute(
        "SELECT seq, identifier_type, value FROM identifiers"
        " WHERE canonical_id = ? AND valid_until IS NULL ORDER BY identifier_type, seq",
        (canonical_id,),
    ).fetchall()
    return [{"id": str(r[0]), "identifier_type": r[1], "value": r[2]} for r in rows]


def get_apple_contact_ids(conn: sqlite3.Connection, canonical_id: str) -> list[str]:
    """The person's CURRENTLY-HELD Apple contact-card ids (open tenure only).

    Every consumer is merge-grade or holdings-grade (identifier-link checks, split, veto
    pairs, merge snapshots) — and a sliced value is attribution-grade, never merge-grade
    (time-sliced-identifier-ownership): a card whose tenure was released or transferred to
    another person must not act as a CURRENT link, veto subject, or splittable holding.
    Historical rows stay resolvable through the as-of lookup, never through this reader.
    """
    rows = conn.execute(
        "SELECT normalized_value FROM identifiers "
        "WHERE canonical_id = ? AND identifier_type = ? AND valid_until IS NULL",
        (canonical_id, "apple_contact_id"),
    ).fetchall()
    return [row[0] for row in rows]


def repoint_identifiers(conn: sqlite3.Connection, from_id: str, to_id: str) -> None:
    conn.execute(
        "UPDATE identifiers SET canonical_id = ? WHERE canonical_id = ?",
        (to_id, from_id),
    )


#: The half-open interval predicate — the ONE as-of spelling every value lookup uses.
_AS_OF_PREDICATE = "valid_from <= ? AND (valid_until IS NULL OR ? < valid_until)"


def lookup_identifier(
    conn: sqlite3.Connection,
    identifier_type: str,
    normalized_value: str,
    *,
    as_of: str,
) -> str | None:
    """Return the canonical_id holding (type, normalized_value) AT ``as_of``, or None.

    Ownership is time-sliced (time-sliced-identifier-ownership): the holder is the person whose
    validity interval contains the supplied instant. ``as_of`` is REQUIRED — attribution passes
    the observation's own moment, a "who owns this now" question passes an explicit present, and
    there is no silent fall-back to the newest holder. An instant inside no interval resolves to
    no holder, never to the nearest one in time.

    Email-family equivalence (calendar-contacts-bellwether-closure, RZI-013/RZI-014): a lookup
    for any member of ``EMAIL_FAMILY_IDENTIFIER_TYPES`` matches a stored identifier of ANY family
    member with the same normalized value — a `calendar_email`-typed row is the same address as an
    `email`-typed probe. Stored provenance is never retyped; the equivalence lives only here, at
    the ONE lookup seam. The value resolves only when every family match agrees on one canonical
    id; a cross-family divergence fails closed to no-match (never an arbitrary winner) and is
    surfaced by the write-path merge-candidate machinery.

    A value that is not a usable key (``normalization.is_usable_key`` — a malformed address,
    a filler such as "unknown") holds nobody: a legacy row that stores one never answers.
    """
    if not is_usable_key(identifier_type, normalized_value):
        return None
    if identifier_type in EMAIL_FAMILY_IDENTIFIER_TYPES:
        placeholders = ",".join("?" for _ in EMAIL_FAMILY_IDENTIFIER_TYPES)
        rows = conn.execute(
            "SELECT DISTINCT canonical_id FROM identifiers "
            f"WHERE identifier_type IN ({placeholders}) AND normalized_value = ? "
            f"AND {_AS_OF_PREDICATE}",
            (*EMAIL_FAMILY_IDENTIFIER_TYPES, normalized_value, as_of, as_of),
        ).fetchall()
        if len(rows) == 1:
            return typing.cast(str, rows[0][0])
        if len(rows) > 1:
            _LOG.warning(
                "email_family_lookup_ambiguous",
                extra={
                    "identifier_type": identifier_type,
                    "distinct_canonicals": len(rows),
                },
            )
        return None
    row = conn.execute(
        "SELECT canonical_id FROM identifiers WHERE identifier_type = ? AND normalized_value = ? "
        f"AND {_AS_OF_PREDICATE}",
        (identifier_type, normalized_value, as_of, as_of),
    ).fetchone()
    return row[0] if row else None


def tenure_at(
    conn: sqlite3.Connection, identifier_type: str, normalized_value: str, as_of: str
) -> list[list[str | None]]:
    """Bounds ``[valid_from, valid_until]`` of every ownership interval containing ``as_of``.

    Empty when nobody held the value at that instant. Email-family types collapse like the
    lookup seam. This is the identity of "which tenure an observation falls in".
    """
    types = (
        EMAIL_FAMILY_IDENTIFIER_TYPES
        if identifier_type in EMAIL_FAMILY_IDENTIFIER_TYPES
        else (identifier_type,)
    )
    rows = conn.execute(
        "SELECT DISTINCT valid_from, valid_until FROM identifiers "
        f"WHERE identifier_type IN ({_marks(len(types))}) AND normalized_value = ? "
        f"AND {_AS_OF_PREDICATE} ORDER BY valid_from, valid_until",
        (*types, normalized_value, as_of, as_of),
    ).fetchall()
    return [[row[0], row[1]] for row in rows]


def lookup_opaque_name_stubs(conn: sqlite3.Connection, raw_value: str) -> list[str]:
    """Return active person ids whose preferred_name is exactly ``raw_value`` (case-insensitive).

    The release arm of provider-auth-completeness-alarm (RZI-018): a person stub whose ONLY name is
    a raw opaque handle (e.g. a Slack 'U08SD2RDWNS' minted by the day-pass while the provider's auth
    was incomplete) IS the identity that handle now belongs to. When the real typed identifier
    arrives, such stubs are collapsed/merged into the resolved person so the held record releases to
    its real name. Owners are never returned (the owner is anchored separately).
    """
    value = raw_value.strip()
    if not value:
        return []
    rows = conn.execute(
        "SELECT id FROM persons WHERE is_active = 1 AND is_owner = 0 "
        "AND lower(preferred_name) = lower(?)",
        (value,),
    ).fetchall()
    return [str(r[0]) for r in rows]


# All identifier types that represent an email address — interchangeable for matching.
_EMAIL_IDENTIFIER_TYPES = ("email", "calendar_email", "zoom_email", "slack_email")


def lookup_email_any_type(
    conn: sqlite3.Connection, normalized_email: str, *, as_of: str
) -> list[str]:
    """Look up all canonical_ids holding this email AT ``as_of``, across ALL email types.

    An email address is a globally unique identifier regardless of which system
    it was observed in. calendar_email, email, zoom_email, slack_email are all
    the same thing — the same person. Ownership is time-sliced: only intervals
    containing the supplied instant match (time-sliced-identifier-ownership).

    Returns a list because the same normalized_value can live under different types
    for different canonical IDs (split-record case). A malformed address matches nobody.
    """
    if not is_usable_key("email", normalized_email):
        return []
    rows = conn.execute(
        f"""SELECT DISTINCT canonical_id FROM identifiers
            WHERE identifier_type IN ({",".join("?" * len(_EMAIL_IDENTIFIER_TYPES))})
              AND normalized_value = ? AND {_AS_OF_PREDICATE}""",
        (*_EMAIL_IDENTIFIER_TYPES, normalized_email, as_of, as_of),
    ).fetchall()
    return [row[0] for row in rows]


# ── Merge log ─────────────────────────────────────────────────────────────────


#: ``merged_from`` / ``merged_into`` of a ``rebuild`` marker event: it names no person.
REBUILD_MARKER_ID = "*"

#: A forward merge that still stands: not a split, not an undo row, and not undone.
ACTIVE_MERGE_SQL = (
    "COALESCE({m}.merge_type, '') NOT IN ('split', 'undo', 'rebuild') "
    "AND NOT EXISTS (SELECT 1 FROM merge_log u WHERE u.undoes_seq = {m}.seq)"
)


def latest_rebuild_seq(conn: sqlite3.Connection) -> int:
    """``seq`` of the newest ``rebuild`` marker (0 when the store was never rebuilt).

    A merge event with a smaller ``seq`` was recorded against records a rebuild has since
    re-created under new canonical IDs.
    """
    row = conn.execute(
        "SELECT COALESCE(MAX(seq), 0) FROM merge_log WHERE merge_type = 'rebuild'"
    ).fetchone()
    return int(row[0])


def insert_merge_log_row(
    conn: sqlite3.Connection,
    merged_from_canonical_id: str,
    merged_into_canonical_id: str,
    reason: str,
    merged_at: str,
    merge_type: str,
    confidence: float | None,
    snapshot: list[str] | None,
    *,
    source: str | None = None,
    confirmation_token: str | None = None,
    pre_merge_snapshot_json: str | None = None,
    undoes_seq: int | None = None,
) -> tuple[int, str]:
    """Append one merge / split / undo event. Returns ``(seq, event_id)``.

    The audit columns carry the operation's own (injected) time, ``merged_at``.
    """
    stamp = merged_at
    event_id = str(uuid.uuid4())
    cursor = conn.execute(
        """INSERT INTO merge_log
           (merged_from_canonical_id, merged_into_canonical_id, reason, merged_at,
            merge_type, confidence, source_identifiers_snapshot, created_at, updated_at,
            event_id, source, confirmation_token, snapshot_version, pre_merge_snapshot_json,
            undoes_seq)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            merged_from_canonical_id,
            merged_into_canonical_id,
            reason,
            merged_at,
            merge_type,
            confidence,
            json.dumps(snapshot) if snapshot is not None else None,
            stamp,
            stamp,
            event_id,
            source,
            confirmation_token,
            1 if pre_merge_snapshot_json is not None else None,
            pre_merge_snapshot_json,
            undoes_seq,
        ),
    )
    return int(cursor.lastrowid or 0), event_id


def identifier_key_is_held(
    conn: sqlite3.Connection, identifier_type: str, normalized_value: str
) -> bool:
    """Does any person currently hold this exact identifier (an open row)?"""
    row = conn.execute(
        "SELECT 1 FROM identifiers WHERE identifier_type = ? AND normalized_value = ? "
        "AND valid_until IS NULL LIMIT 1",
        (identifier_type, normalized_value),
    ).fetchone()
    return row is not None


def merge_feed_since(conn: sqlite3.Connection, min_seq: int) -> list[dict[str, Any]]:
    """The downstream merge feed: typed events with ``seq > min_seq``, oldest first.

    ``merge``   ``{seq, event, merged_from, merged_into}`` — a merge that still stands.
    ``undo``    ``{seq, event, undoes_seq, restored, survivor}`` — the merge ``undoes_seq`` was
                reversed. Emitted only to a consumer that already read that merge
                (``undoes_seq <= min_seq``); one that has not is never shown the undone merge,
                so both end in the same state.
    ``rebuild`` ``{seq, event}`` — the store was rebuilt and every canonical ID re-minted.
                Events before the newest rebuild are not emitted; the consumer discards what
                it derived from the feed and continues with the events that follow.
    """
    rebuild_seq = latest_rebuild_seq(conn)
    events: list[dict[str, Any]] = []
    if rebuild_seq > min_seq:
        events.append({"seq": rebuild_seq, "event": "rebuild"})
    rows = conn.execute(
        "SELECT m.seq, m.merge_type, m.merged_from_canonical_id, m.merged_into_canonical_id, "
        "m.undoes_seq FROM merge_log m WHERE m.seq > ? AND ("
        f"({ACTIVE_MERGE_SQL.format(m='m')}) "
        "OR (m.merge_type = 'undo' AND m.undoes_seq <= ?)) ORDER BY m.seq ASC",
        (max(min_seq, rebuild_seq), min_seq),
    ).fetchall()
    for seq, merge_type, merged_from, merged_into, undoes_seq in rows:
        if merge_type == "undo":
            # An undo row runs survivor -> restored person.
            events.append(
                {
                    "seq": int(seq),
                    "event": "undo",
                    "undoes_seq": int(undoes_seq),
                    "restored": str(merged_into),
                    "survivor": str(merged_from),
                }
            )
        else:
            events.append(
                {
                    "seq": int(seq),
                    "event": "merge",
                    "merged_from": str(merged_from),
                    "merged_into": str(merged_into),
                }
            )
    return events


_MERGE_EVENT_COLUMNS = (
    "seq, event_id, merged_from_canonical_id, merged_into_canonical_id, reason, merged_at, "
    "merge_type, confidence, source, confirmation_token, snapshot_version, "
    "pre_merge_snapshot_json, undoes_seq, source_identifiers_snapshot"
)
_MERGE_EVENT_KEYS = tuple(name.strip() for name in _MERGE_EVENT_COLUMNS.split(","))


def _merge_event(row: Any) -> dict[str, Any]:
    return dict(zip(_MERGE_EVENT_KEYS, row, strict=True))


def get_merge_event(conn: sqlite3.Connection, event_id: str) -> dict[str, Any] | None:
    """One ``merge_log`` row by its event ID, with every provenance column."""
    row = conn.execute(
        f"SELECT {_MERGE_EVENT_COLUMNS} FROM merge_log WHERE event_id = ?", (event_id,)
    ).fetchone()
    return _merge_event(row) if row is not None else None


def get_undo_event_for(conn: sqlite3.Connection, seq: int) -> dict[str, Any] | None:
    """The undo event that reversed merge ``seq``, if any."""
    row = conn.execute(
        f"SELECT {_MERGE_EVENT_COLUMNS} FROM merge_log WHERE undoes_seq = ?", (seq,)
    ).fetchone()
    return _merge_event(row) if row is not None else None


def latest_active_merge_from(conn: sqlite3.Connection, canonical_id: str) -> dict[str, Any] | None:
    """The standing merge that absorbed ``canonical_id`` into someone else (newest first)."""
    row = conn.execute(
        f"SELECT {_MERGE_EVENT_COLUMNS} FROM merge_log m "
        f"WHERE m.merged_from_canonical_id = ? AND {ACTIVE_MERGE_SQL.format(m='m')} "
        "ORDER BY m.seq DESC LIMIT 1",
        (canonical_id,),
    ).fetchone()
    return _merge_event(row) if row is not None else None


def list_merge_events(
    conn: sqlite3.Connection, canonical_id: str | None, limit: int
) -> list[dict[str, Any]]:
    """Forward merge events, newest first: the whole store, or one person's lineage.

    A person's lineage is the person plus everyone merged into them through merges that still
    stand. Events touching any lineage member are listed, undone ones included (they are
    history), so a restored person still shows the merge that was reversed.
    """
    if canonical_id is None:
        rows = conn.execute(
            f"SELECT {_MERGE_EVENT_COLUMNS} FROM merge_log m "
            "WHERE COALESCE(m.merge_type, '') NOT IN ('split', 'undo', 'rebuild') "
            "ORDER BY m.seq DESC LIMIT ?",
            (limit,),
        ).fetchall()
    else:
        rows = conn.execute(
            f"""
            WITH RECURSIVE lineage(id) AS (
                SELECT ?
                UNION
                SELECT m.merged_from_canonical_id FROM merge_log m
                JOIN lineage l ON m.merged_into_canonical_id = l.id
                WHERE {ACTIVE_MERGE_SQL.format(m="m")}
            )
            SELECT {_MERGE_EVENT_COLUMNS} FROM merge_log m
            WHERE COALESCE(m.merge_type, '') NOT IN ('split', 'undo', 'rebuild')
              AND (m.merged_into_canonical_id IN lineage
                   OR m.merged_from_canonical_id IN lineage)
            ORDER BY m.seq DESC LIMIT ?""",
            (canonical_id, limit),
        ).fetchall()
    return [_merge_event(row) for row in rows]


def person_names(conn: sqlite3.Connection, canonical_ids: Collection[str]) -> dict[str, str]:
    """``canonical_id -> preferred_name`` for any person row, live or merged away."""
    names: dict[str, str] = {}
    for chunk in in_chunks(sorted(set(canonical_ids))):
        rows = conn.execute(
            f"SELECT id, preferred_name FROM persons WHERE id IN ({_marks(len(chunk))})", chunk
        ).fetchall()
        names.update((str(row[0]), str(row[1])) for row in rows)
    return names


def get_merge_history_for_canonical(
    conn: sqlite3.Connection,
    canonical_id: str,
) -> list[dict[str, Any]]:
    """Return all merge_log rows where this canonical absorbed or was absorbed by another.

    Rows where merged_into_canonical_id = canonical_id: this canonical absorbed others.
    Rows where merged_from_canonical_id = canonical_id: this canonical was itself merged away.

    Results are ordered reverse-chronologically (most recent first) so the caller
    can walk the full provenance chain in both directions.

    The source_identifiers_snapshot column (JSON list of apple_contact_ids / source IDs)
    tells you exactly which contact IDs were party to each merge — pass them to
    split_person() to undo a specific merge.
    """
    rows = conn.execute(
        """SELECT m.merged_from_canonical_id, m.merged_into_canonical_id, m.reason, m.merged_at,
                  m.merge_type, m.confidence, m.source_identifiers_snapshot, m.event_id,
                  m.source, m.pre_merge_snapshot_json,
                  (SELECT u.event_id FROM merge_log u WHERE u.undoes_seq = m.seq)
           FROM merge_log m
           WHERE m.merged_into_canonical_id = ? OR m.merged_from_canonical_id = ?
           ORDER BY m.merged_at DESC, m.seq DESC""",
        (canonical_id, canonical_id),
    ).fetchall()
    result = []
    for row in rows:
        snapshot_raw = row[6]
        result.append(
            {
                "merged_from_canonical_id": row[0],
                "merged_into_canonical_id": row[1],
                "reason": row[2],
                "merged_at": row[3],
                "merge_type": row[4],
                "confidence": row[5],
                "contact_ids_snapshot": json.loads(snapshot_raw) if snapshot_raw else [],
                "event_id": row[7],
                "source": row[8],
                "identifiers_moved": (
                    len(json.loads(row[9])["moved_identifiers"]) if row[9] else None
                ),
                "undone_by_event_id": row[10],
            }
        )
    return result


def get_all_merge_log_rows(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute(
        """SELECT merged_from_canonical_id, merged_into_canonical_id, reason, merged_at,
                  merge_type, confidence, source_identifiers_snapshot
           FROM merge_log ORDER BY merged_at DESC""",
    ).fetchall()
    result = []
    for row in rows:
        result.append(
            {
                "merged_from_canonical_id": row[0],
                "merged_into_canonical_id": row[1],
                "reason": row[2],
                "merged_at": row[3],
                "merge_type": row[4],
                "confidence": row[5],
                "source_identifiers_snapshot": json.loads(row[6]) if row[6] else None,
            }
        )
    return result


# ── Merge veto ────────────────────────────────────────────────────────────────


def check_veto(
    conn: sqlite3.Connection,
    contact_ids_a: list[str],
    contact_ids_b: list[str],
) -> bool:
    """Return True if any cross-pair of contact IDs is in merge_veto."""
    for cid_a in contact_ids_a:
        for cid_b in contact_ids_b:
            row = conn.execute(
                """SELECT 1 FROM merge_veto
                   WHERE (a_source_item_id = ? AND b_source_item_id = ?)
                      OR (a_source_item_id = ? AND b_source_item_id = ?)""",
                (cid_a, cid_b, cid_b, cid_a),
            ).fetchone()
            if row:
                return True
    return False


def insert_veto_pair(
    conn: sqlite3.Connection,
    a_source_item_id: str,
    b_source_item_id: str,
    vetoed_at: str,
    reason: str = "rejected",
) -> None:
    stamp = vetoed_at  # the operation's injected time, never the wall clock
    conn.execute(
        """INSERT OR IGNORE INTO merge_veto
           (a_source_item_id, b_source_item_id, vetoed_at, reason, created_at, updated_at)
           VALUES (?, ?, ?, ?, ?, ?)""",
        (a_source_item_id, b_source_item_id, vetoed_at, reason, stamp, stamp),
    )


# ── Name variants ─────────────────────────────────────────────────────────────


def upsert_name_variant(
    conn: sqlite3.Connection,
    canonical_id: str,
    variant: str,
    source: str,
) -> int:
    """Insert or increment observed_count for a name variant. Returns new count."""
    stamp = _PEOPLE_DB.now_stamp()
    conn.execute(
        """INSERT INTO name_variants
               (canonical_id, variant, source, observed_count, created_at, updated_at)
           VALUES (?, ?, ?, 1, ?, ?)
           ON CONFLICT(canonical_id, variant) DO UPDATE SET
               observed_count = observed_count + 1,
               updated_at = excluded.updated_at""",
        (canonical_id, variant, source, stamp, stamp),
    )
    row = conn.execute(
        "SELECT observed_count FROM name_variants WHERE canonical_id = ? AND variant = ?",
        (canonical_id, variant),
    ).fetchone()
    return row[0] if row else 1


def open_identifier_holder(
    conn: sqlite3.Connection, identifier_type: str, normalized_value: str
) -> str | None:
    """Canonical ID currently holding this identity key (email family counts as one key)."""
    types = (
        tuple(EMAIL_FAMILY_IDENTIFIER_TYPES)
        if identifier_type in EMAIL_FAMILY_IDENTIFIER_TYPES
        else (identifier_type,)
    )
    row = conn.execute(
        "SELECT canonical_id FROM identifiers "
        f"WHERE identifier_type IN ({','.join('?' * len(types))}) "
        "AND normalized_value = ? AND valid_until IS NULL LIMIT 1",
        (*types, normalized_value),
    ).fetchone()
    return str(row[0]) if row else None


def carry_name_variants(
    conn: sqlite3.Connection, winner: str, loser: str, now: str
) -> list[tuple[str, int]]:
    """Keep every name the absorbed person was known by searchable on the survivor.

    Returns the exact ``(variant, observed_count increment)`` applied to the survivor, so an
    undo can subtract precisely what the merge added. The absorbed person's preferred name is
    carried once (not double-counted when it is already one of their variants) and a name that
    is only a raw handle, address or number is not carried as a name. ``now`` is the merge's
    injected time.
    """
    stamp = now
    carried: dict[str, tuple[str, int, str]] = {
        str(variant): (str(source), int(count), str(created))
        for variant, source, count, created in conn.execute(
            "SELECT variant, source, observed_count, created_at FROM name_variants "
            "WHERE canonical_id = ? ORDER BY seq",
            (loser,),
        )
    }
    row = conn.execute("SELECT preferred_name FROM persons WHERE id = ?", (loser,)).fetchone()
    preferred = str(row[0] or "") if row else ""
    if preferred.strip() and preferred not in carried and not is_opaque_identity_name(preferred):
        carried[preferred] = ("merge", 1, stamp)
    for variant, (source, count, created) in carried.items():
        conn.execute(
            """INSERT INTO name_variants
                   (canonical_id, variant, source, observed_count, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?)
               ON CONFLICT(canonical_id, variant) DO UPDATE SET
                   observed_count = observed_count + excluded.observed_count,
                   updated_at = excluded.updated_at""",
            (winner, variant, source, count, created, stamp),
        )
    return [(variant, count) for variant, (_source, count, _created) in carried.items()]


def get_name_variants(conn: sqlite3.Connection, canonical_id: str) -> list[dict[str, Any]]:
    """Return all name variants ordered by observed_count DESC."""
    rows = conn.execute(
        """SELECT variant, source, observed_count FROM name_variants
           WHERE canonical_id = ?
           ORDER BY observed_count DESC""",
        (canonical_id,),
    ).fetchall()
    return [{"variant": r[0], "source": r[1], "observed_count": r[2]} for r in rows]


# ── Name candidates (LLM name-inference queue + review store) ──────────────────
# Candidate-only: rows here NEVER mutate a canonical preferred_name. They are the queue
# (status='queued'), the perceived candidate (status='pending'/'abstained'), and the review
# surface (accepted/skipped). Promotion happens only via deterministic name_variants rules
# (non-LLM corroboration) or an explicit owner correction — never from this table by count.


def _looks_email_backed_name_poor(preferred_name: str, identifier_values: set[str]) -> bool:
    """A person is a name-inference candidate when the preferred name is still identifier-shaped."""
    return _looks_like_identifier_label(preferred_name, identifier_values)


def enqueue_name_candidate(
    conn: sqlite3.Connection,
    canonical_id: str,
    evidence_ids: list[str],
    fingerprint: str,
    now: str,
    *,
    source: str,
) -> str | None:
    """Queue name-inference work for a person (idempotent by fingerprint). Returns id or None.

    A second call with the same ``(canonical_id, fingerprint)`` is a no-op — this is the
    unchanged-people skip. New evidence yields a new fingerprint → a fresh queued row.
    """
    candidate_id = str(uuid.uuid4())
    cur = conn.execute(
        """INSERT INTO name_candidates
               (id, canonical_id, fingerprint, evidence_ids, source, status,
                enqueued_at, created_at, updated_at)
           VALUES (?, ?, ?, ?, ?, 'queued', ?, ?, ?)
           ON CONFLICT(canonical_id, fingerprint) DO NOTHING""",
        (candidate_id, canonical_id, fingerprint, json.dumps(evidence_ids), source, now, now, now),
    )
    return candidate_id if cur.rowcount else None


def person_has_candidate_fingerprint(
    conn: sqlite3.Connection, canonical_id: str, fingerprint: str
) -> bool:
    """True when this exact (person, fingerprint) already has a candidate row (any status)."""
    row = conn.execute(
        "SELECT 1 FROM name_candidates WHERE canonical_id = ? AND fingerprint = ? LIMIT 1",
        (canonical_id, fingerprint),
    ).fetchone()
    return row is not None


def list_queued_name_candidates(conn: sqlite3.Connection, limit: int) -> list[dict[str, Any]]:
    """Return queued name-candidate rows in stable order (enqueued_at, canonical_id)."""
    rows = conn.execute(
        """SELECT id, canonical_id, fingerprint, evidence_ids
           FROM name_candidates WHERE status = 'queued'
           ORDER BY enqueued_at, canonical_id LIMIT ?""",
        (limit,),
    ).fetchall()
    return [
        {
            "id": r[0],
            "canonical_id": r[1],
            "fingerprint": r[2],
            "evidence_ids": _json_str_list(r[3]),
        }
        for r in rows
    ]


def record_name_candidate_result(
    conn: sqlite3.Connection,
    candidate_id: str,
    *,
    status: str,
    now: str,
    candidate_name: str | None = None,
    confidence: float | None = None,
    rationale_code: str | None = None,
    abstain_reason: str | None = None,
    run_id: str | None = None,
) -> None:
    """Write a perceiver result onto a queued candidate row (candidate-only, never canonical)."""
    conn.execute(
        """UPDATE name_candidates
           SET status = ?, candidate_name = ?, confidence = ?, rationale_code = ?,
               abstain_reason = ?, run_id = ?, observed_at = ?, updated_at = ?
           WHERE id = ?""",
        (
            status,
            candidate_name,
            confidence,
            rationale_code,
            abstain_reason,
            run_id,
            now,
            now,
            candidate_id,
        ),
    )


def mark_name_candidate_status(
    conn: sqlite3.Connection, candidate_id: str, status: str, now: str
) -> None:
    """Set the review status of a candidate row (e.g. 'accepted' after an owner correction)."""
    conn.execute(
        "UPDATE name_candidates SET status = ?, updated_at = ? WHERE id = ?",
        (status, now, candidate_id),
    )


def get_name_candidate(conn: sqlite3.Connection, candidate_id: str) -> dict[str, Any] | None:
    row = conn.execute(
        """SELECT id, canonical_id, fingerprint, evidence_ids, candidate_name, confidence,
                  rationale_code, abstain_reason, source, status, run_id, enqueued_at, observed_at
           FROM name_candidates WHERE id = ?""",
        (candidate_id,),
    ).fetchone()
    return _name_candidate_row(row) if row else None


def list_name_candidates(
    conn: sqlite3.Connection,
    *,
    status: str | None = None,
    canonical_id: str | None = None,
    limit: int | None = None,
) -> list[dict[str, Any]]:
    """List candidate rows (review surface). Filters by status/person; aggregate-safe fields."""
    clauses: list[str] = []
    params: list[Any] = []
    if status is not None:
        clauses.append("status = ?")
        params.append(status)
    if canonical_id is not None:
        clauses.append("canonical_id = ?")
        params.append(canonical_id)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    sql = (
        "SELECT id, canonical_id, fingerprint, evidence_ids, candidate_name, confidence, "
        "rationale_code, abstain_reason, source, status, run_id, enqueued_at, observed_at "
        f"FROM name_candidates {where} ORDER BY enqueued_at DESC, canonical_id"
    )
    if limit is not None:
        sql += " LIMIT ?"
        params.append(limit)
    return [_name_candidate_row(r) for r in conn.execute(sql, params).fetchall()]


def count_name_candidates_by_status(conn: sqlite3.Connection) -> dict[str, int]:
    """Aggregate candidate counts keyed by lifecycle status (queued/pending/accepted/…)."""
    rows = conn.execute("SELECT status, COUNT(*) FROM name_candidates GROUP BY status").fetchall()
    return {str(r[0]): int(r[1]) for r in rows}


def _name_candidate_row(row: Any) -> dict[str, Any]:
    return {
        "id": row[0],
        "canonical_id": row[1],
        "fingerprint": row[2],
        "evidence_ids": _json_str_list(row[3]),
        "candidate_name": row[4],
        "confidence": row[5],
        "rationale_code": row[6],
        "abstain_reason": row[7],
        "source": row[8],
        "status": row[9],
        "run_id": row[10],
        "enqueued_at": row[11],
        "observed_at": row[12],
    }


def select_name_poor_candidates(
    conn: sqlite3.Connection,
    *,
    limit: int,
    canonical_ids: list[str] | None = None,
) -> list[NameCandidateInput]:
    """Build compact, evidence-cited inputs for name-poor, email-backed, non-owner people.

    When ``canonical_ids`` is given, build inputs only for those people (the queue-drain path);
    otherwise scan all eligible name-poor people (the backfill/CLI path), stable-ordered and
    capped at ``limit``. Owner and display-named people are excluded. Every returned item has an
    email-family identifier and a stable fingerprint over identifier + evidence ids.
    """
    if canonical_ids is not None:
        rows = []
        for chunk in in_chunks(dict.fromkeys(canonical_ids)):
            rows.extend(
                conn.execute(
                    f"""SELECT id, preferred_name, created_at FROM persons
                        WHERE is_active = 1 AND is_owner = 0 AND id IN ({_marks(len(chunk))})""",
                    chunk,
                ).fetchall()
            )
        rows.sort(key=lambda row: (row[2], row[0]))
    else:
        rows = conn.execute(
            """SELECT id, preferred_name, created_at FROM persons
               WHERE is_active = 1 AND is_owner = 0
               ORDER BY created_at, id"""
        ).fetchall()

    inputs: list[NameCandidateInput] = []
    for person_id, preferred_name, created_at in rows:
        ident_rows = conn.execute(
            """SELECT identifier_type, value, normalized_value, source, observed_at
               FROM identifiers WHERE canonical_id = ?
               ORDER BY observed_at, seq""",
            (person_id,),
        ).fetchall()
        identifier_values = {str(r[1]).strip().lower() for r in ident_rows}
        if not _looks_email_backed_name_poor(str(preferred_name), identifier_values):
            continue
        email_rows = [r for r in ident_rows if str(r[0]) in EMAIL_FAMILY_IDENTIFIER_TYPES]
        if not email_rows:
            continue  # must be email-backed
        primary = email_rows[0]
        first_observed = _parse_stamp(primary[4]) or _parse_stamp(created_at) or datetime.now(UTC)
        evidence_ids = [str(r[2]) for r in email_rows]
        variants = [
            v["variant"]
            for v in get_name_variants(conn, str(person_id))
            if v.get("source") != LLM_NAME_INFERENCE_SOURCE
        ]
        fingerprint = name_candidate_fingerprint([str(r[2]) for r in email_rows], evidence_ids)
        inputs.append(
            NameCandidateInput(
                canonical_id=str(person_id),
                identifier_type=str(primary[0]),
                identifier_value=str(primary[1]),
                source=str(primary[3]),
                first_observed_at=first_observed,
                evidence_ids=evidence_ids,
                display_variants=variants[:8],
                signature_name_lines=[],
                summary_snippets=[],
                fingerprint=fingerprint,
            )
        )
        if canonical_ids is None and len(inputs) >= limit:
            break
    return inputs


def _parse_stamp(raw: Any) -> datetime | None:
    if not raw:
        return None
    try:
        parsed = datetime.fromisoformat(str(raw))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


# ── Merge candidates ──────────────────────────────────────────────────────────

# Unit-separator joins the stable-ordered pair into a single canonical key. Order-independent:
# canonical_pair_key(a, b) == canonical_pair_key(b, a), so {a,b} and {b,a} collide under the
# UNIQUE index — one dedup lookup, never a bidirectional-OR scan.
_PAIR_KEY_SEP = "\x1f"


def canonical_pair_key(a_canonical_id: str, b_canonical_id: str) -> str:
    """Stable order-independent key for an unordered canonical-id pair (min\x1fmax)."""
    lo, hi = sorted((a_canonical_id, b_canonical_id))
    return f"{lo}{_PAIR_KEY_SEP}{hi}"


# Insert a merge candidate idempotently on the canonical pair key (query-plan gated by E080).
# INSERT OR IGNORE dedups on idx_merge_candidates_pair (UNIQUE on canonical_pair_key) — a single
# index lookup, order-independent, replacing the old bidirectional-OR `SCAN merge_candidates`.
INSERT_MERGE_CANDIDATE_SQL = """INSERT OR IGNORE INTO merge_candidates
    (id, a_canonical_id, b_canonical_id, score, reasons, status,
     canonical_pair_key, created_at, updated_at)
    VALUES (?, ?, ?, ?, ?, 'pending', ?, ?, ?)"""

# Existence probe on the canonical pair key — a single UNIQUE-index lookup (never a table scan).
CANDIDATE_PAIR_EXISTS_SQL = "SELECT 1 FROM merge_candidates WHERE canonical_pair_key = ?"


def _migrate_merge_candidate_canonical_pair_key(conn: sqlite3.Connection) -> None:
    """Add + backfill canonical_pair_key, dedupe pre-existing duplicate pairs, index it.

    Idempotent and guarded on table existence. Order matters: add the column, backfill every row,
    deterministically delete duplicate-pair rows (keep highest score, then earliest created_at),
    THEN create the UNIQUE index — creating it before the dedupe would raise on a store that already
    holds a duplicate pair. Rebuildable derived table (RZI-010): dropping a duplicate loses nothing.
    """
    exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'merge_candidates'",
    ).fetchone()
    if exists is None:
        return
    BaseDB.add_column_if_missing(conn, "merge_candidates", "canonical_pair_key", "TEXT")
    # Backfill any row missing the key (new column on an existing DB, or a legacy NULL).
    for row in conn.execute(
        "SELECT id, a_canonical_id, b_canonical_id FROM merge_candidates "
        "WHERE canonical_pair_key IS NULL OR canonical_pair_key = ''",
    ).fetchall():
        conn.execute(
            "UPDATE merge_candidates SET canonical_pair_key = ? WHERE id = ?",
            (canonical_pair_key(str(row[1]), str(row[2])), str(row[0])),
        )
    # Deterministically dedupe pre-existing duplicate pairs BEFORE the UNIQUE index: keep the
    # highest score, tiebreak earliest created_at, then id — delete the rest.
    doomed = [
        str(r[0])
        for r in conn.execute(
            """
            SELECT id FROM (
                SELECT id,
                       ROW_NUMBER() OVER (
                           PARTITION BY canonical_pair_key
                           ORDER BY score DESC, created_at ASC, id ASC
                       ) AS rn
                FROM merge_candidates
                WHERE canonical_pair_key IS NOT NULL AND canonical_pair_key <> ''
            )
            WHERE rn > 1
            """,
        ).fetchall()
    ]
    for chunk in in_chunks(doomed):
        conn.execute(f"DELETE FROM merge_candidates WHERE id IN ({_marks(len(chunk))})", chunk)
    conn.executescript(
        """
        CREATE UNIQUE INDEX IF NOT EXISTS idx_merge_candidates_pair
            ON merge_candidates(canonical_pair_key);
        CREATE INDEX IF NOT EXISTS idx_merge_candidates_b ON merge_candidates(b_canonical_id);
        CREATE INDEX IF NOT EXISTS idx_merge_candidates_status_score
            ON merge_candidates(status, score);
        """
    )


def _migrate_identity_projection_replay_columns(conn: sqlite3.Connection) -> None:
    """Add the replay-contract columns + indexes to identity_projection_state.

    Idempotent and guarded on table existence. Legacy rows keep NULL
    ``input_digest``/``projection_version`` — the replay classifier treats NULL as STALE (never a
    fresh hit), so a pre-contract row is reprocessed exactly once and then stamped. The digest
    index makes replay hit-testing an index probe (E080 recurrence class: no hot idempotency /
    existence lookup may full-scan the encrypted store); the canonical index makes correction-time
    repoint/invalidation bounded.
    """
    exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'identity_projection_state'",
    ).fetchone()
    if exists is None:
        return
    BaseDB.add_column_if_missing(conn, "identity_projection_state", "input_digest", "TEXT")
    BaseDB.add_column_if_missing(conn, "identity_projection_state", "projection_version", "INTEGER")
    BaseDB.add_column_if_missing(
        conn, "identity_projection_state", "replay_hits", "INTEGER NOT NULL DEFAULT 0"
    )
    BaseDB.add_column_if_missing(
        conn, "identity_projection_state", "resolve_count", "INTEGER NOT NULL DEFAULT 1"
    )
    BaseDB.add_column_if_missing(conn, "identity_projection_state", "last_replayed_at", "TEXT")
    conn.executescript(
        """
        CREATE INDEX IF NOT EXISTS idx_identity_projection_input_digest
            ON identity_projection_state(input_digest);
        CREATE INDEX IF NOT EXISTS idx_identity_projection_canonical
            ON identity_projection_state(canonical_id);
        """
    )


def insert_merge_candidate(
    conn: sqlite3.Connection,
    candidate_id: str,
    a_canonical_id: str,
    b_canonical_id: str,
    score: float,
    reasons: Mapping[str, Any],
    now: str,
) -> bool:
    """Insert a pending merge candidate idempotently on its canonical pair key.

    Returns True if a new row was inserted, False if the pair already existed (the ``INSERT OR
    IGNORE`` collided on idx_merge_candidates_pair). Order-independent: {a,b} and {b,a} dedupe.
    """
    cursor = conn.execute(
        INSERT_MERGE_CANDIDATE_SQL,
        (
            candidate_id,
            a_canonical_id,
            b_canonical_id,
            score,
            json.dumps(reasons),
            canonical_pair_key(a_canonical_id, b_canonical_id),
            now,
            now,
        ),
    )
    return cursor.rowcount > 0


def held_self_claim(conn: sqlite3.Connection, owner_id: str, source: str) -> str | None:
    """The live record a source's earlier self-stamp was held on, awaiting the owner's answer.

    A self-stamp that could not be proven to be the owner parks its record beside the owner as
    a review pair. The same source's next stamp belongs on that same record, whatever the
    owner answered since, so one unanswered claim never becomes one stray record per sync.
    """
    row = conn.execute(
        """SELECT p.id FROM merge_candidates mc
           JOIN persons p ON p.id = CASE WHEN mc.a_canonical_id = ?
                                         THEN mc.b_canonical_id ELSE mc.a_canonical_id END
           WHERE ? IN (mc.a_canonical_id, mc.b_canonical_id)
             AND json_extract(mc.reasons, '$.owner_stamp_blocked') = ?
             AND p.is_active = 1 AND p.forgotten_at IS NULL
           ORDER BY mc.created_at ASC, mc.rowid ASC LIMIT 1""",
        (owner_id, owner_id, source),
    ).fetchone()
    return str(row[0]) if row is not None else None


def list_pending_merge_candidates(
    conn: sqlite3.Connection,
    limit: int = 200,
    exclude_canonical_id: str | None = None,
    only_adjudication_eligible: bool = False,
) -> list[dict[str, Any]]:
    """Pending merge candidates in drain order: never-attempted first, then rotation.

    ``updated_at`` bumps whenever a candidate gains evidence (a re-encounter rescore), so
    never-attempted candidates order by interaction recency (first-run-critical-path D3).
    ``attempted_at`` is the DURABLE continuation cursor (RZI-037 clause 3): a candidate the
    drain already deep-dived — even one that stayed pending as ambiguous — rotates to the
    back (least-recently-attempted first), so a bounded batch converges over the whole set
    across ticks instead of the freshest head monopolizing every batch.
    """
    # ``exclude_canonical_id`` (the drain passes the OWNER): exclusion happens IN the scan,
    # not after it — a bounded post-scan filter lets a wall of owner-paired candidates fill
    # the scan window and starve every eligible candidate behind it (2026-09-05 audit).
    # ``only_adjudication_eligible`` (the drain): a candidate is due exactly when it has
    # never been attempted OR gained evidence since its last attempt (updated_at bumps on a
    # re-encounter rescore). An attempted-and-unchanged ambiguous candidate is NOT re-dived —
    # the drain converges and stops instead of re-spending model budget every cooldown.
    eligible = (
        "AND (attempted_at IS NULL OR attempted_at < "
        "CASE WHEN updated_at <> '' THEN updated_at ELSE created_at END) "
        if only_adjudication_eligible
        else ""
    )
    rows = conn.execute(
        f"""SELECT id, a_canonical_id, b_canonical_id, score, status, created_at, updated_at,
                  attempted_at
           FROM merge_candidates WHERE status = 'pending'
             AND (:excl IS NULL OR (a_canonical_id <> :excl AND b_canonical_id <> :excl))
             {eligible}
           ORDER BY (attempted_at IS NOT NULL) ASC,
                    attempted_at ASC,
                    CASE WHEN updated_at <> '' THEN updated_at ELSE created_at END DESC,
                    id ASC
           LIMIT :lim""",
        {"excl": exclude_canonical_id, "lim": int(limit)},
    ).fetchall()
    return [
        {
            "id": r[0],
            "a_canonical_id": r[1],
            "b_canonical_id": r[2],
            "score": r[3],
            "status": r[4],
            "created_at": r[5],
            "updated_at": r[6],
        }
        for r in rows
    ]


def get_merge_candidate(
    conn: sqlite3.Connection,
    candidate_id: str,
) -> dict[str, Any] | None:
    row = conn.execute(
        """SELECT id, a_canonical_id, b_canonical_id, score, reasons, status, created_at,
                  evidence_log, re_evaluated_at, veto_reason
           FROM merge_candidates WHERE id = ?""",
        (candidate_id,),
    ).fetchone()
    if row is None:
        return None
    return {
        "id": row[0],
        "a_canonical_id": row[1],
        "b_canonical_id": row[2],
        "score": row[3],
        "reasons": json.loads(row[4]) if row[4] else {},
        "status": row[5],
        "created_at": row[6],
        "evidence_log": json.loads(row[7]) if row[7] else [],
        "re_evaluated_at": row[8],
        "veto_reason": row[9],
    }


def update_candidate_status(conn: sqlite3.Connection, candidate_id: str, status: str) -> None:
    conn.execute(
        "UPDATE merge_candidates SET status = ? WHERE id = ?",
        (status, candidate_id),
    )


def reopen_candidate(conn: sqlite3.Connection, candidate_id: str, status: str) -> None:
    """Put a review question back to its pre-merge status, without the carried veto reason."""
    conn.execute(
        "UPDATE merge_candidates SET status = ?, veto_reason = NULL WHERE id = ?",
        (status, candidate_id),
    )


def candidate_pair_exists(
    conn: sqlite3.Connection,
    a_canonical_id: str,
    b_canonical_id: str,
) -> bool:
    """Return True if a candidate row exists for this unordered pair.

    Probes the canonical pair key under idx_merge_candidates_pair — a single UNIQUE-index lookup,
    order-independent, never a `SCAN merge_candidates` (E080).
    """
    row = conn.execute(
        CANDIDATE_PAIR_EXISTS_SQL,
        (canonical_pair_key(a_canonical_id, b_canonical_id),),
    ).fetchone()
    return row is not None


def get_pending_candidates(
    conn: sqlite3.Connection, status: str = "pending"
) -> list[dict[str, Any]]:
    # Review order: "this looks like you" (the owner's own name at the owner's own mail domain)
    # first, then by score, then by id so equal scores list in a stable order.
    # Open questions only. Liveness is a TERMINAL-STATUS contract, not a read filter: every
    # merge / owner-fold / forget retires the absorbed person's open questions at the source
    # (``supersede_candidates_for``) and ``supersede_dead_candidates`` repairs legacy rows, so
    # every reader (queue, count, drain, stuck report) agrees on ``status = 'pending'``.
    rows = conn.execute(
        """SELECT id, a_canonical_id, b_canonical_id, score, reasons, status, created_at
           FROM merge_candidates
           WHERE status = ?
           ORDER BY COALESCE(json_extract(reasons, '$.looks_like_owner'), 0) DESC,
                    score DESC, id ASC""",
        (status,),
    ).fetchall()
    return [
        {
            "id": r[0],
            "a_canonical_id": r[1],
            "b_canonical_id": r[2],
            "score": r[3],
            "reasons": json.loads(r[4]) if r[4] else {},
            "status": r[5],
            "created_at": r[6],
        }
        for r in rows
    ]


_OPEN_CANDIDATE_STATUSES = ("pending", "asked")


def is_live_person(conn: sqlite3.Connection, canonical_id: str) -> bool:
    """True when the person row exists, is active (not merged away), and is not forgotten."""
    row = conn.execute(
        "SELECT 1 FROM persons WHERE id = ? AND COALESCE(is_active, 1) = 1",
        (canonical_id,),
    ).fetchone()
    return row is not None and not is_person_forgotten(conn, canonical_id)


def _live_person_sql(alias: str = "p") -> str:
    """SQL twin of :func:`is_live_person` for set queries: active (not merged away), not forgotten.

    Report/dupe queries over ``persons`` must use it — a merged-away or forgotten row is not a
    distinct person, so surfacing it is a false finding (and re-surfaces a forgotten person).
    """
    return f"COALESCE({alias}.is_active, 1) = 1 AND {alias}.forgotten_at IS NULL"


def supersede_candidates_for(
    conn: sqlite3.Connection, canonical_id: str, *, survivor: str | None = None
) -> int:
    """Retire every open merge question naming a person who just stopped being a distinct live
    person (merged away, folded into the owner, or forgotten).

    The question was about a record that no longer exists on its own; leaving it open renders a
    dead record in review and crashes an accept (the winner/loser lookup finds one row). The
    ``{canonical_id, survivor}`` pair itself is left for the merging caller to resolve (it records
    ``merged``/``accepted`` with its own evidence). Returns the number of questions retired.
    """
    params: list[str] = [canonical_id, canonical_id]
    keep_pair = ""
    if survivor is not None:
        keep_pair = " AND COALESCE(canonical_pair_key, '') <> ?"
        params.append(canonical_pair_key(canonical_id, survivor))
    cur = conn.execute(
        "UPDATE merge_candidates SET status = 'superseded' "
        f"WHERE status IN {_OPEN_CANDIDATE_STATUSES} "
        "AND (a_canonical_id = ? OR b_canonical_id = ?)" + keep_pair,
        params,
    )
    return cur.rowcount


def supersede_dead_candidates(conn: sqlite3.Connection) -> int:
    """Repair: retire open merge questions whose either side is missing, inactive, or forgotten.

    Rebuild-of-derived-state for rows left open before merges retired them at the source
    (merge_candidates is DERIVED). Idempotent; guarded on both tables existing.
    """
    tables = {
        str(r[0])
        for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' "
            "AND name IN ('persons', 'merge_candidates')"
        ).fetchall()
    }
    if tables != {"persons", "merge_candidates"}:
        return 0
    live = "SELECT 1 FROM persons p WHERE p.id = {col} AND COALESCE(p.is_active, 1) = 1"
    cur = conn.execute(
        "UPDATE merge_candidates SET status = 'superseded' "
        f"WHERE status IN {_OPEN_CANDIDATE_STATUSES} "
        f"AND (NOT EXISTS ({live.format(col='merge_candidates.a_canonical_id')}) "
        f"OR NOT EXISTS ({live.format(col='merge_candidates.b_canonical_id')}))"
    )
    retired = cur.rowcount
    for forgotten_id in get_forgotten_ids(conn):
        retired += supersede_candidates_for(conn, forgotten_id)
    return retired


def count_pending_candidates(conn: sqlite3.Connection) -> int:
    row = conn.execute(
        "SELECT COUNT(*) FROM merge_candidates WHERE status = 'pending'",
    ).fetchone()
    return row[0] if row else 0


def count_veto_pairs(conn: sqlite3.Connection) -> int:
    row = conn.execute("SELECT COUNT(*) FROM veto_pairs").fetchone()
    return row[0] if row else 0


def reopen_unbacked_merged_candidates(conn: sqlite3.Connection) -> int:
    """Return to review every ``merged`` candidate that no merge ever backed.

    Ingest used to mark a pending pair ``merged`` when a later record carried a value both
    people held, without merging them. Such a row names two people who are both still live
    and has no merge event between them. It goes back to ``pending`` — unless the owner has
    already vetoed the pair, which is their decision and stays as it is. Idempotent. Does NOT
    commit: the caller owns the transaction.
    """
    live = _live_person_sql
    cursor = conn.execute(
        f"""UPDATE merge_candidates SET status = 'pending'
            WHERE status = 'merged'
              AND EXISTS (SELECT 1 FROM persons a
                          WHERE a.id = merge_candidates.a_canonical_id AND {live("a")})
              AND EXISTS (SELECT 1 FROM persons b
                          WHERE b.id = merge_candidates.b_canonical_id AND {live("b")})
              AND NOT EXISTS (
                  SELECT 1 FROM merge_log m
                  WHERE (m.merged_from_canonical_id = merge_candidates.a_canonical_id
                         AND m.merged_into_canonical_id = merge_candidates.b_canonical_id)
                     OR (m.merged_from_canonical_id = merge_candidates.b_canonical_id
                         AND m.merged_into_canonical_id = merge_candidates.a_canonical_id))
              AND NOT EXISTS (
                  SELECT 1 FROM veto_pairs v
                  WHERE v.a_canonical_id = min(merge_candidates.a_canonical_id,
                                               merge_candidates.b_canonical_id)
                    AND v.b_canonical_id = max(merge_candidates.a_canonical_id,
                                               merge_candidates.b_canonical_id))"""
    )
    return int(cursor.rowcount)


def append_candidate_evidence(
    conn: sqlite3.Connection,
    candidate_id: str,
    entry: dict[str, Any],
    new_score: float,
) -> None:
    """JSON-append one evidence entry to evidence_log; update score and re_evaluated_at."""
    row = conn.execute(
        "SELECT evidence_log FROM merge_candidates WHERE id = ?",
        (candidate_id,),
    ).fetchone()
    existing: list[dict[str, Any]] = json.loads(row[0]) if row and row[0] else []
    existing.append(entry)
    conn.execute(
        """UPDATE merge_candidates
           SET evidence_log = ?, score = ?, re_evaluated_at = ?
           WHERE id = ?""",
        (json.dumps(existing), new_score, entry.get("ts", ""), candidate_id),
    )


def veto_pair(
    conn: sqlite3.Connection,
    a_canonical_id: str,
    b_canonical_id: str,
    reason: str,
    now: str,
    *,
    origin: str | None = None,
    vetoed_at: str | None = None,
) -> None:
    """Insert canonical-ordering veto into veto_pairs; mark any pending candidates as vetoed.

    ``origin`` stays ``None`` for a veto asserted on this pair (it replaces a carried one and
    is never removed by an undo); a merge passes :data:`VETO_ORIGIN_MERGE` for a veto it
    carries over from the absorbed person. ``vetoed_at`` defaults to ``now``; a rebuild
    re-binding an earlier decision passes the time the decision was made.
    """
    min_id, max_id = sorted((a_canonical_id, b_canonical_id))
    stamp = now  # the operation's injected time, never the wall clock
    conn.execute(
        "INSERT OR REPLACE INTO veto_pairs"
        " (a_canonical_id, b_canonical_id, vetoed_at, reason, created_at, updated_at, origin)"
        " VALUES (?, ?, ?, ?, ?, ?, ?)",
        (min_id, max_id, vetoed_at or now, reason, stamp, stamp, origin),
    )
    conn.execute(
        """UPDATE merge_candidates
           SET status = 'vetoed', veto_reason = ?, updated_at = ?
           WHERE canonical_pair_key = ?""",
        (reason, stamp, canonical_pair_key(min_id, max_id)),
    )


def is_pair_vetoed(
    conn: sqlite3.Connection,
    a_canonical_id: str,
    b_canonical_id: str,
) -> bool:
    """True if the owner declared this pair distinct.

    Either the canonical pair is in ``veto_pairs``, or the two people hold identity keys a
    distinct-person decision was bound to (:func:`record_key_veto`). The second form is what
    keeps a decision standing when a projection rebuild re-creates both people under new
    canonical IDs: the keys are the same, so the replay cannot merge them automatically.
    """
    min_id, max_id = sorted((a_canonical_id, b_canonical_id))
    row = conn.execute(
        "SELECT 1 FROM veto_pairs WHERE a_canonical_id = ? AND b_canonical_id = ?",
        (min_id, max_id),
    ).fetchone()
    return row is not None or bool(key_veto_reasons(conn, min_id, max_id, limit=1))


# ── Key-bound vetoes (survive a projection rebuild) ───────────────────────────
#
# ``veto_pairs`` names canonical IDs, and a projection rebuild mints new ones. A distinct-person
# decision is therefore also bound to stable evidence: every identity key one side holds against
# every identity key the other holds, stored in ``merge_veto`` as ``key:<type>:<normalized>``
# source items (address-book cards keep their own bare card-ID rows). Shared attributes (an
# employer, a title, a web page) identify nobody and are never used as keys.

_VETO_KEY_PREFIX = "key:"
_VETO_KEY_SQL = (
    "'" + _VETO_KEY_PREFIX + "' || CASE WHEN {x}.identifier_type IN ("
    + ", ".join(f"'{name}'" for name in EMAIL_FAMILY_IDENTIFIER_TYPES)
    + ") THEN 'email' ELSE {x}.identifier_type END || ':' || {x}.normalized_value"
)
_VETO_KEY_ROWS_SQL = (
    "{x}.valid_until IS NULL AND {x}.identifier_type NOT IN "
    "('apple_contact_id', 'org', 'job_title', 'department', 'url')"
)


def veto_keys(conn: sqlite3.Connection, canonical_id: str) -> list[str]:
    """The identity keys a distinct-person decision about this person is bound to."""
    rows = conn.execute(
        f"SELECT DISTINCT {_VETO_KEY_SQL.format(x='i')} FROM identifiers i "
        f"WHERE i.canonical_id = ? AND {_VETO_KEY_ROWS_SQL.format(x='i')} ORDER BY 1",
        (canonical_id,),
    ).fetchall()
    return [str(row[0]) for row in rows]


def record_key_veto(conn: sqlite3.Connection, a_id: str, b_id: str, reason: str, now: str) -> None:
    """Bind a distinct-person decision to the identity keys each side holds right now."""
    b_keys = veto_keys(conn, b_id)
    for a_key in veto_keys(conn, a_id):
        for b_key in b_keys:
            insert_veto_pair(conn, a_key, b_key, now, reason)


def key_veto_reasons(
    conn: sqlite3.Connection, a_id: str, b_id: str, *, limit: int = -1
) -> list[str]:
    """Reasons of the key-bound vetoes standing between these two people (either direction)."""
    sql = (
        "SELECT v.reason FROM identifiers x "
        f"JOIN merge_veto v ON v.a_source_item_id = {_VETO_KEY_SQL.format(x='x')} "
        f"JOIN identifiers y ON v.b_source_item_id = {_VETO_KEY_SQL.format(x='y')} "
        f"WHERE x.canonical_id = ? AND y.canonical_id = ? AND {_VETO_KEY_ROWS_SQL.format(x='x')} "
        f"AND {_VETO_KEY_ROWS_SQL.format(x='y')} ORDER BY v.seq LIMIT ?"
    )
    reasons: list[str] = []
    for first, second in ((a_id, b_id), (b_id, a_id)):
        reasons.extend(str(row[0] or "rejected") for row in conn.execute(sql, (first, second, limit)))
    return reasons


def rebind_key_vetoes(conn: sqlite3.Connection, now: str) -> dict[str, int]:
    """After a projection rebuild: put each key-bound veto back on the people who hold its keys.

    Returns counts: ``bound`` (a canonical veto was written for the rebuilt pair), ``unbound``
    (a key has no holder now, so there is nobody to bind it to yet; the key-bound veto still
    applies whenever one appears) and ``same_person`` (both keys ended up on one record, so the
    decision could not be honoured by the replay and needs the owner).
    """
    counts = {"bound": 0, "unbound": 0, "same_person": 0}
    rows = conn.execute(
        "SELECT a_source_item_id, b_source_item_id, vetoed_at, reason FROM merge_veto "
        "WHERE a_source_item_id LIKE ? ORDER BY seq",
        (_VETO_KEY_PREFIX + "%",),
    ).fetchall()
    for a_key, b_key, vetoed_at, reason in rows:
        holders = [
            open_identifier_holder(conn, *str(key)[len(_VETO_KEY_PREFIX) :].split(":", 1))
            for key in (a_key, b_key)
        ]
        a_holder, b_holder = holders
        if a_holder is None or b_holder is None:
            counts["unbound"] += 1
        elif a_holder == b_holder:
            counts["same_person"] += 1
        elif get_veto_pair(conn, a_holder, b_holder) is None:
            veto_pair(
                conn, a_holder, b_holder, str(reason or "rejected"), now, vetoed_at=str(vetoed_at)
            )
            counts["bound"] += 1
    return counts


def person_pair_blocked(conn: sqlite3.Connection, a_id: str, b_id: str) -> bool:
    """Check both canonical and source-contact vetoes."""
    return is_pair_vetoed(conn, a_id, b_id) or check_veto(
        conn, get_apple_contact_ids(conn, a_id), get_apple_contact_ids(conn, b_id)
    )


def record_person_veto(
    conn: sqlite3.Connection, a_id: str, b_id: str, reason: str, now: str
) -> None:
    """Protect a distinct-person assertion across canonical and source-record lookups.

    A veto that stands on the pair only because a merge carried it over becomes the owner's
    own here, so undoing that merge no longer removes it.
    """
    if get_veto_pair(conn, a_id, b_id) is None or veto_is_carried(conn, a_id, b_id):
        veto_pair(conn, a_id, b_id, reason, now)
    for a_contact in get_apple_contact_ids(conn, a_id):
        for b_contact in get_apple_contact_ids(conn, b_id):
            insert_veto_pair(conn, a_contact, b_contact, now, reason)
    record_key_veto(conn, a_id, b_id, reason, now)
    invalidate_identity_projections_for_canonicals(conn, [a_id, b_id])


def carry_person_vetoes(
    conn: sqlite3.Connection, winner: str, loser: str, now: str
) -> tuple[list[tuple[str, str]], list[str]]:
    """Keep existing veto history and extend the loser’s exclusions to its survivor.

    Returns the ``(other_canonical_id, reason)`` vetoes newly placed on the survivor, and
    every ``other_canonical_id`` the loser was vetoed against: the survivor's veto against
    each of those is supported by this merge for as long as the merge stands, whether or not
    the row had to be written.
    """
    rows = conn.execute(
        "SELECT CASE WHEN a_canonical_id = ? THEN b_canonical_id ELSE a_canonical_id END, "
        "reason FROM veto_pairs WHERE a_canonical_id = ? OR b_canonical_id = ? "
        "ORDER BY a_canonical_id, b_canonical_id",
        (loser, loser, loser),
    ).fetchall()
    carried: list[tuple[str, str]] = []
    inherited: list[str] = []
    for other, reason in rows:
        if other == winner:
            continue
        inherited.append(str(other))
        if get_veto_pair(conn, winner, other) is None:
            veto_pair(conn, winner, other, reason, now, origin=VETO_ORIGIN_MERGE)
            carried.append((str(other), str(reason)))
    return carried, inherited


def pair_veto_reasons(conn: sqlite3.Connection, a_id: str, b_id: str) -> list[str]:
    """Why this pair is blocked: canonical-level and source-record veto reasons, de-duplicated."""
    min_id, max_id = sorted((a_id, b_id))
    reasons = [
        str(row[0])
        for row in conn.execute(
            "SELECT reason FROM veto_pairs WHERE a_canonical_id = ? AND b_canonical_id = ?",
            (min_id, max_id),
        )
    ]
    a_cards, b_cards = get_apple_contact_ids(conn, a_id), get_apple_contact_ids(conn, b_id)
    for a_card in a_cards:
        for b_card in b_cards:
            reasons.extend(
                str(row[0] or "rejected")
                for row in conn.execute(
                    """SELECT reason FROM merge_veto
                       WHERE (a_source_item_id = ? AND b_source_item_id = ?)
                          OR (a_source_item_id = ? AND b_source_item_id = ?)""",
                    (a_card, b_card, b_card, a_card),
                )
            )
    reasons.extend(key_veto_reasons(conn, a_id, b_id))
    return list(dict.fromkeys(reasons))


#: Shortest canonical-ID prefix accepted as a reference: one full UUID block. Shorter hex strings
#: are ordinary words ("Ada", "Abe", "Ed") and must never resolve to a random person.
MIN_ID_PREFIX = 8


def find_live_person_id(conn: sqlite3.Connection, prefix: str) -> str | None:
    """Resolve a literal UUID prefix (at least one full block) among active records."""
    prefix = prefix.lower()
    if len(prefix) < MIN_ID_PREFIX or any(char not in "0123456789abcdef-" for char in prefix):
        return None
    rows = conn.execute(
        "SELECT id FROM persons WHERE id LIKE ? AND COALESCE(is_active, 1) = 1 "
        "AND forgotten_at IS NULL LIMIT 2",
        (prefix + "%",),
    ).fetchall()
    return str(rows[0][0]) if len(rows) == 1 else None


_NAME_KEYS_CTE = """
    WITH RECURSIVE owner_aliases(canonical_id, variant) AS (
        SELECT entity_canonical_id, new_value FROM corrections
        WHERE correction_type = 'owner_fact' AND field = 'alias'
        UNION
        SELECT m.merged_into_canonical_id, a.variant FROM owner_aliases a
        JOIN merge_log m ON m.merged_from_canonical_id = a.canonical_id
        WHERE COALESCE(m.merge_type, '') NOT IN ('split', 'undo', 'rebuild')
          AND NOT EXISTS (SELECT 1 FROM merge_log u WHERE u.undoes_seq = m.seq)
    ), names AS (
        SELECT canonical_id, variant, observed_count FROM name_variants
        UNION ALL
        SELECT canonical_id, variant, 1 FROM owner_aliases
    )
"""


def _fold(value: str | None) -> str | None:
    return value.strip().casefold() if value is not None else None


def _register_fold(conn: sqlite3.Connection) -> None:
    """SQLite's LOWER() folds ASCII only; name matching needs full Unicode case folding."""
    conn.create_function("uc_fold", 1, _fold, deterministic=True)


def find_live_ids_by_name_variant(
    conn: sqlite3.Connection, text: str, *, exact: bool, limit: int
) -> list[str]:
    """Live people whose observed name variants or owner aliases match ``text``.

    ``exact`` compares case-insensitively for equality; otherwise substring. Aliases follow the
    merge log to the surviving person. Ordered by how often the variant was observed.
    """
    key = _fold(text)
    if not key:
        return []
    _register_fold(conn)
    # instr(), not LIKE: '%' and '_' in a name are literal characters, not wildcards.
    match = "uc_fold(n.variant) = ?" if exact else "instr(uc_fold(n.variant), ?) > 0"
    rows = conn.execute(
        _NAME_KEYS_CTE
        + f"""
        SELECT n.canonical_id, MAX(n.observed_count) AS observed
        FROM names n JOIN persons p ON p.id = n.canonical_id
        WHERE {match}
          AND {_live_person_sql()}
        GROUP BY n.canonical_id
        ORDER BY observed DESC, n.canonical_id ASC
        LIMIT ?""",
        (key, limit),
    ).fetchall()
    return [str(row[0]) for row in rows]


def find_live_ids_by_exact_name(conn: sqlite3.Connection, name: str, limit: int = 25) -> list[str]:
    """Live people whose preferred name, a name variant, or an owner alias equals ``name``."""
    key = _fold(name)
    if not key:
        return []
    _register_fold(conn)
    by_name = [
        str(row[0])
        for row in conn.execute(
            f"SELECT p.id FROM persons p WHERE uc_fold(p.preferred_name) = ? "
            f"AND {_live_person_sql()} ORDER BY p.created_at, p.id LIMIT ?",
            (key, limit),
        )
    ]
    by_variant = find_live_ids_by_name_variant(conn, key, exact=True, limit=limit)
    return list(dict.fromkeys([*by_name, *by_variant]))[:limit]


def _lookup_fold(value: str | None) -> str:
    if value is None:
        return ""
    decomposed = unicodedata.normalize("NFD", value.strip().casefold())
    return "".join(char for char in decomposed if not unicodedata.combining(char))


def _lookup_first_name(value: str | None) -> str:
    return _lookup_fold(HumanName(value).first) if value else ""


def find_live_people_by_lookup_name(
    conn: sqlite3.Connection, name: str, limit: int
) -> list[tuple[str, str]]:
    """Match whole names, aliases and first names for the read-only person lookup."""
    key = _lookup_fold(name)
    if not key:
        return []
    conn.create_function("uc_lookup_fold", 1, _lookup_fold, deterministic=True)
    conn.create_function("uc_lookup_first", 1, _lookup_first_name, deterministic=True)
    rows = conn.execute(
        _NAME_KEYS_CTE
        + f""", lookup_names AS (
            SELECT canonical_id, variant FROM names
            UNION ALL
            SELECT id, preferred_name FROM persons
        )
        SELECT DISTINCT p.id, p.preferred_name
        FROM lookup_names n JOIN persons p ON p.id = n.canonical_id
        WHERE {_live_person_sql()} AND instr(uc_lookup_fold(n.variant), ?) > 0
          AND (uc_lookup_fold(n.variant) = ? OR uc_lookup_first(n.variant) = ?)
        ORDER BY p.created_at, p.id LIMIT ?""",
        (key, key, key, limit),
    )
    return [(row[0], row[1]) for row in rows]


def find_live_people_by_lookup_identifier(
    conn: sqlite3.Connection, keys: Mapping[str, str], *, as_of: str, limit: int
) -> list[tuple[str, str]]:
    """Find live holders of matching keys without changing stored identifier equivalence."""
    conn.create_function("uc_lookup_fold", 1, _lookup_fold, deterministic=True)
    probes = [(kind, key) for kind, value in keys.items() if (key := _lookup_fold(value))]
    if not probes:
        return []
    values = ", ".join("(?, ?)" for _ in probes)
    rows = conn.execute(
        f"""WITH probes(kind, folded_key) AS (VALUES {values})
        SELECT DISTINCT p.id, p.preferred_name
        FROM probes q JOIN identifiers i ON i.identifier_type = q.kind
            AND uc_lookup_fold(i.normalized_value) = q.folded_key
        JOIN persons p ON p.id = i.canonical_id
        WHERE {_live_person_sql()} AND {_AS_OF_PREDICATE}
        ORDER BY p.created_at, p.id LIMIT ?""",
        (*[value for probe in probes for value in probe], as_of, as_of, limit),
    )
    return [(row[0], row[1]) for row in rows]


def read_owner_facts(conn: sqlite3.Connection, person_id: str) -> list[dict[str, Any]]:
    """Read assertions on this person and canonical IDs merged into them."""
    rows = conn.execute(
        """
        WITH RECURSIVE lineage(id) AS (
            SELECT ?
            UNION
            SELECT m.merged_from_canonical_id FROM merge_log m
            JOIN lineage l ON m.merged_into_canonical_id = l.id
            WHERE COALESCE(m.merge_type, '') NOT IN ('split', 'undo', 'rebuild')
              AND NOT EXISTS (SELECT 1 FROM merge_log u WHERE u.undoes_seq = m.seq)
        )
        SELECT correction_id, entity_canonical_id, entity_b_canonical_id, field, new_value,
               reason, source, applied_at FROM corrections
        WHERE correction_type = 'owner_fact'
          AND (entity_canonical_id IN lineage OR entity_b_canonical_id IN lineage)
        ORDER BY rowid
        """,
        (person_id,),
    ).fetchall()
    keys = (
        "correction_id", "person_id", "other_person_id", "kind", "value",
        "reason", "source", "applied_at",
    )
    return [dict(zip(keys, row, strict=True)) for row in rows]


# ── FTS ───────────────────────────────────────────────────────────────────────


def update_fts(
    conn: sqlite3.Connection,
    canonical_id: str,
    preferred_name: str,
    identifier_values: str,
    fts_available: bool,
) -> None:
    """Update FTS5 index entry for a person. No-op if FTS unavailable."""
    if not fts_available:
        return
    try:
        conn.execute("DELETE FROM persons_fts WHERE canonical_id = ?", (canonical_id,))
        conn.execute(
            "INSERT INTO persons_fts"
            " (canonical_id, preferred_name, identifier_values) VALUES (?, ?, ?)",
            (canonical_id, preferred_name, identifier_values),
        )
    except sqlite3.Error:
        logger.warning("fts_update_failed", extra={"canonical_id": canonical_id}, exc_info=True)
        raise


# Keep single-person updates, health inspection and full repair on the same composition.
_FTS_PERSON_ROWS = """
    SELECT p.id AS canonical_id, p.preferred_name,
           COALESCE((
               SELECT group_concat(normalized_value, ' ') FROM (
                   SELECT normalized_value FROM identifiers
                   WHERE canonical_id = p.id AND valid_until IS NULL ORDER BY seq
               )
           ), '') AS identifier_values
    FROM persons p
    WHERE COALESCE(p.is_active, 1) = 1 AND p.forgotten_at IS NULL
"""


def rebuild_persons_fts(conn: sqlite3.Connection) -> int:
    """Replace derived FTS rows inside the caller's write transaction."""
    conn.execute("DELETE FROM persons_fts")
    cursor = conn.execute(
        "INSERT INTO persons_fts(canonical_id, preferred_name, identifier_values) "
        + _FTS_PERSON_ROWS
    )
    return cursor.rowcount


def persons_fts_health(conn: sqlite3.Connection) -> dict[str, int]:
    """Count missing people, surplus rows and rows with out-of-date content."""
    row = conn.execute(
        f"""
        WITH expected AS ({_FTS_PERSON_ROWS}),
        indexed AS (
            SELECT f.canonical_id, count(*) AS row_count,
                   sum(f.preferred_name IS e.preferred_name
                       AND f.identifier_values IS e.identifier_values) AS current_rows
            FROM persons_fts f LEFT JOIN expected e USING (canonical_id)
            GROUP BY f.canonical_id
        )
        SELECT (SELECT count(*) FROM expected e LEFT JOIN indexed i USING (canonical_id)
                WHERE i.row_count IS NULL),
               (SELECT coalesce(sum(i.row_count - (e.canonical_id IS NOT NULL)), 0)
                FROM indexed i LEFT JOIN expected e USING (canonical_id)),
               (SELECT count(*) FROM expected e JOIN indexed i USING (canonical_id)
                WHERE i.current_rows = 0)
        """
    ).fetchone()
    return {"missing": row[0], "surplus": row[1], "stale": row[2]}


def refresh_fts_for_person(
    conn: sqlite3.Connection, canonical_id: str, fts_available: bool
) -> None:
    """Re-index ONE person's FTS row from durable state: preferred_name + EVERY identifier.

    The single composer (RZI-012 for the search index): a caller that indexed only the signal it
    was holding dropped the person's OLDER identifiers from the index on every accretion/merge —
    invisible while every email search fell to the LIKE fallback (2026-10-02)."""
    if not fts_available:
        return
    row = conn.execute(_FTS_PERSON_ROWS + " AND p.id = ?", (canonical_id,)).fetchone()
    if row is None:
        delete_fts_for_person(conn, canonical_id, fts_available)
        return
    update_fts(conn, canonical_id, row[1], row[2], fts_available)


def delete_fts_for_person(conn: sqlite3.Connection, canonical_id: str, fts_available: bool) -> None:
    """Drop a merged-away/soft-deleted person's FTS row so it can never answer a search."""
    if not fts_available:
        return
    conn.execute("DELETE FROM persons_fts WHERE canonical_id = ?", (canonical_id,))


# ── Diagnostic queries ────────────────────────────────────────────────────────


def _identifier_collisions(
    conn: sqlite3.Connection, identifier_types: Collection[str]
) -> list[dict[str, Any]]:
    """Live people currently holding the same normalized identifier, grouped per value.

    Only OPEN tenures count: a number someone gave up last year is not shared evidence today.
    Built row by row (no GROUP_CONCAT), so names containing commas and people sharing a name
    keep their own entries, aligned with their IDs.
    """
    types = tuple(identifier_types)
    rows = conn.execute(
        f"""
        SELECT i.normalized_value, i.canonical_id, p.preferred_name
        FROM identifiers i JOIN persons p ON p.id = i.canonical_id
        WHERE i.identifier_type IN ({",".join("?" * len(types))})
          AND i.valid_until IS NULL
          AND {_live_person_sql()}
        ORDER BY i.normalized_value, p.created_at, p.id
        """,
        types,
    ).fetchall()
    groups: dict[str, dict[str, str]] = {}
    for value, canonical_id, name in rows:
        groups.setdefault(str(value), {}).setdefault(str(canonical_id), str(name or ""))
    return [
        {"value": value, "canonical_ids": list(members), "preferred_names": list(members.values())}
        for value, members in groups.items()
        if len(members) > 1
    ]


def find_email_collisions(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """People sharing an email address under any email-family identifier type."""
    return _identifier_collisions(conn, EMAIL_FAMILY_IDENTIFIER_TYPES)


def find_phone_collisions(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """People sharing a phone number."""
    return _identifier_collisions(conn, ("phone_e164",))


def find_exact_name_dupes(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Return groups of canonical IDs with identical preferred_name (case-insensitive)."""
    rows = conn.execute(
        f"""
        SELECT LOWER(preferred_name) AS name_key,
               GROUP_CONCAT(id) AS canonical_ids
        FROM persons p
        WHERE {_live_person_sql()}
        GROUP BY LOWER(preferred_name)
        HAVING COUNT(*) > 1
        ORDER BY name_key
        """,
    ).fetchall()
    result = []
    for r in rows:
        ids = r[1].split(",")
        result.append({"preferred_name": r[0], "canonical_ids": ids})
    return result


_JUNK_NAME_RE = re.compile(
    r"""
    ^[0-9]+$               |  # purely numeric
    ^\+                    |  # starts with + (phone as name)
    ^[A-Z0-9]{6,}$           # all-caps alphanumeric ≥ 6 chars (system ID like 11POHLMI)
    """,
    re.VERBOSE,
)


def get_quality_issues(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Return data quality issues across four categories."""
    issues: list[dict[str, Any]] = []

    # junk_name
    for row in conn.execute(
        f"SELECT p.id, p.preferred_name FROM persons p WHERE {_live_person_sql()}"
    ).fetchall():
        cid, name = row[0], row[1]
        is_short = len(name.strip()) <= 2
        is_junk_pattern = bool(_JUNK_NAME_RE.match(name.strip()))
        if is_short or is_junk_pattern:
            issues.append(
                {
                    "canonical_id": cid,
                    "preferred_name": name,
                    "issue_type": "junk_name",
                    "description": f"Preferred name looks like noise: {name!r}",
                }
            )

    # no_email
    for row in conn.execute(
        f"""
        SELECT p.id, p.preferred_name
        FROM persons p
        WHERE {_live_person_sql()}
          AND NOT EXISTS (
            SELECT 1 FROM identifiers i
            WHERE i.canonical_id = p.id
              AND i.identifier_type IN ('email', 'calendar_email')
        )
        ORDER BY p.preferred_name
        """,
    ).fetchall():
        issues.append(
            {
                "canonical_id": row[0],
                "preferred_name": row[1],
                "issue_type": "no_email",
                "description": "No email identifier; may be a fragment or phone-only contact",
            }
        )

    # single_identifier
    for row in conn.execute(
        f"""
        SELECT p.id, p.preferred_name, COUNT(*) AS cnt
        FROM persons p
        JOIN identifiers i ON i.canonical_id = p.id
        WHERE {_live_person_sql()}
        GROUP BY p.id
        HAVING cnt = 1
        ORDER BY p.preferred_name
        """,
    ).fetchall():
        issues.append(
            {
                "canonical_id": row[0],
                "preferred_name": row[1],
                "issue_type": "single_identifier",
                "description": "Only one identifier — thin record, likely a merge target",
            }
        )

    # email_as_name
    for row in conn.execute(
        f"""
        SELECT p.id, p.preferred_name
        FROM persons p
        WHERE p.preferred_name LIKE '%@%'
          AND {_live_person_sql()}
        ORDER BY p.preferred_name
        """,
    ).fetchall():
        issues.append(
            {
                "canonical_id": row[0],
                "preferred_name": row[1],
                "issue_type": "email_as_name",
                "description": f"Preferred name appears to be an email address: {row[1]!r}",
            }
        )

    return issues


# ── Corrections audit log ─────────────────────────────────────────────────────


def write_correction(
    conn: sqlite3.Connection,
    correction_type: str,
    entity_canonical_id: str,
    reason: str,
    source: str,
    now: str,
    field: str | None = None,
    old_value: str | None = None,
    new_value: str | None = None,
    entity_b_canonical_id: str | None = None,
    corrected_by: str = "owner",
) -> str:
    """Insert one correction audit row. Returns the generated correction_id (UUID4).

    ``corrected_by`` is ``owner`` for everything the owner asserted; an audit row the
    resolver writes for its own act (an identifier quarantine) says ``system``.
    """
    correction_id = str(uuid.uuid4())
    conn.execute(
        """INSERT INTO corrections
           (correction_id, corrected_by, correction_type,
            entity_canonical_id, entity_b_canonical_id,
            field, old_value, new_value, reason, source, applied_at,
            created_at, updated_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            correction_id,
            corrected_by,
            correction_type,
            entity_canonical_id,
            entity_b_canonical_id,
            field,
            old_value,
            new_value,
            reason,
            source,
            now,
            now,
            now,
        ),
    )
    return correction_id


def standing_identifier_releases(conn: sqlite3.Connection, canonical_id: str) -> dict[str, str]:
    """Normalized released value → the recorded release BOUNDARY (latest standing release).

    An ``identifier_release`` ends a REAL tenure by closing the interval (never deleting), so
    a projection REBUILD must reconstruct the closed tenure ``[…, boundary)`` exactly as the
    incremental path recorded it (RZI-010: rebuild ≡ incremental) — while never re-OPENING the
    value for this person. A later explicit ``identifier_add`` supersedes the release.
    ``new_value`` on a release row IS the boundary instant.
    """
    rows = conn.execute(
        "SELECT correction_type, field, old_value, new_value, applied_at FROM corrections "
        "WHERE entity_canonical_id = ? "
        "AND correction_type IN ('identifier_release', 'identifier_add') "
        "ORDER BY rowid ASC",
        (canonical_id,),
    ).fetchall()
    times: dict[str, str] = {}
    for ctype, field, old_value, new_value, _applied_at in rows:
        if ctype == "identifier_release":
            if old_value:
                times[current_key(str(field or ""), str(old_value))] = str(new_value)
        elif new_value:
            times.pop(current_key(str(field or ""), str(new_value)), None)
    return times


def standing_identifier_removals(
    conn: sqlite3.Connection, canonical_id: str
) -> tuple[set[str], set[tuple[str, str]]]:
    """Owner identifier removals still standing for this person, as normalized values.

    An explicit ``identifier_remove`` correction is owner-authored ground truth (RZI-023):
    the identifier projection is rebuildable from the durable identity-candidate log, but a
    replayed or re-synced provider signal must never silently re-attach the removed
    identifier to the SAME person — the correction survives replay. Only a LATER explicit
    ``identifier_add`` correction for the same person + value supersedes the removal
    (latest correction wins, in write order).

    Returns ``(removed_email_values, removed_typed_pairs)``: email-family types collapse to
    one family keyed by normalized value (mirroring ``lookup_email_any_type`` — email is
    email), every other type is keyed ``(identifier_type, normalized_value)``. Both the
    ``identifier_remove`` and ``identifier_add`` writers store NORMALIZED values in
    ``old_value``/``new_value``, so this reads them back without re-normalizing.
    """
    rows = conn.execute(
        "SELECT correction_type, field, old_value, new_value FROM corrections "
        "WHERE entity_canonical_id = ? "
        "AND correction_type IN ('identifier_remove', 'identifier_add') "
        "ORDER BY rowid ASC",
        (canonical_id,),
    ).fetchall()
    removed_emails: set[str] = set()
    removed_typed: set[tuple[str, str]] = set()
    for ctype, field, old_value, new_value in rows:
        value = old_value if ctype == "identifier_remove" else new_value
        if not value or not field:
            continue
        field_str = str(field)
        value_str = current_key(field_str, str(value))
        if ctype == "identifier_remove":
            if field_str in _EMAIL_IDENTIFIER_TYPES:
                removed_emails.add(value_str)
            else:
                removed_typed.add((field_str, value_str))
        elif field_str in _EMAIL_IDENTIFIER_TYPES:
            removed_emails.discard(value_str)
        else:
            removed_typed.discard((field_str, value_str))
    return removed_emails, removed_typed


def owner_asserted_preferred_name(conn: sqlite3.Connection, canonical_id: str) -> str | None:
    """The owner's standing display-name correction for this person, or ``None``.

    An explicit ``correct_person(field="preferred_name")`` is owner-authored ground truth
    (RZI-023). Name accretion (``_record_name_variant``) promotes a SOURCE-observed variant once
    it has been seen enough times — which silently overwrote the owner's correction, because the
    owner's name is written straight to ``persons.preferred_name`` and never recorded as a
    variant, so its comparison count was always 0. This reader is the guard: while a standing
    owner assertion exists, inference records variants as provenance but never promotes one.
    The latest assertion wins (write order), mirroring ``standing_identifier_removals``.
    """
    row = conn.execute(
        "SELECT new_value FROM corrections WHERE entity_canonical_id = ? "
        "AND correction_type = 'identity' AND field = 'preferred_name' "
        "ORDER BY rowid DESC LIMIT 1",
        (canonical_id,),
    ).fetchone()
    if row is None or not row[0]:
        return None
    return str(row[0])


def lineage_members(conn: sqlite3.Connection, canonical_id: str) -> list[str]:
    """Everyone merged into this person, directly or through an earlier survivor."""
    rows = conn.execute(
        """WITH RECURSIVE gone(id) AS (
               SELECT id FROM persons WHERE merged_into_canonical_id = ? AND is_active = 0
               UNION
               SELECT p.id FROM persons p JOIN gone g ON p.merged_into_canonical_id = g.id
               WHERE p.is_active = 0)
           SELECT id FROM gone ORDER BY id""",
        (canonical_id,),
    ).fetchall()
    return [str(row[0]) for row in rows]


def _effective(own: str | None, inherited: set[str]) -> tuple[str | None, bool, bool]:
    """One owner assertion read through a merge lineage: ``(value, inherited, held)``.

    The person's own assertion always stands. Without one, the absorbed people's assertion
    applies when they all agree. Any disagreement is held: nothing new is applied.
    """
    if own is not None:
        return own, False, bool(inherited - {own})
    if len(inherited) == 1:
        return next(iter(inherited)), True, False
    return None, False, bool(inherited)


def effective_owner_preferred_name(
    conn: sqlite3.Connection, canonical_id: str
) -> tuple[str | None, bool, bool]:
    """The owner's display-name correction for a person, read through their merge lineage.

    Corrections stay attached to the id they were made on (so an undo separates them again);
    the surviving person inherits an absorbed person's correction through this reader.
    Returns ``(name, inherited, held)``; ``held`` means the lineage disagrees.
    """
    inherited = {
        name
        for member in lineage_members(conn, canonical_id)
        if (name := owner_asserted_preferred_name(conn, member)) is not None
    }
    return _effective(owner_asserted_preferred_name(conn, canonical_id), inherited)


def effective_entity_kind_assertions(
    conn: sqlite3.Connection,
) -> tuple[dict[str, tuple[str, bool]], set[str]]:
    """Owner entity-kind assertions read through merge lineage.

    Returns ``({person: (entity_kind, inherited)}, held)`` keyed by the person each assertion
    counts for today; ``held`` names the people whose lineage disagrees.
    """
    own: dict[str, str] = {}
    inherited: dict[str, set[str]] = {}
    for asserted_on, kind in sorted(get_entity_kind_assertions(conn).items()):
        target = live_canonical(conn, asserted_on)
        if target == asserted_on:
            own[target] = kind
        else:
            inherited.setdefault(target, set()).add(kind)
    applied: dict[str, tuple[str, bool]] = {}
    held: set[str] = set()
    for target in sorted(own.keys() | inherited.keys()):
        kind_value, was_inherited, is_held = _effective(
            own.get(target), inherited.get(target, set())
        )
        if kind_value is not None:
            applied[target] = (kind_value, was_inherited)
        if is_held:
            held.add(target)
    return applied, held


def inherited_name_targets(conn: sqlite3.Connection) -> list[str]:
    """People whose display name may be owed to, or left over from, a merge lineage."""
    absorbed = conn.execute(
        """SELECT DISTINCT c.entity_canonical_id FROM corrections c
           JOIN persons p ON p.id = c.entity_canonical_id
           WHERE c.correction_type = 'identity' AND c.field = 'preferred_name'
             AND p.is_active = 0 AND p.merged_into_canonical_id IS NOT NULL"""
    ).fetchall()
    marked = conn.execute(
        "SELECT DISTINCT entity_canonical_id FROM corrections "
        "WHERE correction_type = 'inherited_name'"
    ).fetchall()
    targets = {live_canonical(conn, str(row[0])) for row in absorbed}
    targets.update(str(row[0]) for row in marked)
    return sorted(targets)


def standing_inherited(
    conn: sqlite3.Connection, canonical_id: str, kind: str
) -> tuple[str, str] | None:
    """``(value_before, inherited_value)`` while an inherited assertion is in force.

    ``kind`` is ``inherited_name`` or ``inherited_entity_kind``; its ``_withdrawn`` twin
    closes it. The audit trail is the only record of what the person had before.
    """
    row = conn.execute(
        "SELECT correction_type, old_value, new_value FROM corrections "
        "WHERE entity_canonical_id = ? AND correction_type IN (?, ?) "
        "ORDER BY rowid DESC LIMIT 1",
        (canonical_id, kind, f"{kind}_withdrawn"),
    ).fetchone()
    if row is None or row[0] != kind:
        return None
    return str(row[1]), str(row[2])


def entity_kind_stamp(conn: sqlite3.Connection, canonical_id: str) -> tuple[str, str | None]:
    """``(entity_kind, entity_kind_source)`` as stamped on the person row."""
    row = conn.execute(
        "SELECT COALESCE(entity_kind, 'person'), entity_kind_source FROM persons WHERE id = ?",
        (canonical_id,),
    ).fetchone()
    return (str(row[0]), row[1]) if row is not None else ("person", None)


def restore_entity_kind_stamp(
    conn: sqlite3.Connection, canonical_id: str, entity_kind: str, source: str | None
) -> None:
    """Put back the exact facet stamp a person had (no ``updated_at`` bump: it is a restore)."""
    conn.execute(
        "UPDATE persons SET entity_kind = ?, entity_kind_source = ? WHERE id = ?",
        (entity_kind, source, canonical_id),
    )


def persons_with_entity_kind_source(conn: sqlite3.Connection, source: str) -> list[str]:
    rows = conn.execute(
        "SELECT id FROM persons WHERE entity_kind_source = ? AND is_active = 1 ORDER BY id",
        (source,),
    ).fetchall()
    return [str(row[0]) for row in rows]


def merge_log_high_water(conn: sqlite3.Connection) -> int:
    return int(conn.execute("SELECT COALESCE(MAX(seq), 0) FROM merge_log").fetchone()[0])


def get_correction_idempotency(conn: sqlite3.Connection, key: str) -> str | None:
    """Return the cached response JSON for a correction idempotency key, or None on first use."""
    row = conn.execute(
        "SELECT response_json FROM correction_idempotency_keys WHERE idempotency_key = ?",
        (key,),
    ).fetchone()
    return str(row[0]) if row is not None else None


def put_correction_idempotency(
    conn: sqlite3.Connection, key: str, endpoint: str, response_json: str, now: str
) -> None:
    """Store the response for a correction idempotency key. First write wins (INSERT OR IGNORE)."""
    conn.execute(
        "INSERT OR IGNORE INTO correction_idempotency_keys "
        "(idempotency_key, endpoint, response_json, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
        (key, endpoint, response_json, now, now),
    )


def read_corrections(
    conn: sqlite3.Connection,
    entity_canonical_id: str | None = None,
    correction_type: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> list[dict[str, Any]]:
    """Return corrections rows, sorted by applied_at DESC."""
    conditions: list[str] = []
    params: list[Any] = []
    if entity_canonical_id is not None:
        conditions.append("entity_canonical_id = ?")
        params.append(entity_canonical_id)
    if correction_type is not None:
        conditions.append("correction_type = ?")
        params.append(correction_type)
    where = f"WHERE {' AND '.join(conditions)}" if conditions else ""
    params.extend([limit, offset])
    rows = conn.execute(
        f"""SELECT correction_id, corrected_by, correction_type,
                   entity_canonical_id, entity_b_canonical_id,
                   field, old_value, new_value, reason, source, applied_at
            FROM corrections {where}
            ORDER BY applied_at DESC
            LIMIT ? OFFSET ?""",
        params,
    ).fetchall()
    return [
        {
            "correction_id": r[0],
            "corrected_by": r[1],
            "correction_type": r[2],
            "entity_canonical_id": r[3],
            "entity_b_canonical_id": r[4],
            "field": r[5],
            "old_value": r[6],
            "new_value": r[7],
            "reason": r[8],
            "source": r[9],
            "applied_at": r[10],
        }
        for r in rows
    ]


def count_corrections(
    conn: sqlite3.Connection,
    entity_canonical_id: str | None = None,
    correction_type: str | None = None,
) -> int:
    """Return the total number of corrections rows matching the same filter as read_corrections.

    Unpaginated by design: the caller merges the people.db + relationships.db logs before
    paginating and needs each store's real total (not a page length) for honest paging.
    """
    conditions: list[str] = []
    params: list[Any] = []
    if entity_canonical_id is not None:
        conditions.append("entity_canonical_id = ?")
        params.append(entity_canonical_id)
    if correction_type is not None:
        conditions.append("correction_type = ?")
        params.append(correction_type)
    where = f"WHERE {' AND '.join(conditions)}" if conditions else ""
    row = conn.execute(f"SELECT COUNT(*) FROM corrections {where}", params).fetchone()
    return int(row[0]) if row is not None else 0


def update_person_field(
    conn: sqlite3.Connection,
    canonical_id: str,
    field: str,
    value: str,
    now: str,
) -> None:
    """Update a direct field on the persons table."""
    allowed = {"preferred_name"}
    if field not in allowed:
        from universal_contacts.errors import PeopleError

        raise PeopleError(
            f"Field '{field}' is not a direct persons column. "
            "Use the relationship engine for sphere.",
            details={"field": field, "allowed": sorted(allowed)},
        )
    conn.execute(
        f"UPDATE persons SET {field} = ?, updated_at = ? WHERE id = ?",
        (value, now, canonical_id),
    )


# ── Phone enrichment cache ──────────────────────────────────────────────────

#: Records older than this are flagged stale and re-queued on the next sync.
ENRICHMENT_STALE_DAYS = 180

_ENRICHMENT_COLUMNS = (
    "normalized_number, entity_type, category, display_name, confidence, "
    "evidence_json, providers_used_json, geo_country, geo_region, carrier, "
    "timezones_json, line_type, provisional, name_source, enriched_at, stale"
)


def _row_to_enrichment(row: tuple[Any, ...], *, cached: bool) -> EnrichmentResult:
    """Build an EnrichmentResult from a phone_enrichment row (column order above)."""
    return EnrichmentResult(
        normalized_number=row[0],
        entity_type=PhoneEntityType(row[1]),
        category=row[2] or "",
        display_name=row[3],
        confidence=float(row[4]),
        evidence=json.loads(row[5]) if row[5] else [],
        providers_used=json.loads(row[6]) if row[6] else [],
        geo_country=row[7],
        geo_region=row[8],
        carrier=row[9],
        timezones=json.loads(row[10]) if row[10] else [],
        line_type=row[11],
        provisional=bool(row[12]),
        name_source=row[13],
        enriched_at=datetime.fromisoformat(row[14]),
        cached=cached,
    )


def get_enrichment(conn: sqlite3.Connection, number: str, now: datetime) -> EnrichmentResult | None:
    """Return the cached EnrichmentResult for ``number``, or None on miss.

    When the record is older than ``ENRICHMENT_STALE_DAYS`` it is marked
    ``stale = 1`` (for re-queuing) and still returned with ``cached=True``.
    """
    row = conn.execute(
        f"SELECT {_ENRICHMENT_COLUMNS} FROM phone_enrichment WHERE normalized_number = ?",
        (number,),
    ).fetchone()
    if row is None:
        return None
    enriched_at = datetime.fromisoformat(row[14])
    if now - enriched_at > timedelta(days=ENRICHMENT_STALE_DAYS):
        conn.execute(
            "UPDATE phone_enrichment SET stale = 1 WHERE normalized_number = ?",
            (number,),
        )
    return _row_to_enrichment(row, cached=True)


def save_enrichment(conn: sqlite3.Connection, result: EnrichmentResult) -> None:
    """Persist (insert or replace) an EnrichmentResult into the cache."""
    stamp = _PEOPLE_DB.now_stamp()
    conn.execute(
        f"INSERT OR REPLACE INTO phone_enrichment ({_ENRICHMENT_COLUMNS}, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            result.normalized_number,
            result.entity_type.value,
            result.category,
            result.display_name,
            result.confidence,
            json.dumps(result.evidence),
            json.dumps(result.providers_used),
            result.geo_country,
            result.geo_region,
            result.carrier,
            json.dumps(result.timezones),
            result.line_type,
            1 if result.provisional else 0,
            result.name_source,
            result.enriched_at.isoformat(),
            0,
            stamp,
            stamp,
        ),
    )


def override_enrichment(
    conn: sqlite3.Connection,
    number: str,
    entity_type: str,
    category: str,
    display_name: str | None,
    confidence: float,
    now: datetime,
) -> None:
    """Apply a manual user override.

    Sets ``providers_used = ["manual_override"]`` and ``stale = 0`` (overrides
    never expire automatically). Preserves any existing geolocation fields.
    """
    existing = conn.execute(
        "SELECT geo_country, geo_region, carrier, timezones_json, line_type "
        "FROM phone_enrichment WHERE normalized_number = ?",
        (number,),
    ).fetchone()
    geo_country, geo_region, carrier, timezones_json, line_type = (
        existing if existing is not None else (None, None, None, "[]", None)
    )
    stamp = _PEOPLE_DB.now_stamp(now)
    conn.execute(
        f"INSERT OR REPLACE INTO phone_enrichment ({_ENRICHMENT_COLUMNS}, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            number,
            entity_type,
            category,
            display_name,
            confidence,
            "[]",
            json.dumps(["manual_override"]),
            geo_country,
            geo_region,
            carrier,
            timezones_json,
            line_type,
            0,
            "manual",
            now.isoformat(),
            0,
            stamp,
            stamp,
        ),
    )


def get_unenriched_numbers(conn: sqlite3.Connection, limit: int) -> list[str]:
    """Return phone_e164 identifier values not yet in the enrichment cache.

    Ordered by most-recently observed first (a proxy for most-recently-active
    thread, the richest information available in PeopleDB).
    """
    rows = conn.execute(
        """
        SELECT i.normalized_value
        FROM identifiers i
        WHERE i.identifier_type = 'phone_e164'
          AND i.normalized_value NOT IN (SELECT normalized_number FROM phone_enrichment)
        GROUP BY i.normalized_value
        ORDER BY MAX(i.observed_at) DESC
        LIMIT ?
        """,
        (limit,),
    ).fetchall()
    return [r[0] for r in rows]


def list_phone_numbers(conn: sqlite3.Connection, *, limit: int) -> list[str]:
    """Return active canonical phone identifiers for idempotent re-enrichment."""
    rows = conn.execute(
        """
        SELECT DISTINCT i.normalized_value
        FROM identifiers i
        JOIN persons p ON p.id = i.canonical_id
        WHERE i.identifier_type = 'phone_e164'
          AND COALESCE(p.is_active, 1) = 1
        ORDER BY i.normalized_value
        LIMIT ?
        """,
        (limit,),
    ).fetchall()
    return [str(r[0]) for r in rows]


def list_enrichments(
    conn: sqlite3.Connection,
    *,
    filter_kind: str = "all",
    limit: int = 50,
    offset: int = 0,
) -> list[EnrichmentResult]:
    """Return cached enrichments, optionally filtered, for the admin browser."""
    where = ""
    params: list[Any] = []
    if filter_kind in {"business", "person", "spam", "unknown"}:
        where = "WHERE entity_type = ?"
        params.append(filter_kind)
    elif filter_kind == "stale":
        where = "WHERE stale = 1"
    elif filter_kind == "provisional":
        where = "WHERE provisional = 1"
    rows = conn.execute(
        f"SELECT {_ENRICHMENT_COLUMNS} FROM phone_enrichment {where} "
        "ORDER BY enriched_at DESC LIMIT ? OFFSET ?",
        (*params, limit, offset),
    ).fetchall()
    return [_row_to_enrichment(r, cached=True) for r in rows]


def enrichment_stats(conn: sqlite3.Connection) -> dict[str, Any]:
    """Return aggregate enrichment counts for the admin stats endpoint."""
    total = conn.execute("SELECT COUNT(*) FROM phone_enrichment").fetchone()[0]
    stale = conn.execute("SELECT COUNT(*) FROM phone_enrichment WHERE stale = 1").fetchone()[0]
    provisional = conn.execute(
        "SELECT COUNT(*) FROM phone_enrichment WHERE provisional = 1"
    ).fetchone()[0]
    entity_breakdown = {
        row[0]: row[1]
        for row in conn.execute(
            "SELECT entity_type, COUNT(*) FROM phone_enrichment GROUP BY entity_type"
        ).fetchall()
    }
    conf_rows = conn.execute("SELECT confidence, entity_type FROM phone_enrichment").fetchall()
    confidence_distribution = {"high": 0, "medium": 0, "low": 0, "unknown": 0}
    for confidence, entity_type in conf_rows:
        if entity_type == "unknown":
            confidence_distribution["unknown"] += 1
        elif confidence >= 0.80:
            confidence_distribution["high"] += 1
        elif confidence >= 0.60:
            confidence_distribution["medium"] += 1
        else:
            confidence_distribution["low"] += 1
    provider_coverage: dict[str, int] = {}
    for (providers_json,) in conn.execute(
        "SELECT providers_used_json FROM phone_enrichment"
    ).fetchall():
        for name in json.loads(providers_json) if providers_json else []:
            provider_coverage[name] = provider_coverage.get(name, 0) + 1
    return {
        "total_cached": total,
        "stale_count": stale,
        "provisional_count": provisional,
        "entity_type_breakdown": entity_breakdown,
        "confidence_distribution": confidence_distribution,
        "provider_coverage": provider_coverage,
    }


def _looks_like_identifier_label(label: str, identifier_values: set[str]) -> bool:
    lower = label.strip().lower()
    if not lower:
        return True
    if lower in identifier_values:
        return True
    return lower.startswith("+") or "@" in lower


class _CoverageEnrichment(typing.TypedDict):
    display_name: str
    confidence: float | None
    providers_used: list[str]
    geo_country: str | None
    geo_region: str | None
    carrier: str | None
    timezones: list[str]
    line_type: str | None
    provisional: int | None
    name_source: str | None
    enriched_at: str | None
    stale: int | None


class _CoverageGroup(typing.TypedDict):
    canonical_id: str
    preferred_name: str
    identifier_types: set[str]
    identifier_values: set[str]
    enrichments: list[_CoverageEnrichment]


class IdentityCoverageWorklistRow(typing.TypedDict):
    canonical_id: str
    status: str
    label: str | None
    label_source: str | None
    confidence: float | None
    identifier_types: list[str]
    geo_country: str | None
    geo_region: str | None
    carrier: str | None
    line_type: str | None
    providers_used: list[str]
    enriched_at: str | None


class IdentityReviewSummary(typing.TypedDict):
    status: str
    pending_merge_candidates: int
    vetoed_pairs: int
    unresolved_identifiers: int
    held_opaque_identities: int
    cross_provider_split_suspicions: int


class IdentityCoverageReport(typing.TypedDict):
    total: int
    counts: dict[str, int]
    named_count: int
    geo_only_count: int
    name_poor_count: int
    stale_count: int
    failed_count: int
    degraded_count: int
    coverage_ratio: float
    provenance: dict[str, int]
    residuals: dict[str, int | None]
    pending_merge_candidates: int
    vetoed_pairs: int
    unresolved_identifiers: int
    held_opaque_identities: int
    cross_provider_split_suspicions: int
    identity_review: IdentityReviewSummary
    worklist: list[IdentityCoverageWorklistRow]
    coverage_trend: list[dict[str, int | str]]


def _json_str_list(raw: str | None) -> list[str]:
    if not raw:
        return []
    parsed = json.loads(raw)
    if not isinstance(parsed, list):
        return []
    return [str(item) for item in parsed]


def _label_status(
    *,
    preferred_name: str,
    identifier_values: set[str],
    enrichments: list[_CoverageEnrichment],
) -> tuple[str, str | None, str | None, float | None]:
    """Return (status, label, source, confidence) for one canonical person."""
    best = max(
        (e for e in enrichments if e.get("display_name")),
        key=lambda e: float(e.get("confidence") or 0.0),
        default=None,
    )
    if best is not None and int(best.get("stale") or 0) == 1:
        return (
            "stale",
            str(best.get("display_name") or ""),
            str(best.get("name_source") or "phone_enrichment"),
            float(best.get("confidence") or 0.0),
        )
    if best is not None:
        label = str(best.get("display_name") or "")
        source = str(best.get("name_source") or "phone_enrichment")
        confidence = float(best.get("confidence") or 0.0)
        if source == "local_heuristics_geo":
            return ("geo_only", label, source, confidence)
        if int(best.get("provisional") or 0) == 1 or confidence < 0.6:
            return ("degraded", label, source, confidence)
        return ("resolved", label, source, confidence)
    if not _looks_like_identifier_label(preferred_name, identifier_values):
        return ("resolved", preferred_name, "people.preferred_name", None)
    return ("name_poor", None, None, None)


def _canonical_possible_phone(value: str) -> str | None:
    # Single canonical E.164 normalizer (RZI-014/E029): this key must equal the people-engine
    # stored phone key, so residual geo matching compares like for like.
    return normalize_phone_e164(value)


def renormalize_phone_identifiers(
    conn: sqlite3.Connection, *, now: datetime, apply: bool
) -> dict[str, int]:
    """Re-key every stored ``phone_e164`` identifier through ``normalize_phone_e164``.

    A documented, idempotent pre-v1 rebuild (RZI-014 #2): historical rows whose
    ``normalized_value`` was produced by the old hand-rolled regex are re-keyed through the
    single canonical normalizer so the stored key equals what providers now emit. Idempotent
    on the normalized value — a second run is a no-op (every row already at its canonical key).

    Collision handling (no double-merge of persons):
    - new key free → UPDATE the row's ``normalized_value`` in place.
    - new key already held by the SAME canonical → DELETE the redundant duplicate row.
    - new key held by a DIFFERENT canonical → a cross-person split is surfaced in the report
      (``conflicts``) and left untouched; person merges are an explicit, separate operation.

    ``apply=False`` (the default for the CLI) computes the report without writing.
    """
    rows = conn.execute(
        "SELECT seq, canonical_id, value, normalized_value FROM identifiers "
        "WHERE identifier_type = 'phone_e164' ORDER BY seq"
    ).fetchall()
    now_iso = now.astimezone(UTC).isoformat()
    counts = {
        "scanned": len(rows),
        "rekeyed": 0,
        "collapsed_duplicates": 0,
        "cross_person_conflicts": 0,
        "unparseable": 0,
        "unchanged": 0,
    }
    for seq, canonical_id, value, normalized_value in rows:
        new_norm = normalize_phone_e164(value)
        if new_norm is None:
            counts["unparseable"] += 1
            continue
        if new_norm == normalized_value:
            counts["unchanged"] += 1
            continue
        existing = conn.execute(
            "SELECT seq, canonical_id FROM identifiers "
            "WHERE identifier_type = 'phone_e164' AND normalized_value = ? AND seq != ?",
            (new_norm, seq),
        ).fetchone()
        if existing is None:
            if apply:
                conn.execute(
                    "UPDATE identifiers SET normalized_value = ?, updated_at = ? WHERE seq = ?",
                    (new_norm, now_iso, seq),
                )
            counts["rekeyed"] += 1
        elif existing[1] == canonical_id:
            if apply:
                conn.execute("DELETE FROM identifiers WHERE seq = ?", (seq,))
            counts["collapsed_duplicates"] += 1
        else:
            counts["cross_person_conflicts"] += 1
    if apply:
        conn.commit()
    return counts


def _ordered_pair(a_canonical_id: str, b_canonical_id: str) -> tuple[str, str]:
    lo, hi = sorted((a_canonical_id, b_canonical_id))
    return lo, hi


def rekey_email_family_identifiers(conn: sqlite3.Connection, now: str) -> dict[str, Any]:
    """Re-key stored email-family identifiers through the one family normalizer.

    Rows written when only the ``email`` type folded mailbox aliases (and by the owner
    confirmation path, which lowercased only) carry a key today's lookups never ask for.
    Each such row's ``normalized_value`` is recomputed from its raw ``value``; the raw value,
    the identifier type and the tenure are untouched. Idempotent — a second run changes
    nothing. Does NOT commit: the caller owns the transaction.

    A row is left exactly as it is when the new key is already held, under the same type
    and for an overlapping tenure, by another row: ``redundant`` when that row is the same
    person's, a collision when it is someone else's. ``collisions`` lists every pair of
    people who turn out to hold one mailbox (same type, or across family types) so the
    caller can queue them for review. Nothing is merged here.
    """
    rows = conn.execute(
        f"""SELECT seq, canonical_id, identifier_type, value, normalized_value,
                   valid_from, valid_until
            FROM identifiers
            WHERE identifier_type IN ({_marks(len(EMAIL_FAMILY_IDENTIFIER_TYPES))})
              AND (normalized_value LIKE '%@gmail.com'
                   OR normalized_value LIKE '%@googlemail.com'
                   OR normalized_value <> lower(trim(value)))
            ORDER BY seq""",
        EMAIL_FAMILY_IDENTIFIER_TYPES,
    ).fetchall()
    overlap = (
        "SELECT DISTINCT canonical_id FROM identifiers WHERE seq <> ? AND normalized_value = ? "
        "AND (? IS NULL OR valid_from < ?) AND (valid_until IS NULL OR ? < valid_until) "
    )
    rekeyed = redundant = 0
    collisions: set[tuple[str, str]] = set()
    for seq, canonical_id, identifier_type, value, stored_key, valid_from, valid_until in rows:
        new_key = normalize_email(str(value))
        if new_key == stored_key:
            continue
        interval = (seq, new_key, valid_until, valid_until, valid_from)
        same_type = {
            str(row[0])
            for row in conn.execute(
                overlap + "AND identifier_type = ?", (*interval, identifier_type)
            ).fetchall()
        }
        others = same_type - {str(canonical_id)}
        if others:
            collisions.update(_ordered_pair(str(canonical_id), other) for other in others)
            continue
        if same_type:
            redundant += 1
            continue
        conn.execute(
            "UPDATE identifiers SET normalized_value = ?, updated_at = ? WHERE seq = ?",
            (new_key, now, seq),
        )
        rekeyed += 1
        family = conn.execute(
            overlap + f"AND identifier_type IN ({_marks(len(EMAIL_FAMILY_IDENTIFIER_TYPES))})",
            (*interval, *EMAIL_FAMILY_IDENTIFIER_TYPES),
        ).fetchall()
        collisions.update(
            _ordered_pair(str(canonical_id), str(row[0]))
            for row in family
            if str(row[0]) != str(canonical_id)
        )
    return {"rekeyed": rekeyed, "redundant": redundant, "collisions": sorted(collisions)}


def _phone_geo_residuals(conn: sqlite3.Connection) -> dict[str, int]:
    rows = conn.execute(
        """
        SELECT DISTINCT i.normalized_value
        FROM identifiers i
        JOIN persons p ON p.id = i.canonical_id
        WHERE i.identifier_type = 'phone_e164'
          AND COALESCE(p.is_active, 1) = 1
        """
    ).fetchall()
    possible_phone_nodes = 0
    phone_nodes_missing_geo_label = 0
    malformed_phone_identifier_count = 0
    phone_identifier_alias_count = 0
    for row in rows:
        value = str(row[0])
        canonical = _canonical_possible_phone(value)
        if canonical is None:
            malformed_phone_identifier_count += 1
            continue
        possible_phone_nodes += 1
        if canonical != value:
            phone_identifier_alias_count += 1
        enrichment = conn.execute(
            """
            SELECT 1
            FROM phone_enrichment
            WHERE normalized_number = ?
              AND (
                geo_country IS NOT NULL
                OR geo_region IS NOT NULL
                OR carrier IS NOT NULL
                OR line_type IS NOT NULL
              )
            LIMIT 1
            """,
            (canonical,),
        ).fetchone()
        if enrichment is None:
            phone_nodes_missing_geo_label += 1
    return {
        "phone_nodes_total": possible_phone_nodes,
        "phone_nodes_missing_geo_label": phone_nodes_missing_geo_label,
        "malformed_phone_identifier_count": malformed_phone_identifier_count,
        "phone_identifier_alias_count": phone_identifier_alias_count,
    }


def _count_held_opaque_identities(conn: sqlite3.Connection) -> int:
    rows = conn.execute(
        """
        SELECT preferred_name
        FROM persons
        WHERE COALESCE(is_active, 1) = 1
          AND COALESCE(is_owner, 0) = 0
        """
    ).fetchall()
    return sum(1 for row in rows if is_opaque_provider_handle(str(row[0] or "")))


def _identifier_sources(conn: sqlite3.Connection, canonical_id: str) -> set[str]:
    rows = conn.execute(
        "SELECT DISTINCT source FROM identifiers WHERE canonical_id = ?",
        (canonical_id,),
    ).fetchall()
    return {str(row[0]) for row in rows if row[0]}


def _count_cross_provider_split_suspicions(conn: sqlite3.Connection) -> int:
    count = 0
    for candidate in get_pending_candidates(conn):
        sources_a = _identifier_sources(conn, str(candidate["a_canonical_id"]))
        sources_b = _identifier_sources(conn, str(candidate["b_canonical_id"]))
        if sources_a and sources_b and sources_a != sources_b and len(sources_a | sources_b) > 1:
            count += 1
    return count


def identity_coverage(
    conn: sqlite3.Connection, *, worklist_limit: int = 50
) -> IdentityCoverageReport:
    """Return aggregate identity label coverage plus a bounded unresolved worklist."""
    rows = conn.execute(
        """
        SELECT
            p.id,
            p.preferred_name,
            i.identifier_type,
            i.normalized_value,
            pe.display_name,
            pe.confidence,
            pe.providers_used_json,
            pe.geo_country,
            pe.geo_region,
            pe.carrier,
            pe.timezones_json,
            pe.line_type,
            pe.provisional,
            pe.name_source,
            pe.enriched_at,
            pe.stale
        FROM persons p
        LEFT JOIN identifiers i ON i.canonical_id = p.id
        LEFT JOIN phone_enrichment pe
            ON i.identifier_type = 'phone_e164'
           AND pe.normalized_number = i.normalized_value
        WHERE COALESCE(p.is_active, 1) = 1
          AND COALESCE(p.is_owner, 0) = 0
        ORDER BY p.id, i.identifier_type, i.normalized_value
        """
    ).fetchall()
    grouped: dict[str, _CoverageGroup] = {}
    for row in rows:
        cid = str(row[0])
        item = grouped.setdefault(
            cid,
            {
                "canonical_id": cid,
                "preferred_name": str(row[1] or ""),
                "identifier_types": set(),
                "identifier_values": set(),
                "enrichments": [],
            },
        )
        if row[2]:
            item["identifier_types"].add(str(row[2]))
        if row[3]:
            item["identifier_values"].add(str(row[3]).lower())
        if row[4]:
            item["enrichments"].append(
                {
                    "display_name": row[4],
                    "confidence": row[5],
                    "providers_used": _json_str_list(row[6]),
                    "geo_country": row[7],
                    "geo_region": row[8],
                    "carrier": row[9],
                    "timezones": _json_str_list(row[10]),
                    "line_type": row[11],
                    "provisional": row[12],
                    "name_source": row[13],
                    "enriched_at": row[14],
                    "stale": row[15],
                }
            )

    counts = {
        "resolved": 0,
        "geo_only": 0,
        "name_poor": 0,
        "stale": 0,
        "failed": 0,
        "degraded": 0,
    }
    greeting_name_candidate_count = 0
    worklist: list[IdentityCoverageWorklistRow] = []
    provenance: dict[str, int] = {}
    for item in grouped.values():
        status, label, source, confidence = _label_status(
            preferred_name=str(item["preferred_name"]),
            identifier_values=set(item["identifier_values"]),
            enrichments=list(item["enrichments"]),
        )
        counts[status] += 1
        if source:
            provenance[source] = provenance.get(source, 0) + 1
        if source == "inferred-from-greeting":
            greeting_name_candidate_count += 1
        if status != "resolved" and len(worklist) < worklist_limit:
            best_enrichment = item["enrichments"][0] if item["enrichments"] else None
            worklist.append(
                {
                    "canonical_id": item["canonical_id"],
                    "status": status,
                    "label": label,
                    "label_source": source,
                    "confidence": confidence,
                    "identifier_types": sorted(item["identifier_types"]),
                    "geo_country": best_enrichment["geo_country"]
                    if best_enrichment is not None
                    else None,
                    "geo_region": best_enrichment["geo_region"]
                    if best_enrichment is not None
                    else None,
                    "carrier": best_enrichment["carrier"] if best_enrichment is not None else None,
                    "line_type": best_enrichment["line_type"]
                    if best_enrichment is not None
                    else None,
                    "providers_used": best_enrichment["providers_used"]
                    if best_enrichment is not None
                    else [],
                    "enriched_at": best_enrichment["enriched_at"]
                    if best_enrichment is not None
                    else None,
                }
            )

    total = sum(counts.values())
    phone_residuals = _phone_geo_residuals(conn)
    pending_merge_candidates = count_pending_candidates(conn)
    vetoed_pairs = count_veto_pairs(conn)
    unresolved_identifiers = (
        counts["name_poor"] + phone_residuals["malformed_phone_identifier_count"]
    )
    held_opaque_identities = _count_held_opaque_identities(conn)
    cross_provider_split_suspicions = _count_cross_provider_split_suspicions(conn)
    identity_review_status = (
        "action_required"
        if pending_merge_candidates
        or unresolved_identifiers
        or held_opaque_identities
        or cross_provider_split_suspicions
        else "clear"
    )
    identity_review: IdentityReviewSummary = {
        "status": identity_review_status,
        "pending_merge_candidates": pending_merge_candidates,
        "vetoed_pairs": vetoed_pairs,
        "unresolved_identifiers": unresolved_identifiers,
        "held_opaque_identities": held_opaque_identities,
        "cross_provider_split_suspicions": cross_provider_split_suspicions,
    }
    residuals: dict[str, int | None] = {
        **phone_residuals,
        "greeting_name_candidate_count": greeting_name_candidate_count,
        "group_as_speaker_count": None,
        "slack_raw_uid_name_count": None,
    }
    return {
        "total": total,
        "counts": counts,
        "named_count": counts["resolved"],
        "geo_only_count": counts["geo_only"],
        "name_poor_count": counts["name_poor"],
        "stale_count": counts["stale"],
        "failed_count": counts["failed"],
        "degraded_count": counts["degraded"],
        "coverage_ratio": (counts["resolved"] / total) if total else 1.0,
        "provenance": provenance,
        "residuals": residuals,
        "pending_merge_candidates": pending_merge_candidates,
        "vetoed_pairs": vetoed_pairs,
        "unresolved_identifiers": unresolved_identifiers,
        "held_opaque_identities": held_opaque_identities,
        "cross_provider_split_suspicions": cross_provider_split_suspicions,
        "identity_review": identity_review,
        "worklist": worklist,
        "coverage_trend": [
            {
                "label": "current",
                "resolved": counts["resolved"],
                "geo_only": counts["geo_only"],
                "name_poor": counts["name_poor"],
                "stale": counts["stale"],
                "failed": counts["failed"],
                "degraded": counts["degraded"],
            }
        ],
    }


# ── Title-name pollution repair (documented pre-v1 rebuild) ───────────────────

_CALENDAR_NAME_SOURCES = ("apple_calendar", "google_calendar")


def repair_title_name_pollution(
    conn: sqlite3.Connection,
    *,
    now: str,
    apply: bool,
    fts_available: bool = False,
) -> dict[str, int]:
    """Remove calendar-title / encoded-blob name pollution from persons.

    EventKit falls back to the event SUMMARY when a participant has no contact
    card, so meeting titles arrived as person display names ("Review voting
    items" observed for 34 distinct people). Deterministic rules — no heuristics
    over content:

    - a variant observed via a calendar source for >= 3 DISTINCT canonicals and
      never observed from any non-calendar source is a meeting title, not a name;
    - a variant ending '=' is a base64-padding blob (WhatsApp pushname artifact).

    Deletes the polluted ``name_variants`` rows, renames every active person
    whose ``preferred_name`` is one of them to the best remaining variant (most
    observed), else the email-derived name, else the first identifier value, and
    rejects pending merge candidates whose match keyed on a polluted name.
    Idempotent; ``apply=False`` is a dry-run returning counts only.
    """
    from universal_contacts.schemas.name_utils import best_preferred_name

    title_rows = conn.execute(
        """
        SELECT nv.variant
        FROM name_variants nv
        WHERE nv.source IN (?, ?)
        GROUP BY nv.variant
        HAVING COUNT(DISTINCT nv.canonical_id) >= 3
           AND NOT EXISTS (
                SELECT 1 FROM name_variants o
                WHERE o.variant = nv.variant AND o.source NOT IN (?, ?)
           )
        """,
        (*_CALENDAR_NAME_SOURCES, *_CALENDAR_NAME_SOURCES),
    ).fetchall()
    blob_rows = conn.execute(
        "SELECT DISTINCT variant FROM name_variants WHERE variant LIKE '%='",
    ).fetchall()
    title_variants = {str(r[0]) for r in title_rows}
    blob_variants = {str(r[0]) for r in blob_rows}
    bad_variants = title_variants | blob_variants

    bad_chunks = list(in_chunks(sorted(bad_variants)))
    affected = [
        row
        for chunk in bad_chunks
        for row in conn.execute(
            "SELECT id, preferred_name FROM persons WHERE is_active = 1 "
            f"AND preferred_name IN ({_marks(len(chunk))}) ORDER BY id",
            chunk,
        ).fetchall()
    ]

    counts = {
        "title_variants": len(title_variants),
        "blob_variants": len(blob_variants),
        "variant_rows_deleted": 0,
        "persons_renamed": 0,
        "persons_unrenameable": 0,
        "merge_candidates_rejected": 0,
    }
    if not bad_variants:
        return counts

    stale_name = "lower(COALESCE(json_extract(reasons, '$.normalized_name'), ''))"
    for chunk in bad_chunks:
        marks = _marks(len(chunk))
        counts["variant_rows_deleted"] += conn.execute(
            f"SELECT COUNT(*) FROM name_variants WHERE variant IN ({marks})", chunk
        ).fetchone()[0]
    # Spellings that fold to one lowercase key are matched once, not once per spelling.
    stale_keys = sorted({variant.lower() for variant in bad_variants})
    for chunk in in_chunks(stale_keys):
        counts["merge_candidates_rejected"] += conn.execute(
            f"SELECT COUNT(*) FROM merge_candidates WHERE status = 'pending' "
            f"AND {stale_name} IN ({_marks(len(chunk))})",
            chunk,
        ).fetchone()[0]

    if not apply:
        # Dry-run: report what a real run would rename.
        for _pid, _old in affected:
            counts["persons_renamed"] += 1
        return counts

    for chunk in bad_chunks:
        conn.execute(f"DELETE FROM name_variants WHERE variant IN ({_marks(len(chunk))})", chunk)
    for chunk in in_chunks(stale_keys):
        conn.execute(
            "UPDATE merge_candidates SET status = 'rejected', "
            "veto_reason = 'title-name pollution repair', updated_at = ? "
            f"WHERE status = 'pending' AND {stale_name} IN ({_marks(len(chunk))})",
            (now, *chunk),
        )

    for pid, _old_name in affected:
        pid = str(pid)
        best = conn.execute(
            "SELECT variant FROM name_variants WHERE canonical_id = ? "
            "ORDER BY observed_count DESC, updated_at DESC LIMIT 1",
            (pid,),
        ).fetchone()
        new_name: str | None = str(best[0]) if best else None
        if new_name is None:
            email_row = conn.execute(
                """
                SELECT value FROM identifiers
                WHERE canonical_id = ?
                  AND identifier_type IN ('email', 'calendar_email', 'slack_email', 'zoom_email')
                ORDER BY observed_at LIMIT 1
                """,
                (pid,),
            ).fetchone()
            if email_row is not None:
                new_name = best_preferred_name(None, str(email_row[0]))
        if new_name is None:
            ident_row = conn.execute(
                "SELECT value FROM identifiers WHERE canonical_id = ? ORDER BY observed_at LIMIT 1",
                (pid,),
            ).fetchone()
            new_name = str(ident_row[0]) if ident_row is not None else None
        if new_name is None:
            counts["persons_unrenameable"] += 1
            continue
        update_preferred_name(conn, pid, new_name)
        touch_person(conn, pid, now)
        refresh_fts_for_person(conn, pid, fts_available)
        counts["persons_renamed"] += 1

    conn.commit()
    return counts


# ── Raw directory index (first-run-critical-path D1) ─────────────────────────────


def upsert_directory_card(
    conn: sqlite3.Connection,
    card: Any,
    normalized_identifiers: list[tuple[str, str, str]],
    now: str,
) -> bool:
    """Upsert one card + its identifier rows. Returns True when content changed (or new).

    Digest-gated: an unchanged card only bumps ``last_seen_at`` (no identifier churn), so a
    routine re-sync of thousands of unchanged cards is index-touch cheap. Caller owns the
    transaction (chunk at the engine seam).
    """
    row = conn.execute(
        "SELECT content_digest FROM directory_cards WHERE source = ? AND card_id = ?",
        (card.source, card.card_id),
    ).fetchone()
    if row is not None and row[0] == card.content_digest:
        conn.execute(
            "UPDATE directory_cards SET last_seen_at = ?, updated_at = ? "
            "WHERE source = ? AND card_id = ?",
            (now, now, card.source, card.card_id),
        )
        return False
    conn.execute(
        """INSERT INTO directory_cards
             (card_id, source, display_name, relation_labels, relation_names, is_me,
              content_digest, ingested_at, first_seen_at, last_seen_at, created_at, updated_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(source, card_id) DO UPDATE SET
             display_name = excluded.display_name,
             relation_labels = excluded.relation_labels,
             relation_names = excluded.relation_names,
             is_me = excluded.is_me,
             content_digest = excluded.content_digest,
             last_seen_at = excluded.last_seen_at,
             updated_at = excluded.updated_at""",
        (
            card.card_id,
            card.source,
            card.display_name,
            json.dumps(list(card.relation_labels)),
            json.dumps(list(card.relation_names)),
            1 if card.is_me else 0,
            card.content_digest,
            now,
            now,
            now,
            now,
            now,
        ),
    )
    conn.execute(
        "DELETE FROM directory_identifiers WHERE source = ? AND card_id = ?",
        (card.source, card.card_id),
    )
    for identifier_type, value, normalized in normalized_identifiers:
        conn.execute(
            """INSERT OR REPLACE INTO directory_identifiers
                 (source, card_id, identifier_type, value, normalized_value, ingested_at,
                  created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (card.source, card.card_id, identifier_type, value, normalized, now, now, now),
        )
    return True


def relation_pairs(row: Any) -> list[tuple[str, str]]:
    """The card row's relations as (label, name) PAIRS — the one reader (RZI-014).

    The stored JSON columns are index-aligned projections of one pair list; reading them
    zipped `strict=True` makes any drift loud instead of silently mispairing.
    """
    labels = json.loads(row["relation_labels"] or "[]")
    names = json.loads(row["relation_names"] or "[]")
    return list(zip(labels, names, strict=True))


def remove_absent_directory_cards(
    conn: sqlite3.Connection, source: str, seen_card_ids: set[str]
) -> int:
    """Delete index rows for cards no longer in ONE source's complete read (deletion truth).

    Source-scoped (first-run-integrity-hardening, audit finding 5): a provider's complete
    read is deletion truth only for ITS OWN rows — it can never delete another provider's.
    """
    if not seen_card_ids:
        return 0
    rows = conn.execute(
        "SELECT card_id FROM directory_cards WHERE source = ?", (source,)
    ).fetchall()
    stale = [r[0] for r in rows if r[0] not in seen_card_ids]
    for card_id in stale:
        conn.execute(
            "DELETE FROM directory_cards WHERE source = ? AND card_id = ?", (source, card_id)
        )
    return len(stale)


def find_directory_cards_by_identifier(
    conn: sqlite3.Connection, identifier_type: str, normalized_value: str
) -> list[dict[str, Any]]:
    """Directory cards carrying one normalized identifier (the activation lookup)."""
    rows = conn.execute(
        """SELECT c.card_id, c.source, c.display_name, c.is_me, c.activated_canonical_id,
                  c.activation_provenance, c.content_digest
           FROM directory_identifiers i
           JOIN directory_cards c ON c.source = i.source AND c.card_id = i.card_id
           WHERE i.identifier_type = ? AND i.normalized_value = ?
           ORDER BY c.source ASC, c.card_id ASC""",
        (identifier_type, normalized_value),
    ).fetchall()
    return [
        {
            "card_id": r[0],
            "source": r[1],
            "display_name": r[2],
            "is_me": bool(r[3]),
            "activated_canonical_id": r[4],
            "activation_provenance": r[5],
            "content_digest": r[6],
        }
        for r in rows
    ]


def directory_card_identifiers(
    conn: sqlite3.Connection, source: str, card_id: str
) -> list[dict[str, str]]:
    rows = conn.execute(
        """SELECT identifier_type, value, normalized_value
           FROM directory_identifiers WHERE source = ? AND card_id = ?
           ORDER BY identifier_type, value""",
        (source, card_id),
    ).fetchall()
    return [{"identifier_type": r[0], "value": r[1], "normalized_value": r[2]} for r in rows]


def mark_directory_card_activated(
    conn: sqlite3.Connection,
    source: str,
    card_id: str,
    canonical_id: str,
    provenance: str,
    now: str,
) -> None:
    conn.execute(
        """UPDATE directory_cards
           SET activated_canonical_id = ?, activation_provenance = ?, updated_at = ?
           WHERE source = ? AND card_id = ?""",
        (canonical_id, provenance, now, source, card_id),
    )


#: The ONE activation-eligibility join (RZI-014): list + count read the SAME FROM/WHERE, so
#: the reported ``remaining`` can never drift from the batch the drain actually processes.
_ACTIVATION_ELIGIBLE_JOIN = """
    FROM directory_identifiers di
    JOIN identifiers pi
      ON pi.normalized_value = di.normalized_value
     AND (pi.identifier_type = di.identifier_type
          OR (pi.identifier_type IN ({placeholders})
              AND di.identifier_type IN ({placeholders})))
    JOIN directory_cards dc ON dc.source = di.source AND dc.card_id = di.card_id
    WHERE dc.activated_canonical_id IS NULL
      AND di.identifier_type <> 'apple_contact_id'
"""


def unactivated_cards_matching_known_identifiers(
    conn: sqlite3.Connection, limit: int = 500
) -> list[tuple[str, str]]:
    """Card ids whose identifiers intersect ALREADY-KNOWN person identifiers (activation join).

    This is the "interaction-witnessed" trigger at contacts-sync time: a temp person minted
    from a calendar attendee lives in ``identifiers``; when their card lands in the index,
    this join finds it so activation can link + heal. Excludes the apple_contact_id grain
    (a card id only ever matches its own prior activation, never an interaction).
    """
    placeholders = ",".join("?" for _ in EMAIL_FAMILY_IDENTIFIER_TYPES)
    join = _ACTIVATION_ELIGIBLE_JOIN.format(placeholders=placeholders)
    rows = conn.execute(
        f"""SELECT DISTINCT di.source, di.card_id
           {join}
           ORDER BY di.source ASC, di.card_id ASC
           LIMIT ?""",
        (*EMAIL_FAMILY_IDENTIFIER_TYPES, *EMAIL_FAMILY_IDENTIFIER_TYPES, int(limit)),
    ).fetchall()
    return [(r[0], r[1]) for r in rows]


def count_unactivated_cards_matching_known_identifiers(conn: sqlite3.Connection) -> int:
    """Remaining eligible-card count over the SAME join (bounded-drain honesty, finding 3)."""
    placeholders = ",".join("?" for _ in EMAIL_FAMILY_IDENTIFIER_TYPES)
    join = _ACTIVATION_ELIGIBLE_JOIN.format(placeholders=placeholders)
    row = conn.execute(
        f"SELECT COUNT(DISTINCT di.source || ':' || di.card_id) {join}",
        (*EMAIL_FAMILY_IDENTIFIER_TYPES, *EMAIL_FAMILY_IDENTIFIER_TYPES),
    ).fetchone()
    return int(row[0] or 0)


def directory_card_row(
    conn: sqlite3.Connection, source: str, card_id: str
) -> dict[str, Any] | None:
    row = conn.execute(
        """SELECT card_id, source, display_name, relation_labels, relation_names, is_me,
                  content_digest, activated_canonical_id, activation_provenance
           FROM directory_cards WHERE source = ? AND card_id = ?""",
        (source, card_id),
    ).fetchone()
    if row is None:
        return None
    return {
        "card_id": row[0],
        "source": row[1],
        "display_name": row[2],
        "relation_labels": json.loads(row[3]) if row[3] else [],
        "relation_names": json.loads(row[4]) if row[4] else [],
        "is_me": bool(row[5]),
        "content_digest": row[6],
        "activated_canonical_id": row[7],
        "activation_provenance": row[8],
    }


def directory_counts(conn: sqlite3.Connection) -> dict[str, int]:
    """Aggregate index counts for status surfaces (PII-free)."""
    total = conn.execute("SELECT COUNT(*) FROM directory_cards").fetchone()[0]
    activated = conn.execute(
        "SELECT COUNT(*) FROM directory_cards WHERE activated_canonical_id IS NOT NULL"
    ).fetchone()[0]
    return {"cards": int(total), "activated": int(activated)}


def directory_card_sources(conn: sqlite3.Connection, card_id: str) -> list[str]:
    """Every source carrying this native card id (wire-stable activate resolution).

    With provider-qualified identity a bare card_id can name rows in several sources; the
    activate route resolves through THIS — exactly one source proceeds, several is a typed
    ambiguity the caller surfaces (fail loud, never guess)."""
    rows = conn.execute(
        "SELECT source FROM directory_cards WHERE card_id = ? ORDER BY source", (card_id,)
    ).fetchall()
    return [str(r[0]) for r in rows]


def search_directory_cards(
    conn: sqlite3.Connection, query: str, limit: int = 20
) -> list[dict[str, Any]]:
    """Name-prefix/substring search over UNACTIVATED cards (the one search window, D11)."""
    like = f"%{query.strip()}%"
    rows = conn.execute(
        """SELECT card_id, display_name FROM directory_cards
           WHERE activated_canonical_id IS NULL AND display_name LIKE ? AND is_me = 0
           ORDER BY display_name COLLATE NOCASE ASC LIMIT ?""",
        (like, int(limit)),
    ).fetchall()
    return [{"card_id": r[0], "display_name": r[1]} for r in rows]


def clear_stale_activation_stamps(conn: sqlite3.Connection, *, as_of: str) -> int:
    """Repair activation stamps that identity mutations made stale (split/merge/forget).

    A card's stamp is stale when the card's own apple_contact_id identifier now resolves to a
    DIFFERENT canonical than the stamp (a split moved it), or to none (a retirement). The stamp
    is cleared so the interaction-activation join re-activates the card through normal
    resolution — the restored person re-earns the card's identifiers AND its observed name
    (the FIX-003 re-link contract).
    """
    rows = conn.execute(
        """SELECT source, card_id, activated_canonical_id FROM directory_cards
           WHERE activated_canonical_id IS NOT NULL"""
    ).fetchall()
    cleared = 0
    for source, card_id, stamped in rows:
        # "Resolves NOW" — the stamp-staleness question is explicitly about the present.
        current = lookup_identifier(conn, "apple_contact_id", card_id, as_of=as_of)
        if current is None or current != stamped:
            conn.execute(
                """UPDATE directory_cards
                   SET activated_canonical_id = NULL, activation_provenance = NULL
                   WHERE source = ? AND card_id = ?""",
                (source, card_id),
            )
            cleared += 1
    return cleared


def demote_person_row(conn: sqlite3.Connection, canonical_id: str, now: str) -> int:
    """Soft-retire a person back to directory-only (demote ≠ forget: no tombstone).

    ``is_active=0`` removes them from every active-person read; identifiers/evidence rows
    remain (raw truth, rebuildable), and re-activation simply revives the row.
    """
    cur = conn.execute(
        "UPDATE persons SET is_active = 0, updated_at = ? WHERE id = ? AND is_active = 1",
        (now, canonical_id),
    )
    return int(cur.rowcount)


def revive_person_row(conn: sqlite3.Connection, canonical_id: str, now: str) -> int:
    """Re-activate a demoted person (the inverse of demote; forget stays tombstoned).

    A merged-away person is inactive too, but is not demoted: they are part of their
    survivor now, and only an undo brings them back. They never revive here.
    """
    cur = conn.execute(
        "UPDATE persons SET is_active = 1, updated_at = ? "
        "WHERE id = ? AND is_active = 0 AND forgotten_at IS NULL "
        "AND merged_into_canonical_id IS NULL",
        (now, canonical_id),
    )
    return int(cur.rowcount)


def live_canonical(conn: sqlite3.Connection, canonical_id: str) -> str:
    """The person ``canonical_id`` is part of today: the end of its merge chain.

    Follows ``merged_into_canonical_id`` from each merged-away row to its survivor. An id
    that was never merged (or is unknown) answers with itself. A corrupt loop stops at the
    first repeat instead of spinning.
    """
    seen = {canonical_id}
    current = canonical_id
    while True:
        row = conn.execute(
            "SELECT merged_into_canonical_id FROM persons WHERE id = ? AND is_active = 0",
            (current,),
        ).fetchone()
        survivor = str(row[0]) if row is not None and row[0] else None
        if survivor is None or survivor in seen:
            return current
        seen.add(survivor)
        current = survivor


def clear_activation_stamps_for_canonical(conn: sqlite3.Connection, canonical_id: str) -> int:
    cur = conn.execute(
        """UPDATE directory_cards
           SET activated_canonical_id = NULL, activation_provenance = NULL
           WHERE activated_canonical_id = ?""",
        (canonical_id,),
    )
    return int(cur.rowcount)


def restamp_cards_for_canonical(conn: sqlite3.Connection, canonical_id: str) -> int:
    """Re-stamp directory cards whose card-id identifier belongs to a revived canonical."""
    cur = conn.execute(
        """UPDATE directory_cards
           SET activated_canonical_id = ?, activation_provenance = 'interaction'
           WHERE activated_canonical_id IS NULL AND card_id IN (
               SELECT value FROM identifiers
               WHERE canonical_id = ? AND identifier_type = 'apple_contact_id')""",
        (canonical_id, canonical_id),
    )
    return int(cur.rowcount)


# ── Family-candidate suggestions (first-run-critical-path D10) ────────────────────


def upsert_family_candidate(
    conn: sqlite3.Connection,
    *,
    card_id: str,
    source: str = "apple_contacts",
    display_name: str,
    suggested_relation: str,
    score: float,
    evidence: dict[str, Any],
    evidence_digest: str,
    now: str,
) -> bool:
    """Insert a pending suggestion once per evidence digest — a REJECTED digest stays rejected
    (stickiness) and a confirmed one never re-pends. Returns True when a new pending row landed."""
    row = conn.execute(
        "SELECT status FROM family_candidate_suggestions WHERE evidence_digest = ?",
        (evidence_digest,),
    ).fetchone()
    if row is not None:
        return False
    conn.execute(
        """INSERT INTO family_candidate_suggestions
             (id, card_id, source, display_name, suggested_relation, score, evidence_json,
              evidence_digest, status, created_at, updated_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?)""",
        (
            str(uuid.uuid4()),
            card_id,
            source,
            display_name,
            suggested_relation,
            float(score),
            json.dumps(evidence),
            evidence_digest,
            now,
            now,
        ),
    )
    return True


def list_family_candidates(
    conn: sqlite3.Connection, status: str = "pending", limit: int = 20
) -> list[dict[str, Any]]:
    rows = conn.execute(
        """SELECT id, card_id, display_name, suggested_relation, score, evidence_json, status
           FROM family_candidate_suggestions WHERE status = ?
           ORDER BY score DESC, id ASC LIMIT ?""",
        (status, int(limit)),
    ).fetchall()
    return [
        {
            "id": r[0],
            "card_id": r[1],
            "display_name": r[2],
            "suggested_relation": r[3],
            "score": r[4],
            "evidence": json.loads(r[5]) if r[5] else {},
            "status": r[6],
        }
        for r in rows
    ]


def resolve_family_candidate(
    conn: sqlite3.Connection, suggestion_id: str, status: str, now: str
) -> dict[str, Any] | None:
    """Mark one pending suggestion confirmed/rejected (idempotent; rowcount-verified)."""
    row = conn.execute(
        """SELECT id, card_id, display_name, suggested_relation, status
           FROM family_candidate_suggestions WHERE id = ?""",
        (suggestion_id,),
    ).fetchone()
    if row is None:
        return None
    if row[4] != "pending":
        return {
            "id": row[0],
            "card_id": row[1],
            "display_name": row[2],
            "suggested_relation": row[3],
            "status": row[4],
            "changed": False,
        }
    conn.execute(
        """UPDATE family_candidate_suggestions
           SET status = ?, resolved_at = ?, updated_at = ? WHERE id = ? AND status = 'pending'""",
        (status, now, now, suggestion_id),
    )
    return {
        "id": row[0],
        "card_id": row[1],
        "display_name": row[2],
        "suggested_relation": row[3],
        "status": status,
        "changed": True,
    }


# ── Time-sliced identifier transfers ─────────────────────────────────────────


def reapply_identifier_transfers(conn: sqlite3.Connection, now: str) -> int:
    """Re-apply recorded transfers/releases after an identity-projection rebuild (RZI-010).

    A transfer-created successor interval has no identity SIGNAL behind it, so a reset+replay
    of the candidate log alone would lose it (the same survival contract as ``veto_pairs`` and
    ``entity_kind_assertions``: owner-recorded acts are re-applied post-projection, never
    cleared). Walks the transfer/release audit rows in write order and replays each through
    the same idempotent seams — a converged state re-applies as a chain of no-ops.
    """
    rows = conn.execute(
        "SELECT correction_type, entity_canonical_id, entity_b_canonical_id, field, "
        "old_value, new_value, reason, source FROM corrections "
        "WHERE correction_type IN ('identifier_transfer', 'identifier_transfer_correction', "
        "'identifier_release') ORDER BY rowid ASC",
        (),
    ).fetchall()
    applied = 0
    for ctype, entity, entity_b, field, old_value, new_value, reason, source in rows:
        if not field:
            continue
        if ctype == "identifier_release":
            identifier_type = str(field)
            value = current_key(identifier_type, str(old_value or ""))
            boundary = str(new_value or "")
            if not value or not boundary:
                continue
            if identifier_type in EMAIL_FAMILY_IDENTIFIER_TYPES:
                placeholders = ",".join("?" for _ in EMAIL_FAMILY_IDENTIFIER_TYPES)
                conn.execute(
                    f"UPDATE identifiers SET valid_until = ?, updated_at = ? "
                    f"WHERE identifier_type IN ({placeholders}) AND normalized_value = ? "
                    "AND canonical_id = ? AND valid_until IS NULL",
                    (boundary, now, *EMAIL_FAMILY_IDENTIFIER_TYPES, value, str(entity)),
                )
            else:
                conn.execute(
                    "UPDATE identifiers SET valid_until = ?, updated_at = ? "
                    "WHERE identifier_type = ? AND normalized_value = ? "
                    "AND canonical_id = ? AND valid_until IS NULL",
                    (boundary, now, identifier_type, value, str(entity)),
                )
            applied += 1
            continue
        if ":" not in str(field):
            continue  # a legacy row without the value cannot be replayed
        identifier_type, value = str(field).split(":", 1)
        value = current_key(identifier_type, value)
        to_canonical = str(entity_b) if entity_b else str(entity)
        boundary = str(new_value or "")
        if not value or not boundary or not to_canonical:
            continue
        record_identifier_transfer(
            conn,
            identifier_type,
            value,
            value,
            to_canonical,
            boundary,
            now,
            str(source or "replay"),
            str(reason or "projection replay"),
        )
        applied += 1
    return applied


def value_has_sliced_ownership(
    conn: sqlite3.Connection, identifier_type: str, normalized_value: str
) -> bool:
    """True when this value's ownership is time-sliced (any CLOSED tenure exists).

    Such a value provably belonged to different people at different times, so it is
    ATTRIBUTION-grade (resolve as-of an instant) but no longer MERGE-grade: two people
    matched through it are not thereby the same person, and a stale contact card still
    listing a transferred address must never bridge the prior and next holders into one.
    Email-family types collapse like the lookup seam.
    """
    if identifier_type in EMAIL_FAMILY_IDENTIFIER_TYPES:
        placeholders = ",".join("?" for _ in EMAIL_FAMILY_IDENTIFIER_TYPES)
        row = conn.execute(
            f"SELECT 1 FROM identifiers WHERE identifier_type IN ({placeholders}) "
            "AND normalized_value = ? AND valid_until IS NOT NULL LIMIT 1",
            (*EMAIL_FAMILY_IDENTIFIER_TYPES, normalized_value),
        ).fetchone()
    else:
        row = conn.execute(
            "SELECT 1 FROM identifiers WHERE identifier_type = ? AND normalized_value = ? "
            "AND valid_until IS NOT NULL LIMIT 1",
            (identifier_type, normalized_value),
        ).fetchone()
    return row is not None


def restore_closed_tenure(
    conn: sqlite3.Connection,
    canonical_id: str,
    identifier_type: str,
    value: str,
    normalized_value: str,
    source: str,
    observed_at: str,
    *,
    valid_until: str,
) -> None:
    """Reconstruct a CLOSED ownership interval during projection replay (RZI-010).

    An owner release closes a tenure at its ``applied_at``; a rebuild replays the original
    provider signal and must land the SAME closed row ``[…, valid_until)`` the incremental
    path recorded — never an open row (the standing-removal guard's promise) and never
    nothing (which would erase the person's real history and desync rebuild from
    incremental). Idempotent: an existing row for this holder covering the tenure is left
    alone; a same-instant no-op interval (nothing held) writes nothing.
    """
    existing = conn.execute(
        "SELECT 1 FROM identifiers WHERE identifier_type = ? AND normalized_value = ? "
        "AND canonical_id = ? AND valid_until IS NOT NULL LIMIT 1",
        (identifier_type, normalized_value, canonical_id),
    ).fetchone()
    if existing is not None:
        return
    # Open at the latest earlier close (a prior succession), else since-forever.
    last_until = conn.execute(
        "SELECT MAX(valid_until) FROM identifiers "
        "WHERE identifier_type = ? AND normalized_value = ? AND valid_until <= ?",
        (identifier_type, normalized_value, valid_until),
    ).fetchone()[0]
    from universal_contacts.schemas.identifier_ownership import OWNERSHIP_EPOCH

    valid_from = last_until if last_until is not None else OWNERSHIP_EPOCH
    if valid_from >= valid_until:
        return  # empty tenure — nothing to restore
    stamp = _PEOPLE_DB.now_stamp()
    conn.execute(
        """INSERT INTO identifiers
           (canonical_id, identifier_type, value, normalized_value, source, observed_at,
            created_at, updated_at, ingested_at, valid_from, valid_until)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            canonical_id,
            identifier_type,
            value,
            normalized_value,
            source,
            observed_at,
            stamp,
            stamp,
            observed_at or stamp,
            valid_from,
            valid_until,
        ),
    )


def _require_one_row(rowcount: int, step: str) -> None:
    """Rowcount-verified interval mutation: anything but exactly one row is a hard fault."""
    if rowcount != 1:
        from universal_contacts.schemas.errors import StorageError

        raise StorageError(
            "Identifier-interval mutation touched an unexpected number of rows.",
            details={
                "step": step,
                "rowcount": rowcount,
                "user_action": "Report this; the transfer was rolled back with the transaction.",
            },
        )


def record_identifier_transfer(
    conn: sqlite3.Connection,
    identifier_type: str,
    raw_value: str,
    normalized_value: str,
    to_canonical_id: str,
    boundary_at: str,
    now: str,
    source: str,
    reason: str,
) -> dict[str, Any]:
    """Record an ownership boundary: close the prior holder's interval, open the successor's.

    An explicitly recorded act (never inferred from a gap or a name change) that touches ONLY
    the identifier intervals — settled attributions are never re-pointed. Idempotent and
    rowcount-verified; every path lands a corrections audit row rather than silently mutating.

    Outcomes (typed in the returned ``status``):
    - ``transferred``  — prior open interval closed at ``boundary_at``; successor opened there.
    - ``opened``       — no prior holder existed; the successor's interval opens at the boundary
                         (the value's earliest interval — an observation before it resolves to
                         nobody, never to the nearest holder).
    - ``already_held`` — the successor already holds the value from exactly this boundary
                         (or an epoch-open mapping with no boundary to correct): no-op.
    - ``corrected``    — the successor already holds it from a DIFFERENT recorded boundary;
                         both intervals close/reopen at the corrected date and the correction
                         is itself recorded (never a silent replacement).
    """
    from universal_contacts.schemas.errors import ResolutionError

    # Family grain: a VALUE's tenure spans every email-family type it was observed under
    # (a card asserts `email`, the calendar asserts `calendar_email` — one address, one
    # tenure). The lookup seam collapses the family; the transfer must close it the same
    # way, or one type's row stays open and the family lookup turns ambiguous.
    if identifier_type in EMAIL_FAMILY_IDENTIFIER_TYPES:
        placeholders = ",".join("?" for _ in EMAIL_FAMILY_IDENTIFIER_TYPES)
        rows = conn.execute(
            f"""SELECT seq, canonical_id, valid_from, valid_until FROM identifiers
               WHERE identifier_type IN ({placeholders}) AND normalized_value = ?
               ORDER BY valid_from""",
            (*EMAIL_FAMILY_IDENTIFIER_TYPES, normalized_value),
        ).fetchall()
    else:
        rows = conn.execute(
            """SELECT seq, canonical_id, valid_from, valid_until FROM identifiers
               WHERE identifier_type = ? AND normalized_value = ?
               ORDER BY valid_from""",
            (identifier_type, normalized_value),
        ).fetchall()
    open_rows = [r for r in rows if r[3] is None]
    open_holders = {str(r[1]) for r in open_rows}
    if len(open_holders) > 1:
        raise ResolutionError(
            "The value is currently claimed by more than one person — resolve the split "
            "before recording a transfer.",
            details={
                "step": "identifier_transfer",
                "identifier_type": identifier_type,
                "open_holders": len(open_holders),
                "user_action": "Merge or quarantine the split records first.",
            },
        )
    open_row = open_rows[0] if open_rows else None

    if open_row is None:
        # No current holder: the successor's interval simply opens at the boundary. Any closed
        # history must precede it (the non-overlap trigger enforces this on insert).
        stamp = _PEOPLE_DB.now_stamp()
        conn.execute(
            """INSERT INTO identifiers
               (canonical_id, identifier_type, value, normalized_value, source, observed_at,
                created_at, updated_at, ingested_at, valid_from, valid_until)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)""",
            (
                to_canonical_id,
                identifier_type,
                raw_value,
                normalized_value,
                source,
                now,
                stamp,
                stamp,
                now,
                boundary_at,
            ),
        )
        write_correction(
            conn,
            "identifier_transfer",
            to_canonical_id,
            reason,
            source,
            now,
            field=f"{identifier_type}:{normalized_value}",
            new_value=boundary_at,
        )
        return {"status": "opened", "closed": 0, "opened": 1}

    _open_seq, open_holder, open_from, _ = open_row
    open_seqs = [r[0] for r in open_rows]

    if open_holder == to_canonical_id:
        if open_from == boundary_at:
            return {"status": "already_held", "closed": 0, "opened": 0}
        if open_from == "0001-01-01T00:00:00+00:00":
            # The successor holds it since-forever (an unqualified observation) and the owner
            # is DECLARING when the tenure began: narrow the left bound to the boundary —
            # every open family row (the tenure is one, its type rows are several).
            for row_seq in open_seqs:
                cur = conn.execute(
                    "UPDATE identifiers SET valid_from = ?, updated_at = ? WHERE seq = ?",
                    (boundary_at, now, row_seq),
                )
                _require_one_row(cur.rowcount, "identifier_transfer_bound")
            write_correction(
                conn,
                "identifier_transfer",
                to_canonical_id,
                reason,
                source,
                now,
                field=f"{identifier_type}:{normalized_value}",
                old_value=open_from,
                new_value=boundary_at,
            )
            return {"status": "bounded", "closed": 0, "opened": 1}
        # Boundary correction: the successor holds it from a different recorded boundary.
        prior = [r for r in rows if r[3] == open_from]
        if not prior:
            raise ResolutionError(
                "Cannot correct an ownership boundary with no adjoining prior interval.",
                details={
                    "step": "identifier_transfer_correction",
                    "identifier_type": identifier_type,
                    "recorded_from": open_from,
                    "user_action": "Record the transfer against the actual prior holder first.",
                },
            )
        prior_seqs = [r[0] for r in prior]
        if boundary_at < open_from:
            # Moving earlier: shrink the prior intervals first, then grow the successor's.
            for row_seq in prior_seqs:
                cur = conn.execute(
                    "UPDATE identifiers SET valid_until = ?, updated_at = ? WHERE seq = ?",
                    (boundary_at, now, row_seq),
                )
                _require_one_row(cur.rowcount, "identifier_transfer_correction")
            for row_seq in open_seqs:
                cur = conn.execute(
                    "UPDATE identifiers SET valid_from = ?, updated_at = ? WHERE seq = ?",
                    (boundary_at, now, row_seq),
                )
                _require_one_row(cur.rowcount, "identifier_transfer_correction")
        else:
            # Moving later: shrink the successors first, then grow the priors.
            for row_seq in open_seqs:
                cur = conn.execute(
                    "UPDATE identifiers SET valid_from = ?, updated_at = ? WHERE seq = ?",
                    (boundary_at, now, row_seq),
                )
                _require_one_row(cur.rowcount, "identifier_transfer_correction")
            for row_seq in prior_seqs:
                cur = conn.execute(
                    "UPDATE identifiers SET valid_until = ?, updated_at = ? WHERE seq = ?",
                    (boundary_at, now, row_seq),
                )
                _require_one_row(cur.rowcount, "identifier_transfer_correction")
        write_correction(
            conn,
            "identifier_transfer_correction",
            str(prior[0][1]),
            reason,
            source,
            now,
            field=f"{identifier_type}:{normalized_value}",
            old_value=open_from,
            new_value=boundary_at,
            entity_b_canonical_id=to_canonical_id,
        )
        return {"status": "corrected", "closed": 1, "opened": 1}

    if boundary_at <= open_from:
        raise ResolutionError(
            "Transfer boundary precedes the current holder's own start — that is a correction "
            "of the earlier succession, not a new transfer.",
            details={
                "step": "identifier_transfer",
                "identifier_type": identifier_type,
                "current_holder_from": open_from,
                "boundary_at": boundary_at,
                "user_action": "Correct the earlier boundary, or pick a later transfer date.",
            },
        )

    for row_seq in [r[0] for r in open_rows]:
        cur = conn.execute(
            "UPDATE identifiers SET valid_until = ?, updated_at = ? WHERE seq = ?",
            (boundary_at, now, row_seq),
        )
        _require_one_row(cur.rowcount, "identifier_transfer_close")
    stamp = _PEOPLE_DB.now_stamp()
    conn.execute(
        """INSERT INTO identifiers
           (canonical_id, identifier_type, value, normalized_value, source, observed_at,
            created_at, updated_at, ingested_at, valid_from, valid_until)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)""",
        (
            to_canonical_id,
            identifier_type,
            raw_value,
            normalized_value,
            source,
            now,
            stamp,
            stamp,
            now,
            boundary_at,
        ),
    )
    write_correction(
        conn,
        "identifier_transfer",
        str(open_holder),
        reason,
        source,
        now,
        field=f"{identifier_type}:{normalized_value}",
        old_value=open_from,
        new_value=boundary_at,
        entity_b_canonical_id=to_canonical_id,
    )
    return {"status": "transferred", "closed": 1, "opened": 1}


# ── Merge snapshot / undo row access (merge-provenance-undo) ──────────────────────

_PERSON_STATE_KEYS = (
    "canonical_id", "preferred_name", "entity_kind", "entity_kind_source", "birth_year",
    "created_at", "updated_at", "is_active", "merged_into_canonical_id", "merged_at",
    "forgotten_at",
)  # fmt: skip

_IDENTIFIER_ROW_KEYS = (
    "seq", "canonical_id", "identifier_type", "value", "normalized_value", "source",
    "observed_at", "created_at", "updated_at", "ingested_at", "valid_from", "valid_until",
)  # fmt: skip
_IDENTIFIER_ROW_COLUMNS = ", ".join(_IDENTIFIER_ROW_KEYS)


def get_person_state(conn: sqlite3.Connection, canonical_id: str) -> dict[str, Any] | None:
    """Every person field a merge snapshot or an undo check reads (any row, live or not)."""
    row = conn.execute(
        "SELECT id, preferred_name, COALESCE(entity_kind, 'person'), entity_kind_source, "
        "birth_year, created_at, updated_at, COALESCE(is_active, 1), merged_into_canonical_id, "
        "merged_at, forgotten_at FROM persons WHERE id = ?",
        (canonical_id,),
    ).fetchone()
    return dict(zip(_PERSON_STATE_KEYS, row, strict=True)) if row is not None else None


def get_entity_kind_assertion(conn: sqlite3.Connection, canonical_id: str) -> dict[str, str] | None:
    row = conn.execute(
        "SELECT entity_kind, asserted_at FROM entity_kind_assertions WHERE canonical_id = ?",
        (canonical_id,),
    ).fetchone()
    return {"entity_kind": str(row[0]), "asserted_at": str(row[1])} if row is not None else None


def name_variant_rows(conn: sqlite3.Connection, canonical_id: str) -> list[dict[str, Any]]:
    """Exact ``name_variants`` rows for one person, in insertion order."""
    keys = ("variant", "source", "observed_count", "created_at", "updated_at")
    rows = conn.execute(
        "SELECT variant, source, observed_count, created_at, updated_at FROM name_variants "
        "WHERE canonical_id = ? ORDER BY seq",
        (canonical_id,),
    ).fetchall()
    return [dict(zip(keys, row, strict=True)) for row in rows]


def identifier_rows_for_person(conn: sqlite3.Connection, canonical_id: str) -> list[dict[str, Any]]:
    """Every identifier row a person holds — open and closed tenures — ordered by ``seq``."""
    rows = conn.execute(
        f"SELECT {_IDENTIFIER_ROW_COLUMNS} FROM identifiers WHERE canonical_id = ? ORDER BY seq",
        (canonical_id,),
    ).fetchall()
    return [dict(zip(_IDENTIFIER_ROW_KEYS, row, strict=True)) for row in rows]


def identifier_rows_by_seq(
    conn: sqlite3.Connection, seqs: Collection[int]
) -> dict[int, dict[str, Any]]:
    """Current state of specific identifier rows, keyed by ``seq`` (missing = deleted)."""
    found: dict[int, dict[str, Any]] = {}
    for seq in seqs:
        row = conn.execute(
            f"SELECT {_IDENTIFIER_ROW_COLUMNS} FROM identifiers WHERE seq = ?", (seq,)
        ).fetchone()
        if row is not None:
            found[int(seq)] = dict(zip(_IDENTIFIER_ROW_KEYS, row, strict=True))
    return found


def move_identifier_row(
    conn: sqlite3.Connection, seq: int, from_id: str, to_id: str, now: str, *, step: str
) -> None:
    """Repoint ONE identifier row by its ``seq``; anything but exactly one row is a hard fault."""
    cursor = conn.execute(
        "UPDATE identifiers SET canonical_id = ?, updated_at = ? WHERE seq = ? AND canonical_id = ?",
        (to_id, now, seq, from_id),
    )
    _require_one_row(cursor.rowcount, step)


def candidate_statuses_naming(
    conn: sqlite3.Connection, canonical_ids: Collection[str]
) -> dict[str, str]:
    """``candidate_id -> status`` for every merge candidate naming any of these people."""
    statuses: dict[str, str] = {}
    for chunk in in_chunks(sorted(set(canonical_ids)), SQL_IN_CHUNK // 2):
        marks = _marks(len(chunk))
        rows = conn.execute(
            f"SELECT id, status FROM merge_candidates WHERE a_canonical_id IN ({marks}) "
            f"OR b_canonical_id IN ({marks})",
            (*chunk, *chunk),
        ).fetchall()
        statuses.update((str(row[0]), str(row[1])) for row in rows)
    return dict(sorted(statuses.items()))


def owner_fact_ids_naming(conn: sqlite3.Connection, canonical_id: str) -> list[str]:
    """Correction IDs of the owner facts recorded directly on this person."""
    rows = conn.execute(
        "SELECT correction_id FROM corrections WHERE correction_type = 'owner_fact' "
        "AND (entity_canonical_id = ? OR entity_b_canonical_id = ?) ORDER BY rowid",
        (canonical_id, canonical_id),
    ).fetchall()
    return [str(row[0]) for row in rows]


def repoint_directory_cards(conn: sqlite3.Connection, from_id: str, to_id: str) -> int:
    """Activated directory cards follow a merged person to the survivor."""
    cursor = conn.execute(
        "UPDATE directory_cards SET activated_canonical_id = ? WHERE activated_canonical_id = ?",
        (to_id, from_id),
    )
    return int(cursor.rowcount)


def return_directory_cards(conn: sqlite3.Connection, survivor_id: str, restored_id: str) -> int:
    """Hand back the cards whose card ID the restored person holds again (merge undo)."""
    cursor = conn.execute(
        """UPDATE directory_cards SET activated_canonical_id = ?
           WHERE activated_canonical_id = ? AND card_id IN (
               SELECT value FROM identifiers
               WHERE canonical_id = ? AND identifier_type = 'apple_contact_id')""",
        (restored_id, survivor_id, restored_id),
    )
    return int(cursor.rowcount)


def restore_merged_person(
    conn: sqlite3.Connection,
    canonical_id: str,
    *,
    preferred_name: str,
    entity_kind: str,
    entity_kind_source: str | None,
    birth_year: int | None,
    is_active: bool,
    now: str,
) -> None:
    """Bring a merged-away person back as their own record with their pre-merge fields."""
    conn.execute(
        "UPDATE persons SET is_active = ?, merged_into_canonical_id = NULL, merged_at = NULL, "
        "preferred_name = ?, entity_kind = ?, entity_kind_source = ?, birth_year = ?, "
        "updated_at = ? WHERE id = ?",
        (
            1 if is_active else 0,
            preferred_name,
            entity_kind,
            entity_kind_source,
            birth_year,
            now,
            canonical_id,
        ),
    )


def restore_entity_kind_assertion(
    conn: sqlite3.Connection, canonical_id: str, entity_kind: str, asserted_at: str, now: str
) -> None:
    """Put back the owner's entity-kind assertion exactly as it stood before the merge."""
    conn.execute(
        """INSERT INTO entity_kind_assertions
               (canonical_id, entity_kind, asserted_at, created_at, updated_at)
           VALUES (?, ?, ?, ?, ?)
           ON CONFLICT(canonical_id) DO UPDATE SET
               entity_kind = excluded.entity_kind,
               asserted_at = excluded.asserted_at,
               updated_at = excluded.updated_at""",
        (canonical_id, entity_kind, asserted_at, now, now),
    )


def restore_name_variants(
    conn: sqlite3.Connection, canonical_id: str, variants: list[dict[str, Any]]
) -> None:
    """Make a person's ``name_variants`` equal the snapshotted rows."""
    # The set difference is computed first: independent ``NOT IN`` batches would each delete
    # the rows another batch means to keep.
    keep = {str(v["variant"]) for v in variants}
    current = [
        str(row[0])
        for row in conn.execute(
            "SELECT variant FROM name_variants WHERE canonical_id = ? ORDER BY variant",
            (canonical_id,),
        ).fetchall()
    ]
    for chunk in in_chunks([variant for variant in current if variant not in keep]):
        conn.execute(
            f"DELETE FROM name_variants WHERE canonical_id = ? AND variant IN ({_marks(len(chunk))})",
            (canonical_id, *chunk),
        )
    for variant in variants:
        conn.execute(
            """INSERT INTO name_variants
                   (canonical_id, variant, source, observed_count, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?)
               ON CONFLICT(canonical_id, variant) DO UPDATE SET
                   source = excluded.source,
                   observed_count = excluded.observed_count,
                   created_at = excluded.created_at,
                   updated_at = excluded.updated_at""",
            (
                canonical_id,
                variant["variant"],
                variant["source"],
                variant["observed_count"],
                variant["created_at"],
                variant["updated_at"],
            ),
        )


def subtract_name_variant(
    conn: sqlite3.Connection, canonical_id: str, variant: str, delta: int
) -> None:
    """Take back the observations a merge carried onto the survivor; drop an emptied variant."""
    conn.execute(
        "UPDATE name_variants SET observed_count = observed_count - ? "
        "WHERE canonical_id = ? AND variant = ?",
        (delta, canonical_id, variant),
    )
    conn.execute(
        "DELETE FROM name_variants WHERE canonical_id = ? AND variant = ? AND observed_count <= 0",
        (canonical_id, variant),
    )


def name_variant_counts(
    conn: sqlite3.Connection, canonical_id: str, variants: Collection[str]
) -> list[tuple[str, int]]:
    """Current ``(variant, observed_count)`` on a person for the named variants."""
    wanted = set(variants)
    return sorted(
        (str(row["variant"]), int(row["observed_count"]))
        for row in name_variant_rows(conn, canonical_id)
        if row["variant"] in wanted
    )


def get_veto_pair(conn: sqlite3.Connection, a_id: str, b_id: str) -> dict[str, str] | None:
    """The canonical-level veto row for a pair, if any."""
    min_id, max_id = sorted((a_id, b_id))
    row = conn.execute(
        "SELECT reason, vetoed_at FROM veto_pairs WHERE a_canonical_id = ? AND b_canonical_id = ?",
        (min_id, max_id),
    ).fetchone()
    return {"reason": str(row[0]), "vetoed_at": str(row[1])} if row is not None else None


def veto_is_carried(conn: sqlite3.Connection, a_id: str, b_id: str) -> bool:
    """True when the pair's veto stands only because a merge carried it (never asserted)."""
    min_id, max_id = sorted((a_id, b_id))
    row = conn.execute(
        "SELECT origin FROM veto_pairs WHERE a_canonical_id = ? AND b_canonical_id = ?",
        (min_id, max_id),
    ).fetchone()
    return row is not None and row[0] == VETO_ORIGIN_MERGE


def standing_merge_snapshots_into(
    conn: sqlite3.Connection, survivor_id: str, *, except_seq: int
) -> list[str]:
    """Snapshots of the other merges into this person that still stand (not undone)."""
    rows = conn.execute(
        "SELECT m.pre_merge_snapshot_json FROM merge_log m "
        "WHERE m.merged_into_canonical_id = ? AND m.seq <> ? "
        f"AND m.pre_merge_snapshot_json IS NOT NULL AND {ACTIVE_MERGE_SQL.format(m='m')} "
        "ORDER BY m.seq",
        (survivor_id, except_seq),
    ).fetchall()
    return [str(row[0]) for row in rows]


def delete_veto_pair(conn: sqlite3.Connection, a_id: str, b_id: str) -> None:
    min_id, max_id = sorted((a_id, b_id))
    conn.execute(
        "DELETE FROM veto_pairs WHERE a_canonical_id = ? AND b_canonical_id = ?", (min_id, max_id)
    )
