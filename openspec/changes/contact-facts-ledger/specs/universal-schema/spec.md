## ADDED Requirements

### Requirement: Claims and contact revisions reference the durable ID registry
The store SHALL keep Claims in an append-only `claims` table and per-person revisions in `contact_revisions`, both referencing `person_id_registry(person_id)`, never `persons`. Neither table SHALL be touched by `reset_identity_projection()`.

#### Scenario: Claims schema
- **WHEN** the migration runs
- **THEN** `claims` has `claim_id` (PK), `person_id` (FK registry), `field` (closed set), `kind` (`assert`/`deny`), `value`, `value_normalized`, `params`, `source`, `source_record_id`, `asserted_by` (CHECK in the four tiers), `valid_from`, `valid_to` (CHECK `valid_to >= valid_from`), `recorded_at`, `retracted_at`, `supersedes`, `created_at`, `updated_at`, and is registered as `LOG_APPEND`

#### Scenario: Rebuild with foreign keys on
- **WHEN** `reset_identity_projection()` deletes every `persons` row with `PRAGMA foreign_keys = ON`
- **THEN** it succeeds, and every Claim and `contact_revision` is unchanged afterwards

#### Scenario: Only retraction may update a Claim
- **WHEN** a statement updates any `claims` column other than setting `retracted_at` from `NULL`
- **THEN** a trigger aborts it

#### Scenario: Backfill
- **WHEN** the migration runs over existing `identifiers` rows and owner name, alias, and relationship corrections
- **THEN** each becomes a Claim with `params.migrated_from`, owner-originated rows become `owner` Claims, and a rerun adds nothing

### Requirement: Idempotency receipts scoped by endpoint and principal
`correction_idempotency_keys` SHALL be rebuilt with `PRIMARY KEY (endpoint, principal, idempotency_key)` and a `request_digest` column, existing rows migrated with `principal = 'cli'`, and rows older than 30 days pruned.

#### Scenario: Migration keeps existing receipts
- **WHEN** the rebuild runs on a store with receipts
- **THEN** each receipt is still replayable under `principal = 'cli'`

### Requirement: Directory card fields column
`directory_cards` SHALL gain `fields_json TEXT NOT NULL DEFAULT '{}'` holding the card's `ContactFields`.

#### Scenario: Dormant card keeps its fields
- **WHEN** a dormant card later activates
- **THEN** its stored fields become source Claims without re-reading the source
