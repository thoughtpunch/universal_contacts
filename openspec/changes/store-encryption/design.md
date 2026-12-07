# Design: Optional store encryption

## Context

Row 1a made `schemas.db.connect_store` the only opener of a store file that holds person data
(plain SQLite, shared maintenance lock, `secure_delete`, FTS5 `secure-delete`, migrations under the
exclusive lock) and added `vault_meta` with `vault_id`. Engine modules annotate
`sqlite3.Connection` and catch `sqlite3.*`, and `universal_contacts/__init__.py` installs beartype
hooks that enforce those annotations. Row 2b defined the private-file permission rule for agent
token files; row 1b owns `feed.reset_epoch`; row 8b added `eval/labels.db`, opened through
`connect_store`.

This change is optional and comes after the first owner release: FileVault already covers a lost
laptop, so no earlier row depends on it. Its capability is `store-encryption`; the former
`vault-security` capability name is not used.

## Decisions

### D1. One database backend type

`schemas/db.py` gains `DBConnection` (a `typing.Protocol` covering the methods we use, satisfied
by `sqlite3.Connection` and `sqlcipher3.dbapi2.Connection`) and the tuples `DB_ERROR`,
`DB_OPERATIONAL_ERROR`, `DB_INTEGRITY_ERROR` holding both libraries' classes. Every store
annotation and `except sqlite3.*` moves to these names; external source readers keep stdlib
`sqlite3`. An AST test fails on a `sqlite3.Connection` annotation or `except sqlite3.` outside
`schemas/db.py` and the provider readers. The suite also runs in an encrypted mode
(`UC_TEST_ENCRYPTED=1`: on-disk keyed stores in a temp dir, beartype on) as a required job. The
`sqlcipher3` and `keyring` imports live behind the optional `encryption` extra and load only when a
home is encrypted.

### D2. The encrypted branch of `connect_store`

A home is encrypted when `<home>/db/encryption.json` (`{"cipher": "sqlcipher", "version": 1}`,
mode 0600) exists; `vault encrypt` writes it at the swap. Row 1a's steps run unchanged, plus:

```
marker absent  → plain SQLite exactly as row 1a; a file that is not plaintext SQLite → StoreKeyError
marker present →
  header == b"SQLite format 3\0" → PlaintextStoreError (fix: ucontacts vault encrypt)
  key = store_key.load(home)     (D3)
  conn = sqlcipher3.connect(path); PRAGMA key = "x'<hex>'"   -- raw key, no KDF
  SELECT count(*) FROM sqlite_master                         -- wrong key fails here
```

`health --json` reports `encryption: off | on` and, when on, `key_source`.

### D3. Key custody

One 32-byte raw key per data home (`UNIVERSAL_CONTACTS_HOME`), shared by every store in it.
Lookup: `UNIVERSAL_CONTACTS_DB_KEY_FILE` (a file passing row 2b's private-file rule: regular,
owned by the user, no group or other bits; 64 hex chars) if set; else keychain service
`universal-contacts`, account `vault:<absolute home>`. Neither → `StoreKeyError` naming both. The
key is never an argument or an environment value, never logged. If `UNIVERSAL_CONTACTS_DB_KEY` is
set, startup fails with `StoreKeyError` naming the `_FILE` variable (this refusal lives here, not
in 2b). `vault encrypt` creates the key when none exists and says once that losing it loses the
store; `vault key show --yes` prints it to a TTY only.

### D4. `vault encrypt`

Under row 1a's exclusive lock (`StoreBusyError` if any opener holds it), for each store file in the
home (`people.db`, `eval/labels.db` if present):

1. Open the plaintext file, `PRAGMA wal_checkpoint(TRUNCATE)`, confirm the WAL is empty, close.
2. Open again, `ATTACH` a staged `<file>.encrypting` with the key, `SELECT sqlcipher_export('enc')`,
   `DETACH`, close.
3. Reopen the staged file alone with the key; verify `cipher_integrity_check` is empty,
   `integrity_check` is `ok`, the schema text equals the source's, every table's row count
   matches; `fsync`.

Then write and `fsync` `db/encrypt-journal` (`{"step": "swap", "files": [...]}`); for each file
rename the plaintext to `<file>.plaintext-old` and the staged file into place; write the marker;
`fsync` the directories; delete the `.plaintext-old` files (kept 0600 under `--keep-plaintext`) and
their `-wal`/`-shm`; delete the journal. Row 1a's opener refuses while the journal exists
(`StoreMaintenanceError`); a rerun resumes from it. A failure before the journal leaves every
plaintext file byte-for-byte unchanged. The command lists, without deleting, other files in the
home that start with the plaintext header, and states that OS snapshots are out of reach. On an
encrypted home it is a no-op.

### D5. Backup and restore

`vault backup [PATH]` holds the shared lock, copies with the SQLite backup API into a staged file
opened through `connect_store` (so it is encrypted iff the home is), verifies it as in D4 step 3,
and renames it into place (default `<home>/backups/people-<UTC stamp>.db`, dir 0700, file 0600).
On a plain home the output says the backup is unencrypted.

`vault restore BACKUP [--yes]` takes the exclusive lock, opens BACKUP through `connect_store` and
verifies it; refuses with `StoreMismatchError` if its `vault_meta.vault_id` differs from the current
store's (any backup that opens is accepted when no current store exists); copies it to
`people.db.restoring` and verifies; writes `db/restore-journal`; renames the current store to
`people.db.pre-restore` (0600, named in the output) and the staged file into place; `fsync`s the
directory; runs pending migrations; calls `feed.reset_epoch` (1b) under the same lock; deletes the
journal. A crash resumes from the journal like `encrypt`.

## Review responses (condensed)

- **Owner decision 2026-12-07 (no vault).** Formerly `vault-encryption-and-lock` (row 2a, a
  foundation dependency of almost every row). Now optional, after the first owner release; the
  lock, the connection seam and `vault_meta` moved to row 1a; the `ON_RESTORE` hook registry is
  gone because restore now lands after 1b and calls `feed.reset_epoch` directly; `vault init` is
  folded into `vault encrypt`.
- **Codex 8, agy 7 (migration race; sqlcipher3 is not a drop-in).** D1, and row 1a's lock.
- **agy 16 (headless key).** D3 key file; agent-token file rules are 2b's.
- **agy 29(c) (`user_version` never set).** Verification compares schema text; row 1a owns
  `user_version` through its runner.
- **agy 12 (restore).** `vault restore` kept: a manual copy under the lock was unsafe for an owner.
