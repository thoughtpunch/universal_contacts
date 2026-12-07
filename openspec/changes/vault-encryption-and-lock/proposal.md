# Proposal: Vault encryption and maintenance lock (`vault-encryption-and-lock`, roadmap row 2a)

## Prior Art

Research: [entity resolution and standards](../../../docs/research/2026-12-07-entity-resolution-and-standards.md)
§5.1–5.2; [msgvault/Hermes/OpenClaw](../../../docs/research/2026-12-07-msgvault-hermes-openclaw.md) §1.5.

**Reused (checked with `gh api` on 2026-12-07):**

| Need | Choice | Stars / licence / last push |
|---|---|---|
| Cipher engine | `sqlcipher/sqlcipher` | 7,347 / BSD-3-Clause / 2026-12-01 |
| Python binding | `coleifer/sqlcipher3` (PyPI 0.6.5, bundled SQLCipher wheels for CPython 3.10–3.13+) | 128 / Zlib / 2026-11-23 |
| Keychain | `jaraco/keyring` 25.7.0 | 1,522 / MIT / 2026-10-29 |
| Cross-process lock | stdlib `fcntl.flock` | — |

Rejected: `rogerbinns/apsw` (960) is not DB-API compatible with `sqlite3`;
`utelle/SQLite3MultipleCiphers` (709) reaches Python only via `apsw-sqlite3mc` (16);
`rigglemania/pysqlcipher3` (154) is idle since 2023. `sqlcipher3` is below our 500-star bar; we
accept it because it mirrors the `sqlite3` DB-API and the security comes from SQLCipher. Its
classes do not subclass `sqlite3`'s, so this change adds one connection type and one set of error
tuples (design D1). **Reused as ideas:** SQLite `secure_delete`, the backup API, and
`sqlcipher_export` for migration.

**Built here:** the keyed opener, the lock protocol, and the encrypt/backup/restore commands,
because each binds to our file layout.

## Why

`schemas.db.connect_user_store` opens plain SQLite. A laptop backup, a synced folder or a stray
copy exposes every contact. Backup hints print `sqlite3 … .backup`, which writes plaintext.

## What Changes

- **Encryption at rest by default** through SQLCipher, for every SQLite file we write that holds
  person data. A plaintext store fails closed with the fix command.
- **Key custody**: a random raw key from a permission-checked key file
  (`UNIVERSAL_CONTACTS_DB_KEY_FILE`, for headless agents) or the OS keychain; never an argument or
  environment value.
- **Maintenance lock** every opener honours; migrations (row 1a's runner) run under it.
- **`ucontacts vault init | encrypt | backup | restore`**, each staged, verified, journalled and
  recoverable. `restore` runs registered on-restore hooks (row 1b rotates its feed epoch there).
- **`vault_meta`** holds the vault ID; later rows add their own keys.

## Capabilities

- **New `vault-security`**: encryption, keys, lock, migration, backup, restore.
- **Modified `universal-schema`**: FTS5 with `secure-delete` is required.
- **Modified `export`**: `search()` has no `LIKE` fallback.

## Impact

`schemas/db.py` (connection type, error tuples, keyed opener, lock), every module annotated with
`sqlite3.Connection` or catching `sqlite3.*`, `cli.py` (`vault`). New dependencies: `sqlcipher3`,
`keyring`. Depends on row 1a. **Platform: POSIX only (macOS and Linux)**: the lock uses
`fcntl.flock`; Windows is out of scope for 1.0.

## Out of scope

- Authorization, tokens, receipts, audit (`vault-authorization-and-receipts`, 2b); forget
  (`vault-forget-erasure`, 2c).
- Key rotation; per-person crypto-shredding; erasing copies outside the vault (OS snapshots).

## Open question for the owner

Keep the replaced store as `people.db.pre-restore` after a restore until the next successful
backup (proposed), or delete it at once?
