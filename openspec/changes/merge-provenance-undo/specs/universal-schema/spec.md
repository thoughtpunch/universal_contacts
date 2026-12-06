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
- **AND** `veto_pairs` stores canonical-level barriers (`a_canonical_id`, `b_canonical_id`, `vetoed_at`, `reason`, `created_at`, `updated_at`, `PRIMARY KEY (a_canonical_id, b_canonical_id)`)
