## ADDED Requirements

### Requirement: Optional encryption at rest
Encryption at rest SHALL be off by default and turned on per data home only by `ucontacts vault encrypt`. While it is off, `schemas.db.connect_store` SHALL behave exactly as row 1a defines and no command SHALL ask for a key; once it is on, every on-disk store file opened through `connect_store` SHALL be opened with SQLCipher under the store key, and a plaintext file SHALL be refused.

#### Scenario: Default home is plain
- **WHEN** a new data home is used and `vault encrypt` has never run
- **THEN** stores open as plain SQLite with no key lookup and no import of `sqlcipher3` or `keyring`, and `health --json` reports `encryption: "off"`

#### Scenario: New store in an encrypted home
- **WHEN** the engine initializes a store path that does not exist in an encrypted home
- **THEN** the file does not begin with `SQLite format 3\0`, stdlib `sqlite3` cannot read it, and it opens with the store key and passes `PRAGMA cipher_integrity_check`

#### Scenario: Plaintext file in an encrypted home
- **WHEN** `connect_store` in an encrypted home is given a file that begins with `SQLite format 3\0`
- **THEN** it raises `PlaintextStoreError` whose `details.fix_commands` contains `ucontacts vault encrypt`, and opens no connection

#### Scenario: Wrong or missing key
- **WHEN** no key is found or the key does not decrypt the file
- **THEN** `StoreKeyError` is raised before any table is read, naming where the key was looked for, and no part of any key appears in the error or the logs

### Requirement: One database backend type
Store code SHALL type connections as `schemas.db.DBConnection` and catch database errors through `DB_ERROR`, `DB_OPERATIONAL_ERROR` and `DB_INTEGRITY_ERROR`, so stdlib and SQLCipher connections pass runtime type checking and error handling alike.

#### Scenario: Static gate
- **WHEN** the test suite runs
- **THEN** an AST check fails on any `sqlite3.Connection` annotation or `except sqlite3.` clause in `src/` outside `schemas/db.py` and the provider readers of external source databases

#### Scenario: Encrypted test mode
- **WHEN** the suite runs with `UC_TEST_ENCRYPTED=1`
- **THEN** every test that uses an on-disk store uses a keyed SQLCipher store with beartype hooks installed, and the suite passes

### Requirement: Store key custody
The store key SHALL be 32 random bytes per data home, used as a raw SQLCipher key, read from the file named by `UNIVERSAL_CONTACTS_DB_KEY_FILE` or else from the OS keychain, and SHALL never be accepted as an argument or environment variable value, logged, or stored in a store.

#### Scenario: Key creation
- **WHEN** `ucontacts vault encrypt` runs with no key
- **THEN** 32 bytes from `secrets.token_bytes` are written to the keychain item (service `universal-contacts`, account `vault:<absolute home>`), or to nothing if a key file is configured, and the output says once that losing the key loses the store
- **AND** if the keychain cannot be written, a typed error tells the owner to create a key file, and nothing is encrypted

#### Scenario: Key file permissions
- **WHEN** the key file fails the private-file rule of `agent-permissions-and-receipts` or does not hold 64 hex characters
- **THEN** `StoreKeyError` is raised and no store is opened

#### Scenario: Raw key variable refused
- **WHEN** `UNIVERSAL_CONTACTS_DB_KEY` is set in the environment
- **THEN** startup fails with `StoreKeyError` naming `UNIVERSAL_CONTACTS_DB_KEY_FILE`, and no store is opened

#### Scenario: Reporting and showing
- **WHEN** the owner runs `health --json`, or `vault key show --yes`, in an encrypted home
- **THEN** `health` reports `encryption: "on"` and `key_source` as `file` or `keychain` with no key material, and `key show` prints the key only when stdout is a terminal

### Requirement: One-command encryption of an existing home
`ucontacts vault encrypt` SHALL convert every plaintext store file in the home into an encrypted file at the same path under row 1a's exclusive maintenance lock, with staged export, verification, a journal, durable rename and recovery.

#### Scenario: Successful migration
- **WHEN** the owner runs `vault encrypt` on a plain home no process holds
- **THEN** each WAL is checkpointed and empty before export, each encrypted file at the same path has the same schema text and per-table row counts and passes `integrity_check` and `cipher_integrity_check`, the plaintext files and their `-wal` and `-shm` no longer exist, and the home is marked encrypted
- **AND** with `--keep-plaintext` each plaintext copy is kept as `<file>.plaintext-old` with mode 0600 and named in the output

#### Scenario: The store is open
- **WHEN** `vault encrypt` runs while an MCP server or CLI command holds a connection
- **THEN** it fails with `StoreBusyError` and nothing changes

#### Scenario: Failure before the swap
- **WHEN** export or verification fails, or the process stops before the journal is written
- **THEN** every plaintext file is byte-for-byte unchanged, staged files are removed, and the command exits non-zero with a typed error

#### Scenario: Crash during the swap
- **WHEN** the process stops after the journal is written and before it is deleted
- **THEN** openers refuse with `StoreMaintenanceError`, and the next `vault encrypt` completes the swap from the journal and leaves exactly one encrypted file per store

#### Scenario: Other plaintext copies and repeat runs
- **WHEN** the home holds other files beginning with `SQLite format 3\0`, or is already encrypted
- **THEN** the command lists those paths without deleting them and states that OS snapshots are out of reach; on an encrypted home it changes nothing and exits 0

### Requirement: Backups match the store
`ucontacts vault backup [PATH]` SHALL write a verified copy that is encrypted exactly when the home is, and no command or document SHALL suggest a raw `sqlite3 … .backup`.

#### Scenario: Taking a backup
- **WHEN** the owner runs `vault backup` with no path
- **THEN** a file is written to `<home>/backups/people-<UTC stamp>.db` with mode 0600 in a 0700 directory and has the source's row counts; in an encrypted home it opens with the store key and does not begin with `SQLite format 3\0`; in a plain home the output says it is unencrypted

#### Scenario: Snapshot hints
- **WHEN** any command prints a snapshot hint before a write
- **THEN** the hint names `ucontacts vault backup`, never `sqlite3 … .backup`

### Requirement: Restore from a backup
`ucontacts vault restore BACKUP` SHALL replace the store with a verified backup of the same store under the exclusive maintenance lock, with a journal and recovery, and SHALL reset the change-feed epoch through `feed.reset_epoch` before releasing the lock.

#### Scenario: Successful restore
- **WHEN** the owner restores a backup of this store while no process holds it
- **THEN** the store has the backup's schema and row counts after pending migrations, the previous store is kept as `people.db.pre-restore` with mode 0600 and named in the output, and the feed epoch and cursor key have rotated so earlier cursors return `invalid_cursor`

#### Scenario: Backup of another store
- **WHEN** the backup's `vault_id` differs from the current store's
- **THEN** the restore fails with `StoreMismatchError` and nothing changes; when no current store exists, any backup that opens is accepted

#### Scenario: Crash during restore
- **WHEN** the process stops after the restore journal is written and before it is deleted
- **THEN** openers refuse with `StoreMaintenanceError`, and the next `vault restore` completes from the journal and leaves exactly one store
