## ADDED Requirements

### Requirement: Durable person ID registry
The store SHALL keep every `person_id` ever issued in `person_id_registry`, SHALL never delete a registry row, and SHALL make the registry, not `persons`, the reference target for person-scoped ledgers.

#### Scenario: Registry schema
- **WHEN** `create_tables()` initializes the database
- **THEN** `person_id_registry` has `person_id` (TEXT PK non-empty), `status` (CHECK in `live`, `merged`, `dormant`, `forgotten`), `redirect_to` (non-NULL exactly when `status = 'merged'`), `contact_revision` (INTEGER NOT NULL DEFAULT 0), `minted_at`, `status_changed_at`, `cause`, `created_at` and `updated_at`, and is registered as `STATE_META` in `PeopleDB.TABLE_CATEGORIES`
- **AND** inserting a `persons` row whose `id` has no registry row is rejected by a trigger

#### Scenario: Person-scoped ledgers reference the registry
- **WHEN** a table that records claims, review decisions or owner bindings about a person is created by any change
- **THEN** its person column declares `REFERENCES person_id_registry(person_id)`, so deleting and re-creating `persons` rows with `foreign_keys = ON` never violates it

#### Scenario: One contact_revision
- **WHEN** a claim write, merge, undo or split changes a person's card
- **THEN** the person's `person_id_registry.contact_revision` is incremented by `registry.bump_revision` in the same transaction, and no other table in the store holds a per-person revision

#### Scenario: Split allocations are appended
- **WHEN** a split moves claims to a new person
- **THEN** `claim_allocations` (`allocation_id`, `claim_id`, `from_person_id`, `to_person_id`, `split_event_id`, `allocated_at`, `created_at`, `updated_at`; `LOG_APPEND`) gains one row per moved claim, and no row of it is updated or deleted

#### Scenario: Every new table has a category and a reset rule
- **WHEN** `assert_table_categories` runs on a migrated store
- **THEN** `person_id_registry`, `person_records` and `feed_meta` are `STATE_META`, `change_events` and `claim_allocations` are `LOG_APPEND`, the staging tables are `DERIVED`, each has `created_at` and `updated_at`, and `reset_identity_projection()` leaves every row of the first five unchanged

#### Scenario: Registry rows are never deleted
- **WHEN** any operation, including rebuild, forget and migration, runs
- **THEN** no row is deleted from `person_id_registry`; only `status`, `redirect_to`, `contact_revision`, `status_changed_at`, `cause` and `updated_at` change

### Requirement: Source-record membership ledger
The store SHALL record in `person_records` which durable source records belong to which `person_id`, keyed by an opaque record key that never contains an email address or phone number.

#### Scenario: Membership schema
- **WHEN** `create_tables()` initializes the database
- **THEN** `person_records` has `record_key`, `person_id` (FK registry), `bound_at`, `released_at`, `release_reason` (CHECK in `merged_away`, `split`, `forget`, `source_deleted` or NULL), `created_at` and `updated_at`, with a partial unique index on `record_key WHERE released_at IS NULL`

#### Scenario: Record keys
- **WHEN** a finding is projected
- **THEN** its record key is `rec:<source>:<card id>` when the signal carries an `apple_contact_id`, came from a `directory_cards` row, or carries a vCard or JSContact UID, and `obs:<finding id>` otherwise; the key is computed by one pure function of the stored finding
- **AND** a person created by an owner action without a source record gets `rec:owner:<correction_id>`

### Requirement: Change-event ledger
The store SHALL append every downstream-visible change to `change_events` in the transaction that makes it, and SHALL keep the feed epoch and cursor key in `feed_meta`.

#### Scenario: Feed schema
- **WHEN** `create_tables()` initializes the database
- **THEN** `change_events` has `seq` (INTEGER PK AUTOINCREMENT), `event_id`, `kind` (CHECK in `person_created`, `merged`, `unmerged`, `split`, `forgotten`, `claim_changed`, `dormant`, `reactivated`), `person_id`, `related_ids_json`, `contact_revision`, `fields_json`, `cause`, `recorded_at`, `created_at` and `updated_at`
- **AND** `feed_meta` has exactly one row (`id = 1`) with `epoch`, `cursor_key` (32 random bytes), `created_at` and `updated_at`
- **AND** no row of `change_events` is updated or deleted; events hold IDs, field names, revisions, causes and timestamps only, never a name or identifier value

### Requirement: Migration of an existing store
Opening a store created before this change SHALL seed the registry and membership from the current projection in one idempotent transaction, keeping every existing canonical ID.

#### Scenario: First open after upgrade
- **WHEN** a pre-change store is opened
- **THEN** active untombstoned `persons` rows become `live`, soft-deleted rows become `merged` with `redirect_to = merged_into_canonical_id`, tombstoned rows become `forgotten`, each projected finding's record key is bound to the live end of its canonical ID's redirect chain, `feed_meta` is created, and no change event is back-filled
- **AND** a record key projected into two different live IDs is bound to neither and reported as `held` (count only)
- **AND** opening the store again changes nothing

## MODIFIED Requirements

### Requirement: Durable candidate findings and projection replay state
The store SHALL persist raw asserted signals in `identity_candidate_findings`, track projection replay outcomes in `identity_projection_state`, keep all merge provenance through a rebuild, and rebuild the derived projection by staging and validating it before publishing it in one transaction.

#### Scenario: Append-only candidate findings and replay state schema
- **WHEN** identity signals are asserted and projected
- **THEN** `identity_candidate_findings` stores `id` (PK), `content_hash`, `signal_json`, `source`, `observed_at`, `emitted_at`, `created_at`, and `updated_at` (indexed on `emitted_at` and `source`)
- **AND** `identity_projection_state` stores `finding_id` (PK FK `identity_candidate_findings(id)`), `canonical_id`, `status`, `projected_at`, `error`, `input_digest`, `projection_version`, `replay_hits`, `resolve_count`, `last_replayed_at`, `created_at`, and `updated_at` (indexed on `status`, `input_digest`, and `canonical_id`)

#### Scenario: Destructive projection reset preserves durable ledgers
- **WHEN** a rebuild publishes a staged projection
- **THEN** it replaces rows only in the derived tables `identity_projection_state`, `identifiers`, `name_variants`, `soft_match_log`, `merge_candidates`, `persons`, and `persons_fts`, in one transaction, and every other table keeps every row
- **AND** it deletes nothing from `merge_log` and appends one marker event (`merge_type = 'rebuild'`, `source = 'rebuild'`, `merged_from_canonical_id = merged_into_canonical_id = '*'`); an event with a smaller `seq` than the newest marker keeps its `person_id`s but is never undoable (`preview_undo` reports `superseded_by_rebuild`) because its identifier rows were re-created
- **AND** durable logs and owner ledgers (`identity_candidate_findings`, `corrections`, `merge_veto`, `veto_pairs`, `entity_kind_assertions`, `directory_cards`, `directory_identifiers`, `sync_state`, `phone_enrichment`, `family_candidate_suggestions`, `person_id_registry`, `person_records`, `change_events`, `feed_meta`) remain intact
- **AND** findings replay in append order (`emitted_at`, then insertion order)
