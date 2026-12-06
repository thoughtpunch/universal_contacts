## MODIFIED Requirements

### Requirement: Append-only merge provenance and veto ledgers
The store SHALL record every merge, split, and merge undo in `merge_log` with enough provenance and pre-merge state to reverse a merge exactly, and SHALL persist owner rejections and post-split barriers in `merge_veto` and `veto_pairs`.

#### Scenario: Reversible merge provenance log
- **WHEN** a hard merge, soft merge, name-only merge, owner correction merge, owner fold, split, or undo executes
- **THEN** `merge_log` appends a row with `seq` (INTEGER PK AUTOINCREMENT), `merged_from_canonical_id`, `merged_into_canonical_id`, `reason`, `merged_at`, `created_at`, `updated_at`, `merge_type`, `confidence`, and `source_identifiers_snapshot` (JSON)
- **AND** the row carries `event_id` (unique), `source` (`cli`, `mcp`, `import:<label>`, or `auto`), `confirmation_token` when a person confirmed it, `snapshot_version`, `pre_merge_snapshot_json` (every moved identifier row, the absorbed person's names and fields, carried vetoes, and candidate transitions), and `undoes_seq` for an undo (unique, so a merge cannot be undone twice)
- **AND** the columns are added by an additive migration; rows written before the migration get `event_id = 'legacy-<seq>'` and no snapshot

#### Scenario: Source-item and canonical-level veto ledgers
- **WHEN** a merge candidate is rejected, a person is split, a merge is undone, or a shared hard identifier is quarantined
- **THEN** `merge_veto` stores source-item barriers (`seq`, `a_source_item_id`, `b_source_item_id`, `vetoed_at`, `reason`, `created_at`, `updated_at`, `UNIQUE(a_source_item_id, b_source_item_id)`)
- **AND** a distinct-person decision (a rejected candidate, a split, an undone merge, an owner `not_same` fact) is also bound in `merge_veto` to the identity keys each side holds, one row per pair of keys with source items of the form `key:<identifier type>:<normalized value>` (the email family shares the type `email`; employer, title, department and web-page attributes are never keys), so the decision does not depend on canonical IDs
- **AND** `veto_pairs` stores canonical-level barriers (`a_canonical_id`, `b_canonical_id`, `vetoed_at`, `reason`, `created_at`, `updated_at`, `PRIMARY KEY (a_canonical_id, b_canonical_id)`)
- **AND** `veto_pairs.origin` (nullable, added by an additive migration) is `merge` for a veto that stands on a person only because a merge carried it over from a record they absorbed, and `NULL` for a veto asserted on the pair itself; undoing a merge removes only a `merge` veto that no other standing merge into the same person still supports

### Requirement: Durable candidate findings and projection replay state
The store SHALL persist raw asserted signals in `identity_candidate_findings`, track projection replay outcomes in `identity_projection_state`, and keep all merge provenance through a destructive projection reset.

#### Scenario: Append-only candidate findings and replay state schema
- **WHEN** identity signals are asserted and projected
- **THEN** `identity_candidate_findings` stores `id` (PK), `content_hash`, `signal_json`, `source`, `observed_at`, `emitted_at`, `created_at`, and `updated_at` (indexed on `emitted_at` and `source`)
- **AND** `identity_projection_state` stores `finding_id` (PK FK `identity_candidate_findings(id)`), `canonical_id`, `status`, `projected_at`, `error`, `input_digest`, `projection_version`, `replay_hits`, `resolve_count`, `last_replayed_at`, `created_at`, and `updated_at` (indexed on `status`, `input_digest`, and `canonical_id`)

#### Scenario: Destructive projection reset preserves durable ledgers
- **WHEN** `reset_identity_projection()` clears derived projection tables for a replay rebuild
- **THEN** it deletes every row from `identity_projection_state`, `identifiers`, `name_variants`, `soft_match_log`, `merge_candidates`, `persons`, and `persons_fts`
- **AND** it deletes nothing from `merge_log`: every merge, split and undo event and every snapshot stays, and one marker event (`merge_type = 'rebuild'`, `source = 'rebuild'`, `merged_from_canonical_id = merged_into_canonical_id = '*'`) is appended
- **AND** an event with a smaller `seq` than the newest marker names records as they were before the rebuild; it is listed with `superseded_by_rebuild`, is never undoable (`preview_undo` reports `superseded_by_rebuild`), and merges the replay re-derives are appended after the marker as new events
- **AND** the CLI `rebuild` command clears the same derived tables through the same operation and deletes no merge event, veto or correction
- **AND** the replay treats two records holding the two sides of a key-bound veto as vetoed, so it never merges them automatically; after the replay each key-bound veto is written back to `veto_pairs` for the rebuilt records, and a user-confirmed owner stays `user_confirmed` on the rebuilt record that holds the owner's identity keys
- **AND** findings replay in append order (`emitted_at`, then insertion order)
- **AND** durable logs and owner ledgers (`identity_candidate_findings`, `corrections`, `merge_veto`, `veto_pairs`, `entity_kind_assertions`, `directory_cards`, `directory_identifiers`, `sync_state`, `phone_enrichment`, `family_candidate_suggestions`) remain intact
