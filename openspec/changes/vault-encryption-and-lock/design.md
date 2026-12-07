# Design: Vault encryption and maintenance lock

## Context

All writes go through `schemas.db.connect_user_store`, which returns a stdlib
`sqlite3.Connection`; `connect_readonly` (`mode=ro`) also serves external source databases.
Engine modules annotate `sqlite3.Connection` and catch `sqlite3.*`, and
`universal_contacts/__init__.py` installs beartype hooks that enforce those annotations. Row 1a
added `migrations.run_migrations` over `PRAGMA user_version`.

## Decisions

### D1. One database backend type

`schemas/db.py` gains `DBConnection` (a `typing.Protocol` covering the methods we use, satisfied
by `sqlite3.Connection` and `sqlcipher3.dbapi2.Connection`) and the tuples `DB_ERROR`,
`DB_OPERATIONAL_ERROR`, `DB_INTEGRITY_ERROR` holding both libraries' classes. Every vault
annotation and `except sqlite3.*` moves to these names; external source readers keep stdlib
`sqlite3`. An AST test fails on a `sqlite3.Connection` annotation or `except sqlite3.` outside
`schemas/db.py` and the provider readers. The suite also runs in an encrypted mode
(`UC_TEST_ENCRYPTED=1`: on-disk keyed stores in a temp dir, beartype on) as a required job.

### D2. Opening a store

```
connect_user_store(path, *, read_only=False) -> DBConnection
  ":memory:"                      → stdlib sqlite3 (tests)
  take maintenance lock SHARED    (D4); any journal present → VaultMaintenanceError
  header == b"SQLite format 3\0"  → PlaintextStoreError (fix: ucontacts vault encrypt)
  key = vault_key.load(home)      (D3)
  conn = sqlcipher3.connect(path); PRAGMA key = "x'<hex>'"   -- raw key, no KDF
  PRAGMA temp_store = MEMORY; PRAGMA secure_delete = ON
  SELECT count(*) FROM sqlite_master                         -- wrong key fails here
  pending migrations → run under LOCK_EX | LOCK_NB, else VaultBusyError
  read_only → PRAGMA query_only = ON
```

Every SQLite file we write that holds person data opens through it: today the people store, its
staging files and backups; a later store (e.g. row 8b's labels store) must too. A start-up check
requires FTS5 with `secure-delete` (SQLite ≥ 3.44 in the bundled build) and raises
`VaultBuildError` rather than falling back to `LIKE` search.

### D3. Key custody

One 32-byte raw key per data home (`UNIVERSAL_CONTACTS_HOME`), shared by every store in it.
Lookup: `UNIVERSAL_CONTACTS_DB_KEY_FILE` (a regular file owned by the user, no group or other
permission bits, 64 hex chars) if set; else keychain service `universal-contacts`, account
`vault:<absolute home>`. Neither → `VaultKeyError` naming both. The key is never an argument or
an environment value, never logged. If `UNIVERSAL_CONTACTS_DB_KEY` is set, startup fails with
`VaultKeyError` naming the `_FILE` variable. `health --json` reports `key_source: file |
keychain`. Headless agents (uvx, CI) use the key file, which avoids keychain prompts per
interpreter. `vault init` creates the key; `vault key show --yes` prints it to a TTY only. Each
command that creates a key says once that losing it loses the vault.

### D4. Maintenance lock and `vault encrypt`

`<home>/db/.vault.lock`, `fcntl.flock`. Every opener holds `LOCK_SH` for the life of its
connection. Maintenance takes `LOCK_EX | LOCK_NB`; if any opener holds the lock it fails with
`VaultBusyError` and changes nothing. `vault encrypt`, under the exclusive lock:

1. Open the plaintext store, `PRAGMA wal_checkpoint(TRUNCATE)`, confirm the WAL is empty, close.
2. Open again, `ATTACH` a staged `people.db.encrypting` with the key,
   `SELECT sqlcipher_export('enc')`, `DETACH`, close.
3. Reopen the staged file alone with the key; verify `cipher_integrity_check` is empty,
   `integrity_check` is `ok`, the schema text equals the source's, every table's row count
   matches; `fsync`.
4. Write and `fsync` `people.db.encrypt-journal` (`{"step": "swap"}`); rename the plaintext to
   `people.db.plaintext-old`; rename the staged file to `people.db`; `fsync` the directory.
5. Delete `people.db.plaintext-old` (kept 0600 under `--keep-plaintext`) and its `-wal`/`-shm`;
   delete the journal; `fsync` the directory.

An opener that finds a journal refuses with `VaultMaintenanceError`; a rerun resumes from the
journal's step. A failure before step 4 leaves the plaintext byte-for-byte unchanged. The command
lists, without deleting, other files in the home that start with the plaintext header, and states
that OS snapshots are out of reach. On an encrypted store it is a no-op.

### D5. Backup and restore

`vault backup [PATH]` holds `LOCK_SH`, copies with the SQLite backup API into a keyed staged
file, verifies it as in D4 step 3, renames it into place (default
`<home>/backups/people-<UTC stamp>.db`, dir 0700, file 0600).

`vault restore BACKUP [--yes]` takes `LOCK_EX | LOCK_NB`, opens BACKUP with the vault key and
verifies it; refuses with `VaultMismatchError` if its `vault_meta.vault_id` differs from the
current store's (any backup the key opens is accepted when no current store exists); copies it to
`people.db.restoring` and verifies; writes `people.db.restore-journal`; renames the current store
to `people.db.pre-restore` (0600, named in the output) and the staged file into place; `fsync`s
the directory; runs pending migrations; runs every hook in `vault.ON_RESTORE` under the same
lock; deletes the journal. A crash resumes from the journal like `encrypt`. Row 1b registers the
hook that rotates its feed epoch; this change tests the hook point with a fake hook.

### D6. `vault_meta`

`vault_meta(key PK, value, created_at, updated_at)`, `STATE_META`, kept on reset, never deleted.
This change writes `vault_id` (random UUID at init). Row 2b adds `decision_key`; row 2c adds
`forget_salt`.

## Review responses (condensed)

- **Codex 8, agy 7 (migration race; sqlcipher3 is not a drop-in).** D1 and D4.
- **agy 16 (headless key).** D3 key file; agent-token file rules are 2b's.
- **agy 29(c) (`user_version` never set).** Verification compares schema text; row 1a now owns
  `user_version` through its runner, and D2 runs it under the exclusive lock.
- **Order review (agy 3, 12; Codex P1-6).** Split out of the former `vault-security` change as the first
  foundation slice, with no dependency on the MCP catalogue, `decide` or the labels store; added
  `vault restore` (agy 12: a manual copy under the lock was unsafe for an owner).
