## ADDED Requirements

### Requirement: Encrypted stores by default
Every on-disk SQLite file the package writes that holds person data SHALL be opened only through `schemas.db.connect_user_store`, which SHALL open it with SQLCipher under the vault key and SHALL refuse a plaintext file. The vault SHALL support POSIX platforms (macOS and Linux) only.

#### Scenario: New store is encrypted
- **WHEN** the engine initializes a store path that does not exist
- **THEN** the file does not begin with `SQLite format 3\0`, stdlib `sqlite3` cannot read it, and it opens with the vault key and passes `PRAGMA cipher_integrity_check`

#### Scenario: Plaintext store fails closed
- **WHEN** `connect_user_store` is given a file that begins with `SQLite format 3\0`
- **THEN** it raises `PlaintextStoreError` whose `details.fix_commands` contains `ucontacts vault encrypt`, and opens no connection

#### Scenario: Wrong or missing key
- **WHEN** no key is found or the key does not decrypt the file
- **THEN** `VaultKeyError` is raised before any table is read, naming where the key was looked for, and no part of any key appears in the error or the logs

#### Scenario: Connection settings and read-only access
- **WHEN** a vault connection is opened
- **THEN** `temp_store` is `MEMORY` and `secure_delete` is `ON`; with `read_only=True` any write raises; `:memory:` stores open with stdlib `sqlite3` unencrypted

#### Scenario: Required build features
- **WHEN** the bundled SQLCipher lacks FTS5 or FTS5 `secure-delete`
- **THEN** initialization raises `VaultBuildError` instead of falling back to `LIKE` search

### Requirement: One database backend type
Vault code SHALL type connections as `schemas.db.DBConnection` and catch database errors through `DB_ERROR`, `DB_OPERATIONAL_ERROR` and `DB_INTEGRITY_ERROR`, so stdlib and SQLCipher connections pass runtime type checking and error handling alike.

#### Scenario: Static gate
- **WHEN** the test suite runs
- **THEN** an AST check fails on any `sqlite3.Connection` annotation or `except sqlite3.` clause in `src/` outside `schemas/db.py` and the provider readers of external source databases

#### Scenario: Encrypted test mode
- **WHEN** the suite runs with `UC_TEST_ENCRYPTED=1`
- **THEN** every test that uses an on-disk store uses a keyed SQLCipher store with beartype hooks installed, and the suite passes

### Requirement: Vault key custody
The vault key SHALL be 32 random bytes per data home, used as a raw SQLCipher key, read from the file named by `UNIVERSAL_CONTACTS_DB_KEY_FILE` or else from the OS keychain, and SHALL never be accepted as an argument or environment variable value, logged, or stored in a vault.

#### Scenario: Key creation
- **WHEN** `ucontacts vault init` runs, or a first store is created, with no key
- **THEN** 32 bytes from `secrets.token_bytes` are written to the keychain item (service `universal-contacts`, account `vault:<absolute home>`), or to nothing if a key file is configured, and the output says once that losing the key loses the vault
- **AND** if the keychain cannot be written, a typed error tells the owner to create a key file, and no store is created

#### Scenario: Key file permissions
- **WHEN** the key file is not a regular file owned by the user, has any group or other permission bit, or does not hold 64 hex characters
- **THEN** `VaultKeyError` is raised and no store is opened

#### Scenario: Raw key variable refused
- **WHEN** `UNIVERSAL_CONTACTS_DB_KEY` is set in the environment
- **THEN** startup fails with `VaultKeyError` naming `UNIVERSAL_CONTACTS_DB_KEY_FILE`, and no store is opened

#### Scenario: Reporting and showing
- **WHEN** the owner runs `health --json`, or `vault key show --yes`
- **THEN** `health` reports `key_source` as `file` or `keychain` with no key material, and `key show` prints the key only when stdout is a terminal

### Requirement: Maintenance lock
Every vault opener SHALL hold a shared cross-process lock on `<home>/db/.vault.lock` for the life of its connection, and maintenance that replaces a store file or migrates its schema SHALL take that lock exclusively or fail.

#### Scenario: Maintenance while the vault is open
- **WHEN** `ucontacts vault encrypt` or `vault restore` runs while an MCP server or CLI command holds a connection
- **THEN** it fails with `VaultBusyError` naming the step, and nothing changes

#### Scenario: Opening during maintenance
- **WHEN** an opener starts while maintenance holds the exclusive lock, or finds an unfinished encrypt or restore journal
- **THEN** it raises `VaultMaintenanceError` naming the command that finishes the job

#### Scenario: Migrations take the exclusive lock
- **WHEN** an opener finds pending schema migrations while another process holds the shared lock
- **THEN** it fails with `VaultBusyError` and runs no step

### Requirement: One-command plaintext migration
`ucontacts vault encrypt` SHALL convert a plaintext store into an encrypted store at the same path under the exclusive maintenance lock, with staged export, verification, durable rename and recovery.

#### Scenario: Successful migration
- **WHEN** the owner runs `vault encrypt` on a plaintext store no process holds
- **THEN** the WAL is checkpointed and empty before export, the encrypted store at the same path has the same schema text and per-table row counts and passes `integrity_check` and `cipher_integrity_check`, and the plaintext file and its `-wal` and `-shm` no longer exist
- **AND** with `--keep-plaintext` the plaintext copy is kept as `people.db.plaintext-old` with mode 0600 and named in the output

#### Scenario: Failure before the swap
- **WHEN** export or verification fails, or the process stops before the journal is written
- **THEN** the plaintext store is byte-for-byte unchanged, the staged file is removed, and the command exits non-zero with a typed error

#### Scenario: Crash during the swap
- **WHEN** the process stops after the journal is written and before it is deleted
- **THEN** openers refuse with `VaultMaintenanceError`, and the next `vault encrypt` completes the swap from the journal and leaves exactly one encrypted `people.db`

#### Scenario: Other plaintext copies and repeat runs
- **WHEN** the home holds other files beginning with `SQLite format 3\0`, or the store is already encrypted
- **THEN** the command lists those paths without deleting them and states that OS snapshots are out of reach; on an encrypted store it changes nothing and exits 0

### Requirement: Backups stay encrypted
`ucontacts vault backup [PATH]` SHALL write a verified encrypted copy, and no command or document SHALL suggest a plaintext backup.

#### Scenario: Taking a backup
- **WHEN** the owner runs `vault backup` with no path
- **THEN** a file is written to `<home>/backups/people-<UTC stamp>.db` with mode 0600 in a 0700 directory; it opens with the vault key and has the source's row counts; it does not begin with `SQLite format 3\0`

#### Scenario: Snapshot hints
- **WHEN** any command prints a snapshot hint before a write
- **THEN** the hint names `ucontacts vault backup`, never `sqlite3 … .backup`

### Requirement: Restore from an encrypted backup
`ucontacts vault restore BACKUP` SHALL replace the store with a verified backup of the same vault under the exclusive maintenance lock, with a journal and recovery, and SHALL run every registered on-restore hook before releasing the lock.

#### Scenario: Successful restore
- **WHEN** the owner restores a backup of this vault while no process holds the store
- **THEN** the store has the backup's schema and row counts after pending migrations, the previous store is kept as `people.db.pre-restore` with mode 0600 and named in the output, and every `vault.ON_RESTORE` hook ran once under the exclusive lock

#### Scenario: Backup of another vault
- **WHEN** the backup's `vault_id` differs from the current store's
- **THEN** the restore fails with `VaultMismatchError` and nothing changes; when no current store exists, any backup the vault key opens is accepted

#### Scenario: Crash during restore
- **WHEN** the process stops after the restore journal is written and before it is deleted
- **THEN** openers refuse with `VaultMaintenanceError`, and the next `vault restore` completes from the journal and leaves exactly one store

### Requirement: Vault metadata
The store SHALL keep vault-wide settings in `vault_meta(key, value, created_at, updated_at)`, registered as `STATE_META`, never deleted and untouched by a projection reset, and SHALL write a random `vault_id` when the vault is created.

#### Scenario: Vault ID
- **WHEN** a new vault is initialized and `reset_identity_projection()` later runs
- **THEN** `vault_meta` holds one `vault_id` row whose value is unchanged by the reset
