# Proposal: Forget erasure (`forget-erasure`, roadmap row 2c)

## Prior Art

Research: [entity resolution and standards](../../../docs/research/2026-12-07-entity-resolution-and-standards.md)
§5.3–5.4; [msgvault/Hermes/OpenClaw](../../../docs/research/2026-12-07-msgvault-hermes-openclaw.md) §5.3.

**Reused as ideas:** salted identifier-hash tombstones with purge and backup rotation instead of
crypto-shredding; SQLite `secure_delete` and FTS5 `secure-delete` for erasure; the transactional
outbox pattern for a purge that must reach a second database file. **Reused code:** stdlib
`hmac`; row 1a's `connect_store` settings (`secure_delete`, FTS5 `secure-delete`).

**Built here:** the tombstone block, the purger registry and the external-store job protocol,
because each binds to our own tables and record keys.

## Why

`forget_person` keeps every value behind a reversible tombstone on `persons`, which a rebuild
deletes. The person's names and identifiers stay in `identifiers`, `merge_log` snapshots,
`corrections`, findings, FTS and the WAL. The 1.0 release gate requires forget to erase the
person's values from every store we write without touching a current holder of a transferred or
shared value.

## What Changes

- **Tombstones** hold only HMACs (per-vault `forget_salt` in `vault_meta`) over lookup-equivalent
  key families and record keys, with the tenure of each value; they survive every rebuild.
- **One block function** on every ingest path (sync, import, activation, replay, observe), scoped
  by record and tenure; a shared value is held for owner review; `ucontacts transfer-key` releases
  an open block to a named person.
- **Erase** in one transaction through a `FORGET_PURGERS` registry that every person-scoped table
  must join (coverage test), then scrub, checkpoint, and rely on `secure_delete`.
- **A generic `forget_jobs` protocol** for vault stores in other files, tested with a fake store.
  Owner gold labels plug in at `owner-gold-set-audit` (8b); claims at `contact-facts-core` (3a);
  write-back archives at `contacts-writeback-forget` (W3); derived indexes at
  `agent-identity-api` (7b). This change has no test dependency on any of them.
- **CLI-only `unforget`**, `vault forget-migrate` for old reversible tombstones,
  `vault forget-resume` for a failed external job. Forget is never delegable (2b's matrix).

## Capabilities

- **New `forget`** (formerly planned as `vault-security`): tombstones, purgers, external-store jobs.
- **Modified `identity-resolution`**: forget erasure and re-import block.
- **Modified `universal-schema`**: a forgotten `persons` row is scrubbed, not merely stamped.
- **Modified `export`**: `get_forgotten()` labels never carry a human name.

## Impact

`engine.py` and every ingest path (block), `storage.py` (new tables, purgers), `cli.py`
(`transfer-key`, `unforget`, `vault forget-*`), new `vault/forget.py`. Depends on rows 1a, 2b.
Forget becomes irreversible for data. No new dependency. Platform: POSIX (macOS and Linux).

## Out of scope

- Erasing copies outside the vault (old backups, OS snapshots, downstream stores): forget reports
  backup count; row 1b's `forgotten` event lets downstream stores erase their own rows.
- Per-person crypto-shredding; tombstoning names (they collide between people).
- An MCP forget tool (`agent-mcp-surface-v1`, 9a, previews only).
