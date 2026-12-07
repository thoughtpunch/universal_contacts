# Proposal: Vault security (`vault-security`)

## Prior Art

Research: [entity resolution and standards](../../../docs/research/2026-12-07-entity-resolution-and-standards.md)
§5.1–5.4; [msgvault/Hermes/OpenClaw](../../../docs/research/2026-12-07-msgvault-hermes-openclaw.md)
§1.3, §1.5, §3.3, §5.3.

**Reused (checked with `gh api` on 2026-12-07):**

| Need | Choice | Stars / licence / last push |
|---|---|---|
| Cipher engine | `sqlcipher/sqlcipher` | 7,347 / BSD-3-Clause / 2026-12-01 |
| Python binding | `coleifer/sqlcipher3` (PyPI 0.6.5, bundled SQLCipher wheels for CPython 3.10–3.13+, macOS/Linux/Windows) | 128 / Zlib / 2026-11-23 |
| Keychain | `jaraco/keyring` 25.7.0 | 1,522 / MIT / 2026-10-29 |
| Cross-process lock | stdlib `fcntl.flock` | — |

Rejected: `rogerbinns/apsw` (960) is not DB-API compatible with `sqlite3`;
`utelle/SQLite3MultipleCiphers` (709) reaches Python only via `apsw-sqlite3mc` (16);
`rigglemania/pysqlcipher3` (154) is idle since 2023. `sqlcipher3` is below our 500-star bar;
we accept it because it mirrors the `sqlite3` DB-API and the security comes from SQLCipher.
It is not a drop-in at the type level (its classes do not subclass `sqlite3`'s), so this
change adds one connection type and one set of error tuples (design D1).

**Reused as ideas:** msgvault's write families hidden until enabled, agent tokens stored as
SHA-256 and shown once, "a model's tool arguments do not count as human approval"; MCP
annotations are hints only, so the server enforces; salted identifier-hash tombstones with
purge and backup rotation instead of crypto-shredding; an audit log without values; SQLite
`secure_delete` and FTS5 `secure-delete` for erasure.

**Built here:** the authorization matrix, operation receipts, the audit log and the forget
cascade, because each binds to our own schema.

## Why

Agents ask the vault the three questions all day, about real people. Today:

- `schemas.db.connect_user_store` opens plain SQLite.
- Any MCP client gets every write tool unless `--read-only`, and an agent can supply both a
  confirmation token and the "approval" for a merge.
- Nothing records which agent wrote what; retries share one global idempotency key space.
- `forget_person` keeps every value behind a reversible tombstone that a rebuild deletes.

## What Changes

- **Encryption at rest by default** through SQLCipher, for the store and every other SQLite
  file we write that holds person data. A plaintext store fails closed with the fix command.
- **Key custody**: a random raw key from a permission-checked key file
  (`UNIVERSAL_CONTACTS_DB_KEY_FILE`, for headless agents) or the OS keychain; never an
  environment value.
- **`ucontacts vault encrypt`** migrates under a cross-process maintenance lock that every
  opener honours, with staged export, verification, durable rename and recovery.
  **`vault backup`** writes encrypted copies.
- **One authorization matrix** (family × surface → `none` | `preview` | `commit`), with
  per-family delegation, token re-check at every call, and preview tokens bound to the exact
  operation, with the requester bound separately from the committing owner. This change owns
  the one preview TTL (24 hours), the one error mapping and the one receipt table
  (`operation_receipts`, keyed by vault, principal, operation and key).
- **Scoped agent tokens**, hashed, shown once.
- **Append-only audit log** of writes and previews-to-commit, with no personal data.
- **Forget** erases the person's values from every store we write and blocks re-import,
  scoped by source record and tenure over lookup-equivalent key families, never touching a
  current holder of a transferred or shared value; the labels store is purged through a
  recoverable job. Lookup then answers like an unknown value; the feed keeps only the opaque
  retired ID. Never delegable.
- **No contact text in error messages.** (The `content_warning` field belongs to the MCP
  change.)

## Capabilities

- **New `vault-security`**: encryption, keys, maintenance lock, migration, backups,
  authorization matrix, tokens, receipts, audit, forget tombstones.
- **Modified `identity-resolution`**: forget erasure and re-import block.

## Impact

`schemas/db.py` (connection type, error tuples, keyed openers, lock), every module annotated
with `sqlite3.Connection` or catching `sqlite3.*`, `storage.py` (new tables), `engine.py` and
ingest paths (forget), `mcp_server.py` (matrix), `cli.py` (`vault`, `decide`, `unforget`).
New dependencies: `sqlcipher3`, `keyring`. Forget becomes irreversible for data.

## Out of scope

- Key rotation, per-person crypto-shredding, hash-chained audit rows.
- HTTP transport, OAuth, any listener (stdio only in 1.0).
- Gating the CLI and the in-process Python API (both act as the owner).
- Attribute-level redaction; MCP tool names, flags and envelope fields (`agent-mcp-surface-v1`).
- Windows: the maintenance lock uses POSIX `flock`; 1.0 supports macOS and Linux.
- Erasing copies outside the vault (old backups, OS snapshots, downstream stores); forget
  reports them and emits the `forgotten` event.

## Open questions for the owner

1. Delegation flags exist for `review` and `merge` only (admin and forget never). Default
   none, as the roadmap proposes?
2. Operation receipts are kept 30 days, then deleted. Long enough?
3. Supporting Windows in 1.0 would need a lock library; drop Windows (proposed) or add one?
