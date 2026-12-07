## MODIFIED Requirements

### Requirement: Owner corrections, entity-kind assertions, and idempotency ledgers
The store SHALL maintain append-only owner mutation records in `corrections` and durable entity-kind overrides in `entity_kind_assertions`, and SHALL keep retry-deduplication receipts only in `operation_receipts`; `correction_idempotency_keys` SHALL be read-only after its rows are migrated and SHALL be dropped in release 1.0.0.

#### Scenario: Corrections audit table
- **WHEN** an owner mutation (identity rename, identifier add/remove/release/transfer, merge, split, forget, unforget, entity_kind, or note) is recorded
- **THEN** `corrections` appends a row with `correction_id` (PK), `corrected_by` (DEFAULT `'owner'`), `correction_type`, `entity_canonical_id`, `entity_b_canonical_id`, `field`, `old_value`, `new_value`, `reason`, `source`, `applied_at`, `created_at`, and `updated_at`
- **AND** indexes `idx_corrections_entity` and `idx_corrections_applied` support per-entity and chronological queries

#### Scenario: Durable entity-kind assertions and HTTP idempotency cache
- **WHEN** the owner reclassifies an entity kind or submits a correction with an idempotency key
- **THEN** `entity_kind_assertions` upserts `(canonical_id PK, entity_kind, asserted_at, created_at, updated_at)`
- **AND** the idempotency key is checked and stored in `operation_receipts` with `principal = "owner"` and the correction's endpoint as operation; nothing is written to `correction_idempotency_keys`, whose existing `(idempotency_key PK, endpoint, response_json, created_at, updated_at)` rows were copied into `operation_receipts` by migration
