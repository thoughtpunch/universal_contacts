# Proposal: Stable person IDs and one change feed (`stable-person-ids`)

## Prior Art

**Reused as ideas** (research notes:
[msgvault/Hermes/OpenClaw](../../../docs/research/2026-12-07-msgvault-hermes-openclaw.md) §1.2,
§1.3, §1.5; [entity resolution and standards](../../../docs/research/2026-12-07-entity-resolution-and-standards.md)
§2.3, §3.4):

- **msgvault**: one stable vCard UID per person; retired UIDs resolve to the survivor; deleted
  UIDs stay retired; a change feed with an opaque cursor bound to its filter, `has_more` from a
  one-row lookahead, and `invalid_cursor` → restart.
- **Reltio / Wikidata redirects**: loser IDs keep resolving to the winner and are never reused.
  **Amperity**: stable IDs with deterministic tie-breaks.
- **CardDAV `sync-collection` (RFC 6578)**: a baseline plus an opaque sync token that can
  expire and force a resync.
- **RFC 9562** UUID v7 (with the §6.2 monotonic counter); **RFC 9553/9982** JSContact `uid`;
  **RFC 6350** vCard `UID`.

**Reused from this repository**: `merge.execute_merge` and `MergeSnapshot`, `undo_merge` and
`restore_merged_person` (undo already restores the old ID), the durable
`identity_candidate_findings` log, `directory_cards` card IDs and `apple_contact_id` as
source-record identity.

**Built here, and why**: a durable ID registry with source-record membership, a staged rebuild
that preserves that membership, and the feed. No library keeps stable IDs across a re-derived
clustering of personal contacts. UUID v7 is about 20 lines: stdlib `uuid.uuid7` needs Python
3.14 and we support ≥ 3.12; `oittaa/uuid6-python` (182★) is below our bar for so little code.

## Why

Every answer to the three agent questions hands an agent an ID that it stores: Hermes memory,
OpenClaw Knowledge, Honcho peers and msgvault links key their rows on it. That is the
**source of truth** role, and today it fails:

- `rebuild` (`flush_identity_projection` → `storage.reset_identity_projection`) deletes every
  `persons` row; the replay mints new IDs (`resolution._create_person`, `uuid4()`), and the CLI
  asks the owner to re-import in a second command, so nothing can roll back.
- A merged-away ID survives only as a soft-deleted row and a `merge_log` edge.
- Splits mint a fresh ID; claims and decisions planned by other changes would reference
  `persons(id)`, which a rebuild deletes under `foreign_keys = ON`.
- `merges_since(min_seq)` reports only merges, undos and a "start over" `rebuild` marker.

## What Changes

- **Durable registry.** `person_id_registry` holds every `person_id` ever issued, its status
  (`live`, `merged`, `dormant`, `forgotten`), redirect and the one canonical `contact_revision` (the ledger reads it). Claims, vetoes
  and decisions reference it, never `persons`. Existing canonical IDs are kept; new ones are
  UUID v7. Exports carry `uid = urn:uuid:<person_id>`.
- **Membership by source record.** `person_records` binds each durable source record (card ID,
  vCard UID, `apple_contact_id`, or the finding ID when a source has none) to one
  `person_id`. Email and phone values are not anchors; a recycled address can never revive an
  old ID.
- **Survival rules.** Merge: the loser redirects. Undo: the old ID returns. Split: the
  carved-off part gets a new ID, with an explicit allocation of ambiguous claims appended as
  timestamped allocation rows (claims stay immutable); an exact
  reversal of a recorded merge is an undo and gets its old ID back. Rebuild: membership is
  kept; new joins and splits the replay proposes are held for review, never applied. Forget:
  the ID resolves like an unknown one and is retired.
- **Staged atomic rebuild.** `ucontacts rebuild` replays the durable findings into staging
  tables, validates, and publishes in one transaction. Readers keep the old snapshot until
  then; a failure changes nothing.
- **`resolve_person_id(id)`** returns the current `person_id`, `status` and `redirected_from`.
- **One feed.** `baseline_snapshot()` gives the registry, a watermark and a signed cursor;
  `changes_since(cursor)` walks `person_created`, `merged`, `unmerged`, `split`, `forgotten`,
  `claim_changed` (with `contact_revision`), `dormant`, `reactivated`. One cursor codec for
  engine, CLI and MCP; each walk captures an upper sequence; `has_more` counts only events the
  filter admits; `complete_through` is the delivered boundary the cursor signs. No `rebuild`
  event. Lookup answers a forgotten ID like an unknown one; the feed and baseline carry only
  the opaque retired ID.
- **`merges_since` deprecated** with a warning, removed in 1.0.0.

Downstream stores keep our `person_id` and follow the feed.

## Capabilities

- **Modified `universal-schema`**: registry, membership and feed tables; the projection rebuild.
- **Modified `identity-resolution`**: ID survival, staged rebuild, `resolve_person_id`.
- **Modified `export`**: baseline and feed; `merges_since` deprecated; `uid` in exports.

## Impact

`storage.py`, `resolution.py`, `merge.py`, `merge_undo.py`, `engine.py`, `cli.py`,
`file_contacts.py`. No new dependency; no change to scoring. `contact-facts-ledger`,
`agent-identity-api` and `vault-security` reference the registry; the MCP change exposes the
feed through this codec.

## Out of scope

- Claim payloads in `claim_changed` beyond `contact_revision` and field names
  (`contact-facts-ledger`); MCP tools for the feed (`agent-mcp-surface-v1`).
- Forget's erasure and re-import block (`vault-security`); who may commit a split, merge or
  undo (`vault-security` authorization matrix).
- Applying replay-proposed joins or splits automatically; time-based cursor expiry.

## Open questions for the owner

1. Remove `merges_since` in 1.0.0 (proposed), or keep it through 1.x?
2. A record from a source with no record ID is identified by its finding ID, so an edited
   row is a new record. Acceptable for CSV/JSON imports without an ID column?
