## MODIFIED Requirements

### Requirement: Canonical persons table and lifecycle invariants
The store SHALL maintain canonical entities in the `persons` table with columns for identity, display name, owner provenance, active/merge status, entity kind, birth year, forget stamps, and UTC ISO-8601 audit timestamps, and SHALL keep a forgotten person's row as a scrubbed skeleton.

#### Scenario: Core columns and single-owner enforcement
- **WHEN** `create_tables()` initializes the database
- **THEN** `persons` contains `id` (TEXT PK non-empty), `preferred_name`, `is_owner` (INTEGER DEFAULT 0), `owner_source`, `owner_confirmed_at`, `created_at`, `updated_at`, `is_active` (INTEGER DEFAULT 1), `merged_into_canonical_id`, `merged_at`, `birth_year`, `forgotten_at`, `forgotten_reason`, `forgotten_scope`, `entity_kind` (TEXT DEFAULT `'person'`), and `entity_kind_source`
- **AND** partial unique index `persons_owner_unique` on `persons(is_owner) WHERE is_owner = 1` guarantees at most one owner row exists at any time

#### Scenario: Soft-delete merge pointers preserve lineage
- **WHEN** a canonical person is absorbed via soft-delete merge
- **THEN** the absorbed row sets `is_active = 0`, `merged_into_canonical_id` to the surviving canonical ID, and `merged_at` to the UTC ISO-8601 merge timestamp
- **AND** open merge candidates referencing the absorbed person are retired in the same transaction

#### Scenario: Forget tombstones preserve provenance joins
- **WHEN** the owner forgets a non-owner person
- **THEN** the `persons` row is retained (never hard-deleted) with `forgotten_at` (UTC ISO-8601), `forgotten_reason`, and `forgotten_scope` (`whole_person` or `this_context`) populated, `preferred_name` set to `''` and `birth_year` to NULL
- **AND** partial index `idx_persons_forgotten` on `persons(id) WHERE forgotten_at IS NOT NULL` supports index-only lookup of forgotten IDs; `merge_log`, `corrections` and `veto_pairs` rows keep their ID joins while their value columns are scrubbed, and the lineage's `identifiers` rows are deleted

#### Scenario: Entity kind classification facet
- **WHEN** a person row is stored or classified
- **THEN** `entity_kind` holds `'person'`, `'organization'`, or `'service'` (default `'person'`) and `entity_kind_source` records `'classifier'`, `'owner'`, or NULL
