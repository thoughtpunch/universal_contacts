## ADDED Requirements

### Requirement: Forget tombstones
Forget tombstones SHALL hold only HMAC-SHA256 values under a per-vault `forget_salt`, over lookup-equivalent key families and record keys, with the tenure of each value, and SHALL survive every rebuild.

#### Scenario: Tombstones hold no plaintext
- **WHEN** `forget_tombstones` and `vault_meta` are read
- **THEN** they contain no identifier value, record key or name, and the same value hashes differently under two vaults' salts

#### Scenario: Key families
- **WHEN** a forgotten person held `alice@example.com` as `email` and a later record carries the same address as `calendar_email`
- **THEN** the later record matches the same tombstone

#### Scenario: Survives rebuild
- **WHEN** a person is forgotten, the store is rebuilt, and the same source is imported again
- **THEN** no person holds any forgotten value and `is_forgotten_identifier()` is true for each

### Requirement: Forget purger registry
Every table that holds a person-scoped row SHALL be covered by an entry in `FORGET_PURGERS`, registered by the change that creates the table, and forget SHALL run every in-file purger in its erase transaction.

#### Scenario: Coverage
- **WHEN** the test suite inspects the schema
- **THEN** a test fails if any table with a person column is covered by no purger

#### Scenario: Raw file scan after forget
- **WHEN** the raw store file (or, if the optional store encryption is on, a decrypted copy) is scanned after forgetting a person with synthetic names and identifier values
- **THEN** none of those values appears in any table, FTS shadow table or the WAL

### Requirement: Forget reaches stores in other files
Forget SHALL purge person data held in vault stores outside `people.db` through a durable `forget_jobs` row written in the forget transaction, by a generic `ExternalForgetStore` protocol, and SHALL complete a pending job before that store serves anything.

#### Scenario: External store purged with the forget
- **WHEN** the owner forgets a person whose records appear in a registered external store
- **THEN** the forget transaction records a `forget_jobs` row holding only that store's own salted keys for the lineage's record keys, one transaction of that store deletes every matching row, and the job row is deleted

#### Scenario: Crash between the two stores
- **WHEN** the process dies after the forget transaction commits and before the external purge commits
- **THEN** the next opener of that store, or `ucontacts health`, runs the pending job before any read, and if the job fails the store refuses reads with `ForgetPendingError` whose `fix_commands` name `ucontacts vault forget-resume`

#### Scenario: Crash before the forget commits
- **WHEN** the process dies before the forget transaction commits
- **THEN** neither store has changed

#### Scenario: Tested with a fake store
- **WHEN** the suite runs this change's tests
- **THEN** they use a fake external store from `testing/` and depend on no store added by a later change

### Requirement: Forget tables are categorized
Every table this change adds SHALL have `created_at` and `updated_at`, a `PeopleDB.TABLE_CATEGORIES` entry, and a stated reset behaviour.

#### Scenario: Categories and reset
- **WHEN** `assert_table_categories` runs and then `reset_identity_projection()` runs
- **THEN** `forget_tombstones` and `forget_jobs` are `STATE_META` and reset leaves every row of both unchanged
