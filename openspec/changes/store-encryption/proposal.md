# Proposal: Optional store encryption (`store-encryption`, roadmap row 6)

## Prior Art

Research: [entity resolution and standards](../../../docs/research/2026-12-07-entity-resolution-and-standards.md)
§5.1–5.2; [msgvault/Hermes/OpenClaw](../../../docs/research/2026-12-07-msgvault-hermes-openclaw.md) §1.5.

**Reused (checked with `gh api` on 2026-12-07):**

| Need | Choice | Stars / licence / last push |
|---|---|---|
| Cipher engine | `sqlcipher/sqlcipher` | 7,347 / BSD-3-Clause / 2026-12-01 |
| Python binding | `coleifer/sqlcipher3` (PyPI 0.6.5, bundled SQLCipher wheels for CPython 3.10–3.13+) | 128 / Zlib / 2026-11-23 |
| Keychain | `jaraco/keyring` 25.7.0 | 1,522 / MIT / 2026-10-29 |
| Disk encryption already on the Mac | FileVault (OS) | — |

Rejected: `rogerbinns/apsw` (960) is not DB-API compatible with `sqlite3`;
`utelle/SQLite3MultipleCiphers` (709) reaches Python only via `apsw-sqlite3mc` (16);
`rigglemania/pysqlcipher3` (154) is idle since 2023. `sqlcipher3` is below our 500-star bar; we
accept it because it mirrors the `sqlite3` DB-API and the security comes from SQLCipher, and
because it is an optional extra, not a base dependency. Its classes do not subclass `sqlite3`'s,
so this change adds one connection type and one set of error tuples (design D1). **Reused as
ideas:** the SQLite backup API and `sqlcipher_export` for migration. **Reused from this
repository:** row 1a's `connect_store` seam and maintenance lock, row 2b's private-file permission
rule, row 1b's `feed.reset_epoch`.

**Built here:** the SQLCipher branch of `connect_store`, key custody, and the
encrypt/backup/restore commands, because each binds to our file layout.

## Why

FileVault already protects a lost or stolen laptop, so encryption is **not** on the owner path and
no earlier row depends on it. It matters when the store file leaves the Mac's disk encryption
(a backup drive, a synced folder, a stray copy) or when a shell-capable agent on the same account
could read the file directly. For those owners, an encrypted store and encrypted backups are worth
one command. Backup hints today print `sqlite3 … .backup`, which copies the file as it is.

## What Changes

- **Optional at-rest encryption** through SQLCipher, off by default, turned on per data home by
  `ucontacts vault encrypt`. Once on, every store file opened through `connect_store` (the people
  store, staging, backups, 8b's labels store) is encrypted, and a plaintext file in that home fails
  closed with the fix command. When off, nothing changes and no command asks for a key.
- **Key custody**: a random raw key from a permission-checked key file
  (`UNIVERSAL_CONTACTS_DB_KEY_FILE`, for headless agents) or the OS keychain; never an argument or
  environment value; `UNIVERSAL_CONTACTS_DB_KEY` is refused.
- **`ucontacts vault encrypt | backup | restore | key show`**, each staged, verified, journalled
  under row 1a's exclusive maintenance lock. `backup` and `restore` work on plain and encrypted
  homes alike; `restore` resets the change-feed epoch through `feed.reset_epoch` (1b).

## Capabilities

- **New `store-encryption`**: optional encryption, keys, migration, backup, restore.

## Impact

`schemas/db.py` (connection type, error tuples, SQLCipher branch of `connect_store`), every module
annotated with `sqlite3.Connection` or catching `sqlite3.*`, `cli.py` (`vault encrypt|backup|
restore|key`). New optional extra `encryption` with `sqlcipher3` and `keyring`. Depends on rows
1a, 1b, 2b, 8b. Lands after the first owner release and before row 10; nothing in the owner path
depends on it. Platform: POSIX (macOS and Linux), like row 1a's lock.

## Out of scope

- The connection seam, maintenance lock, `vault_meta`, `secure_delete` and FTS5 `secure-delete`
  (row 1a); authorization and token files (`agent-permissions-and-receipts`, 2b); forget
  (`forget-erasure`, 2c).
- Turning encryption off again (restore a backup taken before `encrypt`, or export); key rotation;
  per-person crypto-shredding; erasing copies outside the store (OS snapshots).

## Open questions for the owner

1. Keep the replaced store as `people.db.pre-restore` after a restore until the next successful
   backup (proposed), or delete it at once?
2. Should `ucontacts setup` offer encryption when it detects FileVault is off (proposed: mention
   it once, never require it)?
