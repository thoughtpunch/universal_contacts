## ADDED Requirements

### Requirement: Claims reference the durable ID registry
The store SHALL keep Claims in an append-only `claims` table referencing `person_id_registry(person_id)`, never `persons`, and SHALL not be touched by `reset_identity_projection()`. The ledger SHALL own no revision table: it SHALL bump `person_id_registry.contact_revision` in the same transaction as every Claim write.

#### Scenario: Claims schema
- **WHEN** the migration runs
- **THEN** `claims` has `claim_id` (PK), `person_id` (FK registry), `field` (CHECK in the closed set, including `location` and `phone_location`), `kind` (`assert`/`deny`), `value`, `value_normalized`, `params`, `source`, `source_record_id`, `asserted_by` (CHECK in the four tiers), `valid_from`, `valid_to` (CHECK `valid_to >= valid_from`), `recorded_at`, `retracted_at`, `supersedes`, `created_at`, `updated_at`, and is registered as `LOG_APPEND`
- **AND** no `contact_revisions` table exists

#### Scenario: Rebuild with foreign keys on
- **WHEN** `reset_identity_projection()` deletes every `persons` row with `PRAGMA foreign_keys = ON`
- **THEN** it succeeds, and every Claim, allocation and registry `contact_revision` is unchanged afterwards

#### Scenario: Only retraction may update a Claim
- **WHEN** a statement updates any `claims` column other than setting `retracted_at` from `NULL`
- **THEN** a trigger aborts it

### Requirement: Claim allocations have one owner
This change SHALL be the sole owner of `claim_allocations` (`claim_id` FK `claims`, `person_id` FK registry, `merge_event_id`, `allocated_at`, `created_at`, `updated_at`; primary key `(claim_id, merge_event_id)`; `LOG_APPEND`): its DDL, the split step that appends to it, and its forget purger. No other change SHALL define the table.

#### Scenario: Split allocates without moving a Claim
- **WHEN** a split allocates an owner Claim of P to the new person N
- **THEN** the Claim's `person_id` is still P, one `claim_allocations` row names N with the split's time, `get_card(P, known_at = before the split)` still shows the value, and after the split only N's card does

#### Scenario: Ambiguous Claims must be allocated explicitly
- **WHEN** a split is committed without naming a Claim that `preview_split` listed as ambiguous in `move_claims` or `keep_claims`
- **THEN** the split is refused and nothing is written

#### Scenario: Allocations are immutable
- **WHEN** a statement updates a `claim_allocations` row
- **THEN** a trigger aborts it

### Requirement: Backfill never raises authority
A one-time, idempotent backfill under the maintenance lock SHALL turn existing `identifiers` rows and owner name, alias and relationship corrections into Claims, taking each row's tier from evidence of its original principal: an owner CLI correction gives `owner`; a matching `directory_identifiers` row of an activated card gives `source`; `source = 'mcp'` gives `agent`. Tenures backed only by agent-tier Claims SHALL close at backfill.

#### Scenario: Backfill is idempotent
- **WHEN** the backfill runs twice
- **THEN** each origin row became exactly one Claim with `params.migrated_from`, and the second run adds nothing

#### Scenario: Legacy MCP identifier
- **WHEN** an `identifiers` row has `source = 'mcp'`
- **THEN** it becomes an `agent` Claim, its tenure closes, and the person it was on is not split

#### Scenario: Apple-corroborated row
- **WHEN** an `identifiers` row's key is on a `directory_identifiers` row of a card activated into the same lineage
- **THEN** it becomes a `source` Claim with `source_record_id` set to that card

### Requirement: Unknown-origin rows wait for an owner origin decision
A backfilled row with no evidence of its principal SHALL become an `agent` Claim with `params.migrated_origin = "unknown"`, grouped by source label into one owner review item, decided only through the CLI `ucontacts migrate origin`.

#### Scenario: Unknown-origin import
- **WHEN** an `identifiers` row has `source = 'file_import'` and no corroborating directory card or owner correction
- **THEN** it becomes an unknown-origin `agent` Claim, a `migration_origin` review item for `file_import` reports the count only, and nothing links by it until the owner runs `ucontacts migrate origin file_import --as source:file --yes`

#### Scenario: MCP cannot commit an origin decision
- **WHEN** an MCP client asks to commit a `migration_origin` item
- **THEN** it receives a preview only, and no Claim is appended

### Requirement: Directory card fields column
`directory_cards` SHALL gain `fields_json TEXT NOT NULL DEFAULT '{}'` holding the card's `ContactFields`, and `content_digest` SHALL cover it so a fields-only edit is a change.

#### Scenario: Dormant card keeps its fields
- **WHEN** a dormant card later activates
- **THEN** its stored fields become source Claims without re-reading the source

#### Scenario: Fields-only edit is detected
- **WHEN** only a card's nickname changes between two complete reads
- **THEN** its `content_digest` differs and the nickname Claim is retired and replaced
