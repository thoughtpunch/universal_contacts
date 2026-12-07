## ADDED Requirements

### Requirement: Append-only claims table
The store SHALL keep contact facts in an append-only `claims` table created by an additive migration. It SHALL NOT replace `identifiers` (the exclusive linking index), `corrections` (the action audit log), or `directory_cards` (raw source cards).

#### Scenario: Claims table schema
- **WHEN** the migration runs
- **THEN** `claims` has `claim_id` (TEXT PK, UUID v7), `person_id` (FK `persons(id)`), `field` (CHECK in the closed field set), `value`, `value_normalized`, `params` (JSON, default `'{}'`), `source`, `source_record_id` (nullable), `asserted_by` (CHECK in `owner`, `source`, `agent`, `inferred`), `valid_from` and `valid_to` (nullable, CHECK `valid_to > valid_from`), `recorded_at`, `retracted_at` (nullable, CHECK `>= recorded_at`), `supersedes` (nullable FK, partial UNIQUE), `created_at`, `updated_at`
- **AND** it is indexed on `(person_id, field, value_normalized)` and `(field, value_normalized)`

#### Scenario: Only retraction may update a Claim
- **WHEN** any statement updates a `claims` column other than setting `retracted_at` from `NULL`
- **THEN** a trigger aborts it

#### Scenario: Projection reset keeps Claims
- **WHEN** `reset_identity_projection()` runs
- **THEN** no row of `claims` is deleted

#### Scenario: Backfill from existing tables
- **WHEN** the migration runs on a store with `identifiers` rows, `identity` corrections on `preferred_name`, and `owner_fact` alias and relationship corrections
- **THEN** each becomes a Claim with `params.migrated_from` naming its origin, owner-originated rows become `asserted_by = owner`, the epoch `valid_from` maps to `NULL`, and rerunning the migration adds nothing

### Requirement: Contact revision and directory card fields columns
The store SHALL add `persons.contact_revision INTEGER NOT NULL DEFAULT 0`, incremented in the same transaction as any Claim write or any merge, undo, or split that changes the person's lineage, and `directory_cards.fields_json TEXT NOT NULL DEFAULT '{}'` holding the card's `ContactFields`.

#### Scenario: Revision bumps on merge
- **WHEN** two people are merged
- **THEN** the survivor's `contact_revision` increases, so a stale `expected_revision` from before the merge is refused
