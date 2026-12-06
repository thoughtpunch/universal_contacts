# Universal Schema Specification

## Purpose

Defines the canonical SQLite data model implemented in `universal_contacts.storage` for storing canonical people, time-sliced identifiers, raw directory cards, name variants and candidates, merge candidates, provenance logs, vetoes, owner corrections, projection replay state, phone enrichment cache, and full-text search indexes. All downstream capabilities treat this schema as fixed and additive-only.

## Requirements

### Requirement: Canonical persons table and lifecycle invariants
The store SHALL maintain canonical entities in the `persons` table with columns for identity, display name, owner provenance, active/merge status, entity kind, birth year, forget tombstones, and UTC ISO-8601 audit timestamps.

#### Scenario: Core columns and single-owner enforcement
- **WHEN** `create_tables()` initializes the database
- **THEN** `persons` contains `id` (TEXT PK non-empty), `preferred_name`, `is_owner` (INTEGER DEFAULT 0), `owner_source`, `owner_confirmed_at`, `created_at`, `updated_at`, `is_active` (INTEGER DEFAULT 1), `merged_into_canonical_id`, `merged_at`, `birth_year`, `forgotten_at`, `forgotten_reason`, `forgotten_scope`, `entity_kind` (TEXT DEFAULT `'person'`), and `entity_kind_source`
- **AND** partial unique index `persons_owner_unique` on `persons(is_owner) WHERE is_owner = 1` guarantees at most one owner row exists at any time

#### Scenario: Soft-delete merge pointers preserve lineage
- **WHEN** a canonical person is absorbed via soft-delete merge
- **THEN** the absorbed row sets `is_active = 0`, `merged_into_canonical_id` to the surviving canonical ID, and `merged_at` to the UTC ISO-8601 merge timestamp
- **AND** open merge candidates referencing the absorbed person are retired in the same transaction

#### Scenario: Forget tombstones preserve provenance joins
- **WHEN** the owner forgets a non-owner person
- **THEN** the `persons` row is retained (never hard-deleted) with `forgotten_at` (UTC ISO-8601), `forgotten_reason`, and `forgotten_scope` (`whole_person` or `this_context`) populated
- **AND** partial index `idx_persons_forgotten` on `persons(id) WHERE forgotten_at IS NOT NULL` supports index-only lookup of forgotten IDs while keeping `identifiers`, `merge_log`, `corrections`, and veto joins intact

#### Scenario: Entity kind classification facet
- **WHEN** a person row is stored or classified
- **THEN** `entity_kind` holds `'person'`, `'organization'`, or `'service'` (default `'person'`) and `entity_kind_source` records `'classifier'`, `'owner'`, or NULL

### Requirement: Time-sliced identifiers table and non-overlap enforcement
The store SHALL store observed identity keys in `identifiers` with half-open validity intervals `[valid_from, valid_until)` and SHALL enforce at most one holder per `(identifier_type, normalized_value)` at any instant at the database layer.

#### Scenario: Identifier schema and interval constraints
- **WHEN** `create_tables()` initializes `identifiers`
- **THEN** the table defines `seq` (INTEGER PK AUTOINCREMENT), `canonical_id` (FK `persons(id)`), `identifier_type`, `value`, `normalized_value`, `source`, `observed_at`, `created_at`, `updated_at`, `ingested_at`, `valid_from` (DEFAULT `'0001-01-01T00:00:00+00:00'`), and `valid_until` (`CHECK (valid_until IS NULL OR valid_until > valid_from)`)
- **AND** indexes `idx_identifiers_open_holder` (`UNIQUE` on `(identifier_type, normalized_value) WHERE valid_until IS NULL`), `idx_identifiers_lookup`, `idx_identifiers_canonical`, and `idx_identifiers_source` are created and verified present

#### Scenario: Overlapping ownership intervals are aborted by triggers
- **WHEN** an `INSERT` or `UPDATE` on `identifiers` would create two intervals for the same `(identifier_type, normalized_value)` that share any instant
- **THEN** `trg_identifiers_no_overlap_insert` or `trg_identifiers_no_overlap_update` raises `ABORT` with `'identifier ownership intervals overlap'`
- **AND** adjacent intervals `[a, b)` and `[b, c)` are permitted as a clean handover without overlap

#### Scenario: Closed historical tenure succession
- **WHEN** an identifier with a closed historical interval `[OWNERSHIP_EPOCH, boundary)` is re-observed for a new holder
- **THEN** `insert_identifier()` opens the successor row with `valid_from = boundary` and `valid_until = NULL`, preserving historical as-of attribution for the prior holder

### Requirement: Provider-qualified raw directory tables
The store SHALL store address-book directory snapshots in `directory_cards` and `directory_identifiers` keyed by `(source, card_id)` so external directories can be indexed as data without minting canonical persons until activated.

#### Scenario: Directory cards schema and activation provenance
- **WHEN** directory cards are stored
- **THEN** `directory_cards` uses `PRIMARY KEY (source, card_id)` and stores `display_name`, `relation_labels` (JSON array), `relation_names` (JSON array), `is_me`, `content_digest`, `ingested_at`, `activated_canonical_id`, `activation_provenance` (`'interaction'`, `'owner_pick'`, `'relation_seed'`, or NULL), `first_seen_at`, `last_seen_at`, `created_at`, and `updated_at`

#### Scenario: Cascading directory identifiers and lookup index
- **WHEN** identifiers for a directory card are stored in `directory_identifiers`
- **THEN** `directory_identifiers` uses `PRIMARY KEY (source, card_id, identifier_type, normalized_value)` with `FOREIGN KEY (source, card_id) REFERENCES directory_cards(source, card_id) ON DELETE CASCADE`
- **AND** `idx_directory_identifiers_lookup` indexes `(identifier_type, normalized_value)` for pull-driven activation probes

### Requirement: Name variants and candidate-only name inference tables
The store SHALL record observed display names in `name_variants` and candidate-only LLM name proposals in `name_candidates`, both cascade-deleted if their parent person row is deleted.

#### Scenario: Observed name variants deduplication
- **WHEN** display names are observed for a canonical person
- **THEN** `name_variants` records `seq`, `canonical_id` (FK `persons(id) ON DELETE CASCADE`), `variant`, `source`, `observed_count` (DEFAULT 1), `created_at`, and `updated_at` with `UNIQUE(canonical_id, variant)` and index `idx_name_variants_source`

#### Scenario: Fingerprinted name inference queue
- **WHEN** a name-poor person is queued for batch name inference
- **THEN** `name_candidates` stores `id` (PK), `canonical_id` (FK `persons(id) ON DELETE CASCADE`), `fingerprint`, `evidence_ids`, `candidate_name`, `confidence`, `rationale_code`, `abstain_reason`, `source`, `status` (DEFAULT `'queued'`), `run_id`, `enqueued_at`, `observed_at`, `created_at`, and `updated_at` with `UNIQUE(canonical_id, fingerprint)` and indexes on `status` and `canonical_id`

### Requirement: Merge review queue and soft-match observability tables
The store SHALL persist uncertain merge pairs in `merge_candidates` deduplicated by an order-independent pair key and SHALL log near-miss soft-match scores in `soft_match_log`.

#### Scenario: Order-independent merge candidate deduplication
- **WHEN** a candidate pair `{a, b}` is queued into `merge_candidates`
- **THEN** the table stores `id` (PK), `a_canonical_id`, `b_canonical_id`, `score`, `reasons` (JSON), `status` (DEFAULT `'pending'`), `created_at`, `updated_at`, `attempted_at`, `evidence_log` (JSON), `re_evaluated_at`, `veto_reason`, and `canonical_pair_key` (`min(a,b)\x1fmax(a,b)`)
- **AND** `UNIQUE` index `idx_merge_candidates_pair` on `canonical_pair_key` prevents duplicate unordered pairs while `idx_merge_candidates_b` and `idx_merge_candidates_status_score` support queue queries

#### Scenario: Soft-match near-miss logging
- **WHEN** a soft-key or name-only comparison scores at or above the soft-log floor without immediately merging
- **THEN** `soft_match_log` appends a row with `id` (PK), `a_canonical_id`, `b_canonical_id`, `score`, `reasons` (JSON), `logged_at`, `created_at`, and `updated_at`

### Requirement: Append-only merge provenance and veto ledgers
The store SHALL record every merge and split in `merge_log` and SHALL persist owner rejections and post-split barriers in `merge_veto` and `veto_pairs`.

#### Scenario: Reversible merge provenance log
- **WHEN** a hard merge, soft merge, name-only merge, owner correction merge, or split executes
- **THEN** `merge_log` appends a row with `seq` (INTEGER PK AUTOINCREMENT), `merged_from_canonical_id`, `merged_into_canonical_id`, `reason`, `merged_at`, `created_at`, `updated_at`, `merge_type`, `confidence`, and `source_identifiers_snapshot` (JSON)

#### Scenario: Source-item and canonical-level veto ledgers
- **WHEN** a merge candidate is rejected, a person is split, or a shared hard identifier is quarantined
- **THEN** `merge_veto` stores source-item barriers (`seq`, `a_source_item_id`, `b_source_item_id`, `vetoed_at`, `reason`, `created_at`, `updated_at`, `UNIQUE(a_source_item_id, b_source_item_id)`)
- **AND** `veto_pairs` stores canonical-level barriers (`a_canonical_id`, `b_canonical_id`, `vetoed_at`, `reason`, `created_at`, `updated_at`, `PRIMARY KEY (a_canonical_id, b_canonical_id)`)

### Requirement: Owner corrections, entity-kind assertions, and idempotency ledgers
The store SHALL maintain append-only owner mutation records in `corrections`, durable entity-kind overrides in `entity_kind_assertions`, and retry-deduplication entries in `correction_idempotency_keys`.

#### Scenario: Corrections audit table
- **WHEN** an owner mutation (identity rename, identifier add/remove/release/transfer, merge, split, forget, unforget, entity_kind, or note) is recorded
- **THEN** `corrections` appends a row with `correction_id` (PK), `corrected_by` (DEFAULT `'owner'`), `correction_type`, `entity_canonical_id`, `entity_b_canonical_id`, `field`, `old_value`, `new_value`, `reason`, `source`, `applied_at`, `created_at`, and `updated_at`
- **AND** indexes `idx_corrections_entity` and `idx_corrections_applied` support per-entity and chronological queries

#### Scenario: Durable entity-kind assertions and HTTP idempotency cache
- **WHEN** the owner reclassifies an entity kind or submits a correction with an idempotency key
- **THEN** `entity_kind_assertions` upserts `(canonical_id PK, entity_kind, asserted_at, created_at, updated_at)`
- **AND** `correction_idempotency_keys` stores `(idempotency_key PK, endpoint, response_json, created_at, updated_at)` using first-write-wins `INSERT OR IGNORE`

### Requirement: Durable candidate findings and projection replay state
The store SHALL persist raw asserted signals in `identity_candidate_findings` and track projection replay outcomes in `identity_projection_state`.

#### Scenario: Append-only candidate findings and replay state schema
- **WHEN** identity signals are asserted and projected
- **THEN** `identity_candidate_findings` stores `id` (PK), `content_hash`, `signal_json`, `source`, `observed_at`, `emitted_at`, `created_at`, and `updated_at` (indexed on `emitted_at` and `source`)
- **AND** `identity_projection_state` stores `finding_id` (PK FK `identity_candidate_findings(id)`), `canonical_id`, `status`, `projected_at`, `error`, `input_digest`, `projection_version`, `replay_hits`, `resolve_count`, `last_replayed_at`, `created_at`, and `updated_at` (indexed on `status`, `input_digest`, and `canonical_id`)

#### Scenario: Destructive projection reset preserves durable ledgers
- **WHEN** `reset_identity_projection()` clears derived projection tables for a replay rebuild
- **THEN** it deletes rows only from `identity_projection_state`, `identifiers`, `name_variants`, `merge_log`, `soft_match_log`, `merge_candidates`, `persons`, and `persons_fts`
- **AND** durable logs and owner ledgers (`identity_candidate_findings`, `corrections`, `merge_veto`, `veto_pairs`, `entity_kind_assertions`, `directory_cards`, `directory_identifiers`, `sync_state`, `phone_enrichment`, `family_candidate_suggestions`) remain intact

### Requirement: Enrichment cache, sync watermarks, family suggestions, FTS, and provenance views
The store SHALL maintain `phone_enrichment`, `sync_state`, `family_candidate_suggestions`, the `persons_fts` full-text index, and provider-grain provenance views.

#### Scenario: Phone enrichment cache and sync state tables
- **WHEN** `create_tables()` initializes state metadata tables
- **THEN** `phone_enrichment` defines `normalized_number` (PK), `entity_type`, `category`, `display_name`, `confidence`, `evidence_json`, `providers_used_json`, `geo_country`, `geo_region`, `carrier`, `timezones_json`, `line_type`, `provisional`, `name_source`, `enriched_at`, `stale`, `created_at`, and `updated_at` (indexed on `entity_type` and `stale`)
- **AND** `sync_state` defines `source` (PK), `watermark`, `last_sync_at`, `created_at`, and `updated_at`

#### Scenario: Family candidate suggestions table
- **WHEN** owner-confirmable family suggestions are generated from directory cards
- **THEN** `family_candidate_suggestions` stores `id` (PK), `card_id`, `source` (DEFAULT `'apple_contacts'`), `display_name`, `suggested_relation`, `score`, `evidence_json`, `evidence_digest` (UNIQUE), `status` (`pending` | `confirmed` | `rejected`), `resolved_at`, `created_at`, and `updated_at`

#### Scenario: FTS5 index and provider-grain provenance views
- **WHEN** `PeopleEngine.initialize()` finishes initialization
- **THEN** virtual table `persons_fts` (`canonical_id UNINDEXED`, `preferred_name`, `identifier_values`) is created when SQLite FTS5 is available
- **AND** views `identifiers_by_source`, `name_variants_by_source`, and `identity_candidate_findings_by_source` alias `source` as both `provider` and `source_id`
- **AND** every table is registered in `PeopleDB.TABLE_CATEGORIES` with additive, idempotent migrations (`BaseDB.add_column_if_missing`) so existing databases open without data loss
