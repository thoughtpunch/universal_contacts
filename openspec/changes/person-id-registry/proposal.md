# Proposal: Person ID registry (`person-id-registry`, roadmap row 1a)

## Prior Art

Research: [msgvault/Hermes/OpenClaw](../../../docs/research/2026-12-07-msgvault-hermes-openclaw.md)
§1.2, §1.3; [entity resolution and standards](../../../docs/research/2026-12-07-entity-resolution-and-standards.md)
§2.3, §3.4.

- **msgvault**: one stable UID per person; retired UIDs resolve to the survivor and stay retired.
- **Reltio / Wikidata redirects**: loser IDs keep resolving to the winner and are never reused.
  **Amperity**: stable IDs with deterministic tie-breaks.
- **RFC 9562** UUID v7 (with the §6.2 monotonic counter).
- **SQLite `PRAGMA user_version`**: the standard ordered-migration marker.

**Reused from this repository**: `merge.execute_merge` and `MergeSnapshot`, `undo_merge` and
`restore_merged_person` (undo already restores the old ID), the durable
`identity_candidate_findings` log, `directory_cards` card IDs and `apple_contact_id` as
source-record identity.

**Built here, and why**: a durable ID registry with source-record membership. No library keeps
stable IDs across a re-derived clustering of personal contacts. UUID v7 is about 20 lines: stdlib
`uuid.uuid7` needs Python 3.14 and we support ≥ 3.12; `oittaa/uuid6-python` (182★) is below our
bar for so little code. The migration runner is ~40 lines over `PRAGMA user_version`; Alembic and
yoyo target server databases and add a dependency for no gain on one SQLite file.

## Why

Every answer to the three agent questions hands an agent an ID that it stores. Today:

- `rebuild` deletes every `persons` row and the replay mints new IDs (`uuid4()`), so every
  downstream reference breaks.
- A merged-away ID survives only as a soft-deleted row and a `merge_log` edge.
- Splits mint a fresh ID; claims and decisions planned by later rows would reference
  `persons(id)`, which a rebuild deletes under `foreign_keys = ON`.
- Schema changes are ad hoc additive DDL with no ordered upgrade path.

## What Changes

- **Durable registry.** `person_id_registry` holds every `person_id` ever issued, its status
  (`live`, `merged`, `dormant`, `forgotten`), redirect and the one canonical `contact_revision`.
  Later person-scoped ledgers reference it, never `persons`. Existing canonical IDs are kept; new
  ones are UUID v7.
- **Membership by source record.** `person_records` binds each durable source record (card ID,
  vCard UID, `apple_contact_id`, or the finding ID when a source has none) to one `person_id`.
  Email and phone values are never record keys.
- **Explicit-target binding.** `registry.bind_record(record_key, person_id)` lets an owner
  operation bind a record to a named person without resolution: a restored card returns to its
  original person (used by `contacts-writeback-removals`, W1).
- **Survival rules.** Merge: the loser redirects. Undo: the old ID returns. Split: the carved-off
  records get a new ID; an exact reversal of a recorded merge is an undo. Rebuild: the replay
  projects each record into its member's ID; joins and splits the replay proposes are held for
  review. Source deletion: `dormant`; the same record returning: `live`. Forget: `forgotten`,
  answered like an unknown ID.
- **`resolve_person_id(id)`** returns the current `person_id`, `status` and `redirected_from`.
- **Ordered migrations.** One runner over `PRAGMA user_version`; every later row appends steps.
- **One store connection and a maintenance lock.** `schemas.db.connect_store` (replacing
  `connect_user_store`) is the only opener of a store file that holds person data: shared
  cross-process lock, `secure_delete`, FTS5 `secure-delete` required (no `LIKE` fallback),
  migrations under the exclusive lock. Plain SQLite today; the optional `store-encryption` (row 6)
  adds SQLCipher behind the same call. `vault_meta` holds the store's `vault_id`.

## Capabilities

- **Modified `universal-schema`**: registry, membership, migration runner, seed migration,
  connection seam, maintenance lock, `vault_meta`, FTS5 `secure-delete` required.
- **Modified `identity-resolution`**: ID survival, explicit binding, `resolve_person_id`.
- **Modified `export`**: `search()` has no `LIKE` fallback.

## Impact

`storage.py`, `resolution.py`, `merge.py`, `merge_undo.py`, `engine.py`, new `ids.py`,
`registry.py`, `migrations.py`, `schemas/db.py` (`connect_store`, lock). No new dependency; no
change to scoring. Platform: POSIX (macOS and Linux) only: the lock uses `fcntl.flock`.

## Out of scope

- At-rest encryption, key custody, backup and restore (`store-encryption`, row 6, optional).
- The change feed, baseline and staged atomic rebuild (`staged-rebuild-and-feed`, 1b).
- `claim_allocations`, `claims.source_record_id` and claim allocation at split
  (`contact-facts-core`, 3a, which extends `preview_split`).
- Forget's erasure and re-import block (`forget-erasure`, 2c); who may commit a split,
  merge, undo or bind (`agent-permissions-and-receipts`, 2b); `uid` in exports
  (`trusted-sources-and-exports`, 4a).

## Open question for the owner

A record from a source with no record ID is identified by its finding ID, so an edited row is a
new record. Acceptable for CSV/JSON imports without an ID column?
