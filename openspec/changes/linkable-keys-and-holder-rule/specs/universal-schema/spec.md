## MODIFIED Requirements

### Requirement: Time-sliced identifiers table and non-overlap enforcement
The store SHALL keep `identifiers` as the projection of `held` runs of issuer-qualified link keys, with half-open validity intervals `[valid_from, valid_until)`, written only by `reconcile_tenure`, and SHALL enforce at most one holder per `(identifier_type, normalized_value)` at any instant at the database layer.

#### Scenario: Identifier schema and interval constraints
- **WHEN** `create_tables()` initializes `identifiers`
- **THEN** the table defines `seq` (INTEGER PK AUTOINCREMENT), `canonical_id` (FK `persons(id)`), `identifier_type`, `value`, `normalized_value` (the `link_key` scoped value: `<issuer>/<normalized>` for tenant-scoped types), `source`, `observed_at`, `created_at`, `updated_at`, `ingested_at`, `valid_from` (DEFAULT `'0001-01-01T00:00:00+00:00'`), and `valid_until` (`CHECK (valid_until IS NULL OR valid_until > valid_from)`)
- **AND** indexes `idx_identifiers_open_holder` (`UNIQUE` on `(identifier_type, normalized_value) WHERE valid_until IS NULL`), `idx_identifiers_lookup`, `idx_identifiers_canonical`, and `idx_identifiers_source` are created and verified present

#### Scenario: Overlapping ownership intervals are aborted by triggers
- **WHEN** an `INSERT` or `UPDATE` on `identifiers` would create two intervals for the same `(identifier_type, normalized_value)` that share any instant
- **THEN** `trg_identifiers_no_overlap_insert` or `trg_identifiers_no_overlap_update` raises `ABORT` with `'identifier ownership intervals overlap'`
- **AND** adjacent intervals `[a, b)` and `[b, c)` are permitted as a clean handover without overlap

#### Scenario: Only held runs are rows
- **WHEN** a key is `shared`, `contested` or `unheld` over an interval
- **THEN** no `identifiers` row covers that interval, and the key's Claims remain in `claims`

#### Scenario: Closed historical tenure succession
- **WHEN** a holder's Claim for a number is retired, denied or withdrawn at boundary B and another person's source Claim asserts it
- **THEN** `reconcile_tenure` opens the successor row with `valid_from = B`, preserving historical as-of attribution for the prior holder

#### Scenario: Projection reset re-derives from Claims
- **WHEN** `reset_identity_projection()` deletes `identifiers` and the projection is rebuilt
- **THEN** every row is re-derived by `reconcile_tenure` from Claims before any record attaches, and the rebuilt rows equal the rows before the reset
