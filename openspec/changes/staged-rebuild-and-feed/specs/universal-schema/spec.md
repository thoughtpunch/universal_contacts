## ADDED Requirements

### Requirement: Change-event ledger
The store SHALL append every downstream-visible change to `change_events` in the transaction that makes it, and SHALL keep the feed epoch and cursor key in `feed_meta`.

#### Scenario: Feed schema
- **WHEN** the migrations have run
- **THEN** `change_events` has `seq` (INTEGER PK AUTOINCREMENT), `event_id`, `kind` (CHECK in `person_created`, `merged`, `unmerged`, `split`, `forgotten`, `claim_changed`, `dormant`, `reactivated`), `person_id`, `related_ids_json`, `contact_revision`, `fields_json`, `cause`, `recorded_at`, `created_at` and `updated_at`, registered as `LOG_APPEND`
- **AND** `feed_meta` has exactly one row (`id = 1`) with `epoch`, `cursor_key` (32 random bytes), `created_at` and `updated_at`, registered as `STATE_META`
- **AND** no row of `change_events` is updated or deleted; events hold IDs, field names, revisions, causes and timestamps only, never a name or identifier value

#### Scenario: Events from every lifecycle operation
- **WHEN** a new person, merge, undo, split, explicit bind, source deletion, record return or forget commits
- **THEN** its events (`person_created`, `merged`, `unmerged`, `person_created` then `split`, `reactivated` or `claim_changed`, `dormant`, `reactivated`, `forgotten`) are appended in that same transaction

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
- **AND** it deletes nothing from `merge_log` and appends one marker event (`merge_type = 'rebuild'`, `source = 'rebuild'`, `merged_from_canonical_id = merged_into_canonical_id = '*'`); an event with a smaller `seq` than the newest marker keeps its `person_id`s, is listed with `superseded_by_rebuild`, and is never undoable (`preview_undo` reports `superseded_by_rebuild`) because its identifier rows were re-created
- **AND** the replay treats two records holding the two sides of a key-bound veto as vetoed, so it never merges them automatically
- **AND** durable logs and owner ledgers (`identity_candidate_findings`, `corrections`, `merge_veto`, `veto_pairs`, `entity_kind_assertions`, `directory_cards`, `directory_identifiers`, `sync_state`, `phone_enrichment`, `family_candidate_suggestions`, `person_id_registry`, `person_records`, `change_events`, `feed_meta`) remain intact
- **AND** findings replay in append order (`emitted_at`, then insertion order)
