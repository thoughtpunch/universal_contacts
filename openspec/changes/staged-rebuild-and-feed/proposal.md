# Proposal: Staged rebuild and change feed (`staged-rebuild-and-feed`, roadmap row 1b)

## Prior Art

Research: [msgvault/Hermes/OpenClaw](../../../docs/research/2026-12-07-msgvault-hermes-openclaw.md)
§1.3, §1.5; [entity resolution and standards](../../../docs/research/2026-12-07-entity-resolution-and-standards.md)
§3.4.

- **msgvault**: a change feed with an opaque cursor bound to its filter, `has_more` from a
  one-row lookahead, `complete_through`, and `invalid_cursor` → restart.
- **CardDAV `sync-collection` (RFC 6578)**: a baseline plus an opaque sync token that can expire
  and force a resync.
- **SQLite WAL snapshot isolation**: readers keep the old snapshot until a writer commits, which
  makes one-transaction publish enough for an atomic rebuild.

**Built here, and why**: the feed and the staged publish bind to our own registry (row 1a) and
tables. No library provides either for a local SQLite store. HMAC signing uses stdlib `hmac`.

## Why

- `rebuild` resets the projection and commits before the replay, so a crash or a bad replay
  leaves a half-built store with nothing to roll back to.
- `merges_since(min_seq)` reports only merges, undos and a "start over" marker. Downstream
  stores (Hermes memory, OpenClaw Knowledge) need every identity change about a `person_id`.

## What Changes

- **Staged atomic rebuild.** `ucontacts rebuild` replays the findings into a staging schema
  attached to the store connection (row 1a's `connect_store`, encrypted only if the optional row 6
  is enabled), applies membership (1a) and the forget block (row 2c),
  validates, and publishes in one transaction. Readers keep the old snapshot until then; a failure
  changes nothing.
- **One feed.** `baseline_snapshot()` gives the registry, a watermark and a signed cursor;
  `changes_since(cursor)` walks `person_created`, `merged`, `unmerged`, `split`, `forgotten`,
  `claim_changed`, `dormant`, `reactivated`. One cursor codec for engine, CLI and MCP; each walk
  captures an upper sequence; `complete_through` is the delivered sequence the cursor signs.
- **Events from every lifecycle operation** of 1a and from forget (2c), in the same transaction.
  `claim_changed` is defined here; `contact-facts-core` (3a) emits it for claim writes.
- **`feed.reset_epoch`** rotates the epoch and cursor key, so old cursors fail as `invalid_cursor`;
  a migration that cannot continue the sequence calls it, and so does any later operation that
  replaces the store file (row 6's `vault restore`).
- **`merges_since` deprecated** with a warning, removed in 1.0.0.

## Capabilities

- **Modified `universal-schema`**: change-event ledger; staged publish of the projection.
- **Modified `identity-resolution`**: staged atomic rebuild.
- **Modified `export`**: baseline and feed; `merges_since` deprecated.

## Impact

`storage.py`, `engine.py`, `cli.py` (`rebuild`, `changes`), new `feed.py`, `feed_cursor.py`.
Depends on rows 1a, 2c. No new dependency. Platform: POSIX (macOS and Linux).

## Out of scope

- MCP tools for the feed (`agent-mcp-surface-v1`, 9a); claim payloads beyond `contact_revision`
  and field names (3a).
- Time-based cursor expiry; applying replay-proposed joins or splits automatically.

## Open question for the owner

Remove `merges_since` in 1.0.0 (proposed), or keep it through 1.x?
