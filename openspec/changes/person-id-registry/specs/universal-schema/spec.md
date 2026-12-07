## ADDED Requirements

### Requirement: Durable person ID registry
The store SHALL keep every `person_id` ever issued in `person_id_registry`, SHALL never delete a registry row, and SHALL make the registry, not `persons`, the reference target for person-scoped ledgers.

#### Scenario: Registry schema
- **WHEN** the migrations have run on a new database
- **THEN** `person_id_registry` has `person_id` (TEXT PK non-empty), `status` (CHECK in `live`, `merged`, `dormant`, `forgotten`), `redirect_to` (non-NULL exactly when `status = 'merged'`), `contact_revision` (INTEGER NOT NULL DEFAULT 0), `minted_at`, `status_changed_at`, `cause`, `created_at` and `updated_at`, and is registered as `STATE_META` in `PeopleDB.TABLE_CATEGORIES`
- **AND** inserting a `persons` row whose `id` has no registry row is rejected by a trigger

#### Scenario: Person-scoped ledgers reference the registry
- **WHEN** a table that records claims, review decisions or owner bindings about a person is created by any change
- **THEN** its person column declares `REFERENCES person_id_registry(person_id)`, so deleting and re-creating `persons` rows with `foreign_keys = ON` never violates it

#### Scenario: One contact_revision
- **WHEN** a merge, undo, split or explicit record bind changes a person
- **THEN** that person's `person_id_registry.contact_revision` is incremented by `registry.bump_revision` in the same transaction, and no other table in the store holds a per-person revision

#### Scenario: Registry rows are never deleted
- **WHEN** any operation, including rebuild, forget and migration, runs
- **THEN** no row is deleted from `person_id_registry`; only `status`, `redirect_to`, `contact_revision`, `status_changed_at`, `cause` and `updated_at` change, and `reset_identity_projection()` leaves every row of `person_id_registry` and `person_records` unchanged

### Requirement: Source-record membership ledger
The store SHALL record in `person_records` which durable source records belong to which `person_id`, keyed by an opaque record key that never contains an email address or phone number.

#### Scenario: Membership schema
- **WHEN** the migrations have run on a new database
- **THEN** `person_records` has `record_key`, `person_id` (FK registry), `bound_at`, `released_at`, `release_reason` (CHECK in `merged_away`, `split`, `forget`, `source_deleted` or NULL), `created_at` and `updated_at`, with a partial unique index on `record_key WHERE released_at IS NULL`, and is registered as `STATE_META`

#### Scenario: Record keys
- **WHEN** a finding is projected
- **THEN** its record key is `rec:<source>:<card id>` when the signal carries an `apple_contact_id`, came from a `directory_cards` row, or carries a vCard or JSContact UID, and `obs:<finding id>` otherwise; the key is computed by one pure function of the stored finding
- **AND** a person created by an owner action without a source record gets `rec:owner:<correction_id>`

### Requirement: Ordered schema migrations
The store SHALL apply schema changes only through one ordered, append-only list of migration steps tracked by `PRAGMA user_version`.

#### Scenario: Pending steps run in order
- **WHEN** a store whose `user_version` is below the newest step is opened
- **THEN** each pending step runs in its own transaction in ascending version order and sets `user_version` to its version in that transaction

#### Scenario: A failing step
- **WHEN** a step raises
- **THEN** its transaction rolls back, `user_version` keeps the previous step's value, and `MigrationError` names the step

#### Scenario: A store from a newer release
- **WHEN** `user_version` is above the newest known step
- **THEN** opening fails with `SchemaTooNewError` whose `user_action` says to upgrade the package, and nothing is written

#### Scenario: Shipped steps are frozen
- **WHEN** the test suite runs
- **THEN** a test fails if a shipped step's version or name changed or a step was inserted before it

### Requirement: Seeding the registry from an existing store
The migration step that introduces the registry SHALL seed the registry and membership from the current projection in one idempotent transaction, keeping every existing canonical ID.

#### Scenario: First open after upgrade
- **WHEN** a pre-change store is opened
- **THEN** active untombstoned `persons` rows become `live`, soft-deleted rows become `merged` with `redirect_to = merged_into_canonical_id`, tombstoned rows become `forgotten`, and each projected finding's record key is bound to the live end of its canonical ID's redirect chain
- **AND** a record key projected into two different live IDs is bound to neither and reported as `held` (count only)
- **AND** opening the store again changes nothing
