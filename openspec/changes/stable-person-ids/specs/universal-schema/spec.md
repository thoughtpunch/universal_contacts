## ADDED Requirements

### Requirement: Person ID registry, anchors and change-event ledgers
The store SHALL keep every `person_id` ever minted in `person_id_registry`, the identity keys and source cards each `person_id` is bound to in `person_anchors`, and every downstream-visible change in `change_events`, and SHALL never delete rows from these tables.

#### Scenario: Registry, anchor and feed schema
- **WHEN** `create_tables()` initializes the database
- **THEN** `person_id_registry` has `person_id` (TEXT PK non-empty), `status` (CHECK in `live`, `merged`, `forgotten`, `dormant`), `redirect_to` (non-NULL only when `status = 'merged'`), `minted_at`, `status_changed_at`, `cause`, `created_at` and `updated_at`
- **AND** `person_anchors` has `anchor` (`key:<identifier_type>:<normalized_value>` or `card:<source>:<card_id>`), `person_id`, `bound_at`, `released_at`, `created_at` and `updated_at`, with a partial unique index on `anchor WHERE released_at IS NULL`
- **AND** `change_events` has `seq` (INTEGER PK AUTOINCREMENT), `event_id`, `kind` (CHECK in `person_created`, `merged`, `unmerged`, `split`, `forgotten`, `claim_changed`), `person_id`, `related_ids_json`, `fields_json`, `cause`, `recorded_at`, `created_at` and `updated_at`, and `feed_meta` holds one `epoch` value

#### Scenario: Ledgers are append-only
- **WHEN** any engine operation, including `reset_identity_projection()`, runs
- **THEN** no row is deleted from `person_id_registry`, `person_anchors` or `change_events`; registry rows change only `status`, `redirect_to`, `status_changed_at`, `cause` and `updated_at`, and anchor rows change only `released_at` and `updated_at`

#### Scenario: Migration seeds the registry from an existing store
- **WHEN** a store created before this change is opened
- **THEN** every `persons.id` becomes a `person_id` unchanged: active untombstoned rows as `live`, soft-deleted rows as `merged` with `redirect_to = merged_into_canonical_id`, tombstoned rows as `forgotten`
- **AND** open `identifiers` rows bind `key:` anchors, `apple_contact_id` rows and activated `directory_cards` bind `card:` anchors, and standing `merge_log` events after the newest rebuild marker are back-filled into `change_events` in `seq` order with `cause = 'backfill'`
- **AND** opening the store a second time changes nothing

## MODIFIED Requirements

### Requirement: Durable candidate findings and projection replay state
The store SHALL persist raw asserted signals in `identity_candidate_findings` and track projection replay outcomes in `identity_projection_state`.

#### Scenario: Append-only candidate findings and replay state schema
- **WHEN** identity signals are asserted and projected
- **THEN** `identity_candidate_findings` stores `id` (PK), `content_hash`, `signal_json`, `source`, `observed_at`, `emitted_at`, `created_at`, and `updated_at` (indexed on `emitted_at` and `source`)
- **AND** `identity_projection_state` stores `finding_id` (PK FK `identity_candidate_findings(id)`), `canonical_id`, `status`, `projected_at`, `error`, `input_digest`, `projection_version`, `replay_hits`, `resolve_count`, `last_replayed_at`, `created_at`, and `updated_at` (indexed on `status`, `input_digest`, and `canonical_id`)

#### Scenario: Destructive projection reset preserves durable ledgers
- **WHEN** `reset_identity_projection()` clears derived projection tables for a replay rebuild
- **THEN** it deletes rows only from `identity_projection_state`, `identifiers`, `name_variants`, `soft_match_log`, `merge_candidates`, `persons`, and `persons_fts`, and appends one `merge_type = 'rebuild'` marker row to `merge_log` without deleting any `merge_log` row
- **AND** durable logs and owner ledgers (`identity_candidate_findings`, `merge_log`, `corrections`, `merge_veto`, `veto_pairs`, `entity_kind_assertions`, `directory_cards`, `directory_identifiers`, `sync_state`, `phone_enrichment`, `family_candidate_suggestions`, `person_id_registry`, `person_anchors`, `change_events`, `feed_meta`) remain intact
