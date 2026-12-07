# Proposal: Vault security (`vault-security`)

## Why

Agents will ask the vault the three questions ("Is this this person?", "Are these two the same
person?", "Update what we know about this person") all day, and the answers are about real
people. The roadmap's principles 7 and 8 (contact text is untrusted; local and private,
encrypted at rest) and the 1.0 gate ("encrypted at rest by default; a plaintext store is
migrated by one command") are not met today:

- `schemas.db.connect_user_store` opens plain SQLite; AGENTS.md calls the owner's store
  "unencrypted plain SQLite".
- Any MCP client that can start `universal-contacts mcp` gets every write tool, including
  `merge_people`, `split`, `set_owner` and `import`. Only `--read-only` narrows it.
- Nothing records which agent made which write.
- `forget_person` sets a reversible tombstone on the `persons` row and keeps every value. A
  rebuild deletes `persons`, so the tombstone, and with it the re-import block, is lost.
- Nothing in tool output marks names and notes as text written by other people.

## What Changes

- **Encryption at rest by default.** `connect_user_store` opens the store with SQLCipher via
  `sqlcipher3`. A new store is encrypted when created. Opening a plaintext store on disk fails
  closed with `PlaintextStoreError` naming the fix command. In-memory stores (tests) stay
  plain.
- **Key custody.** A random 256-bit raw key, read from `UNIVERSAL_CONTACTS_DB_KEY` (hex) if
  set, else from the OS keychain via `keyring`. The key never appears in logs, argv, the
  store or error text.
- **One-command migration.** `universal-contacts vault encrypt` copies a plaintext store into
  an encrypted one with `sqlcipher_export`, verifies it, swaps it in atomically and deletes the
  plaintext file and its WAL. It lists, but does not delete, other plaintext copies it finds.
- **Encrypted backups.** `vault backup` writes an encrypted copy with the same key; every hint
  that today prints `sqlite3 … ".backup …"` points to it instead.
- **Write families on MCP.** Every tool belongs to one family: `read`, `observe`, `review`,
  `merge`, `admin`. `read` and `observe` are on by default; the rest are registered only when
  enabled, so they are absent from `tools/list` and fail as unknown tools.
- **Scoped agent tokens.** `vault token create --name hermes --family review` prints a secret
  once and stores only its SHA-256 hash. `mcp --token-file PATH` enables the token's families.
  An unknown, expired or revoked token stops the server from starting.
- **Audit log.** An append-only `audit_log` records every write from MCP and the CLI: actor,
  surface, tool, family, outcome, error code, `person_id`s and counts. No names, identifier
  values, arguments or hashes of them.
- **Forget that sticks.** Forget purges the person's values, records salted hashes
  (HMAC-SHA-256 with a per-vault secret) of every identity key the person held in
  `forget_tombstones`, and blocks any re-import that carries one of those keys. The tombstones
  survive a rebuild. Unforget lifts the block only; nothing comes back.
- **Untrusted content labelling.** MCP responses that carry contact text include a fixed
  `content_notice`; the server `instructions` say the same; error messages never quote
  contact text.
- **No network listener.** MCP is stdio only.

## Capabilities

- **New `vault-security`**: encryption, key custody, migration, backups, write families,
  agent tokens, audit log, untrusted labelling, no listener, forget tombstones.
- **Modified `identity-resolution`**: forget purges and blocks re-import; unforget lifts the
  block without restoring.

## Impact

- `schemas/db.py`, `storage.py` (four new tables), `engine.py` and ingest paths (forget),
  `mcp_server.py`, `cli.py` (`vault` group).
- New dependencies: `sqlcipher3` and `keyring`.
- Behaviour change: forget becomes irreversible for data. Existing reversible tombstones are
  converted by the migration (see design D6).

## Prior Art

Research: [entity resolution and standards](../../../docs/research/2026-12-07-entity-resolution-and-standards.md)
§5.1–5.4; [msgvault/Hermes/OpenClaw](../../../docs/research/2026-12-07-msgvault-hermes-openclaw.md)
§1.3, §1.5, §3.3, §5.3.

**Reused (checked with `gh api` on 2026-12-07):**

| Need | Choice | Stars / licence / last push |
|---|---|---|
| Cipher engine | `sqlcipher/sqlcipher` | 7,347 / BSD-3-Clause / 2026-12-01 |
| Python binding | `coleifer/sqlcipher3` (PyPI `sqlcipher3` 0.6.5, wheels with SQLCipher bundled for CPython 3.10–3.13+ on macOS, Linux and Windows) | 128 / Zlib / 2026-11-23 |
| Keychain | `jaraco/keyring` (25.7.0) | 1,522 / MIT / 2026-10-29 |

Rejected: `rogerbinns/apsw` (960) is not a drop-in for stdlib `sqlite3`, so all of
`storage.py` would change; `utelle/SQLite3MultipleCiphers` (709, MIT) reaches Python only via
`apsw-sqlite3mc` (16); `rigglemania/pysqlcipher3` (154) is idle since 2023. `sqlcipher3` is
below our 500-star bar; we accept it because it is a thin DB-API 2 binding mirroring `sqlite3`
(the swap is one function) and the security comes from SQLCipher. We pin it and test its
wheel in CI.

**Reused as ideas:** msgvault's hidden-until-enabled write families, SHA-256 agent tokens
shown once, loopback-only HTTP and "treat archive content as untrusted"; gogcli's
`--wrap-untrusted`; server-side enforcement because MCP annotations are only hints; salted
identifier-hash tombstones with purge plus backup rotation; an audit log with no values.

**Built here:** the family table and token check (a few dozen lines around `FastMCP`), the
audit table, and the forget purge, because they bind to our own schema.

## Out of scope

- Key rotation (`PRAGMA rekey`), per-person crypto-shredding, hash-chained audit rows.
- Any HTTP transport, OAuth for MCP, remote access.
- Family gating on the CLI (the CLI is the owner) and on the Python API.
- Attribute-level redaction (hiding birthdays or addresses per scope).
- A CLI `--wrap-untrusted` flag; a `vault restore` command (restore is documented as a copy).
- Forget scope `this_context`, which keeps its current behaviour.

## Open questions for the owner

1. Env before keychain (proposed, for headless agents and CI), or keychain only with env
   allowed just for tests?
2. Keep `observe` on by default for a token-less MCP server, as the roadmap says, or require
   a token for any write?
3. Is `export` a `read` tool (proposed, paginated) or `admin`?
4. Forget is now irreversible. Do you also want a reversible "hide" for 1.0, or is the
   existing `demote_person` enough?
