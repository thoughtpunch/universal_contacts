## ADDED Requirements

### Requirement: Claims reference the durable ID registry
The store SHALL keep Claims in an append-only `claims` table and split allocations in an append-only `claim_allocations` table, both referencing `person_id_registry(person_id)`, never `persons`. Neither table SHALL be touched by `reset_identity_projection()`. The ledger SHALL own no revision table: it SHALL bump `person_id_registry.contact_revision` in the same transaction as every Claim write.

#### Scenario: Claims schema
- **WHEN** the migration runs
- **THEN** `claims` has `claim_id` (PK), `person_id` (FK registry), `field` (closed set), `kind` (`assert`/`deny`), `value`, `value_normalized`, `params`, `source`, `source_record_id`, `asserted_by` (CHECK in the four tiers), `valid_from`, `valid_to` (CHECK `valid_to >= valid_from`), `recorded_at`, `retracted_at`, `supersedes`, `created_at`, `updated_at`, and is registered as `LOG_APPEND`
- **AND** no `contact_revisions` table exists

#### Scenario: Rebuild with foreign keys on
- **WHEN** `reset_identity_projection()` deletes every `persons` row with `PRAGMA foreign_keys = ON`
- **THEN** it succeeds, and every Claim, allocation and registry `contact_revision` is unchanged afterwards

#### Scenario: Only retraction may update a Claim
- **WHEN** a statement updates any `claims` column other than setting `retracted_at` from `NULL`, or updates any `claim_allocations` row
- **THEN** a trigger aborts it

#### Scenario: Split allocates without moving a Claim
- **WHEN** a split allocates an owner Claim of P to the new person N
- **THEN** the Claim's `person_id` is still P, one `claim_allocations` row names N with the split's time, `get_card(P, known_at = before the split)` still shows the value, and after the split only N's card does

#### Scenario: Backfill
- **WHEN** the migration runs over existing `identifiers` rows and owner name, alias, and relationship corrections
- **THEN** each becomes a Claim with `params.migrated_from` at the tier its recovered principal allows, and a rerun adds nothing

### Requirement: Backfill never raises authority
The backfill SHALL take each row's tier from evidence of its original principal: an owner CLI correction gives `owner`; a matching `directory_identifiers` row of an activated Apple Contacts card gives `source`; `source = 'mcp'` gives `agent`. Any other row SHALL become an `agent` Claim with `params.linkable = false` and `migrated_origin = "unknown"`, grouped by source label into an owner review item that only the CLI can decide.

#### Scenario: Legacy MCP identifier
- **WHEN** an `identifiers` row has `source = 'mcp'`
- **THEN** it becomes an `agent` Claim, its tenure closes, and the person it was on is not split

#### Scenario: Unknown-origin import
- **WHEN** an `identifiers` row has `source = 'file_import'` and no corroborating directory card or owner correction
- **THEN** it becomes non-linkable evidence, a `migration_origin` review item for `file_import` reports the count only, and nothing links by it until the owner runs `ucontacts decide migration-origin file_import --as source:file`

#### Scenario: Apple-corroborated row
- **WHEN** an `identifiers` row's key is on a `directory_identifiers` row of a card activated into the same lineage
- **THEN** it becomes a `source` Claim with `source_record_id` set to that card

### Requirement: Directory card fields column
`directory_cards` SHALL gain `fields_json TEXT NOT NULL DEFAULT '{}'` holding the card's `ContactFields`.

#### Scenario: Dormant card keeps its fields
- **WHEN** a dormant card later activates
- **THEN** its stored fields become source Claims without re-reading the source
