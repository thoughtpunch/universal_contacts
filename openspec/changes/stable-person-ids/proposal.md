# Proposal: Stable person IDs and one change feed (`stable-person-ids`)

## Why

Every answer to the three agent questions ("Is this this person?", "Are these two the same
person?", "Update what we know about this person") hands an agent an ID that it then stores:
Hermes memory, OpenClaw Knowledge pages, Honcho peers and msgvault links all key their rows on
it. That makes us the **source of truth** role in the roadmap, and today we fail it:

- `rebuild` (`flush_identity_projection` → `storage.reset_identity_projection`) deletes every
  `persons` row and the replay mints every canonical ID anew (`resolution._create_person`,
  `uuid4()`). Every ID an agent holds dies.
- A merged-away ID survives only as a soft-deleted `persons` row and a `merge_log` edge; no
  call says "this ID now means that person".
- Splits mint a fresh `uuid4()` (`merge.split_person`, `PeopleEngine.merge_persons_split_person`)
  even when the carved-off part is exactly a person that was merged in earlier.
- `merges_since(min_seq)` reports only merges, undos and a `rebuild` marker that tells the
  consumer to throw everything away. Forgets, splits and new people are invisible.

## What Changes

- **`person_id`.** The canonical ID becomes a stable, opaque `person_id` (UUID v7 form for new
  people), also the vCard `UID` (`urn:uuid:<person_id>`) and JSContact `uid`. Existing
  canonical IDs become `person_id`s unchanged. A `person_id` is never reused.
- **ID registry and anchors.** A durable `person_id_registry` records every ID ever minted and
  its status (`live`, `merged`, `forgotten`, `dormant`) and redirect target. `person_anchors`
  records which identity keys (the keys `storage.veto_keys` already uses) and source cards
  (`directory_cards.source:card_id`, `apple_contact_id`) an ID is bound to. Neither table is
  cleared by a rebuild.
- **Survival rules.** Merge: the loser redirects to the survivor. Undo: the restored person
  keeps its old ID (today's `restore_merged_person` behaviour, now guaranteed) and its redirect
  is lifted. Split: the carved-off part reclaims a merged-away ID when it is that person
  coming back, else gets a new ID. Rebuild: a deterministic re-anchoring pass gives each rebuilt
  person the ID its anchors were bound to, with a stated tie-break and conflict rule. Forget:
  the ID resolves exactly like an unknown ID and is retired forever.
- **`resolve_person_id(id)`** returns the current `person_id`, `status` and `redirected_from`.
- **One change feed.** `changes_since(cursor, limit)` over an append-only `change_events`
  table: `person_created`, `merged`, `unmerged`, `split`, `forgotten`, `claim_changed`, with
  an opaque cursor, `has_more`, `complete_through` and `invalid_cursor` → restart from zero.
  CLI `changes --json`. Events carry IDs and field names only, never names or values.
- **No `rebuild` event.** With stable IDs a rebuild that reproduces the same people changes
  nothing a consumer can see; any real difference is reported as ordinary `merged`, `split`
  or `person_created` events with `cause: "rebuild"`.
- **`merges_since` deprecated.** It keeps its current contract as a view until 1.0, emits a
  `DeprecationWarning`, and is **removed in 1.0.0**. `change_cursor_for_merge_seq(seq)`
  converts an existing watermark so consumers switch without a full resync.
- **Migration.** One additive, idempotent migration seeds the registry from `persons` (merged
  rows become redirects, forgotten rows become `forgotten`), binds anchors from open
  `identifiers` rows and activated directory cards, and back-fills the feed from the
  `merge_log` events since the newest rebuild marker.

Downstream stores (Hermes, OpenClaw, Honcho, msgvault) keep our `person_id` as their foreign
key and follow the feed; they never mint their own ID for a person we know.

## Capabilities

- **Modified `universal-schema`**: registry, anchor and change-event tables; the projection
  reset keeps them.
- **Modified `identity-resolution`**: `person_id` survival through merge, undo, split, rebuild
  and forget; `resolve_person_id`.
- **Modified `export`**: the change feed; `merges_since` becomes a deprecated view; exports
  carry `person_id` as `uid`.

## Impact

- `storage.py` (three tables, migration, `reset_identity_projection` keeps them),
  `resolution.py` and `merge.py` (mint through one `ids.mint_person_id`), `merge_undo.py`
  (lift redirect), `engine.py` (`resolve_person_id`, `changes_since`, re-anchoring;
  `_rebind_owner_decisions` shrinks), `cli.py` (`changes`, `resolve-id`), `file_contacts.py`
  (`uid`).
- No new dependency. No change to matching, scoring or merge decisions.

## Prior Art

**Reused as ideas** (research notes:
[msgvault/Hermes/OpenClaw](../../../docs/research/2026-12-07-msgvault-hermes-openclaw.md) §1.2,
§1.3, §1.5; [entity resolution and standards](../../../docs/research/2026-12-07-entity-resolution-and-standards.md)
§2.3, §3.4):

- **msgvault**: one stable vCard UID per person; retired UIDs resolve to the survivor; deleted
  UIDs stay retired forever; `list_changes` with opaque cursor bound to the filter,
  `has_more` from a one-row lookahead, `complete_through`, `invalid_cursor` → restart.
- **Reltio / Wikidata redirects**: loser URIs keep resolving to the winner, never reused.
- **Amperity**: stable IDs with deterministic tie-breaks.
- **CardDAV `sync-collection` (RFC 6578)**: opaque sync token that may expire and force a resync.
- **RFC 9562** UUID v7 layout; **RFC 9553/9982** JSContact `uid`; **RFC 6350** vCard `UID`.

**Reused from this repository**: `merge_log` and `MergeSnapshot` (who moved where),
`restore_merged_person` (undo already keeps the ID), `veto_keys` / `rebind_key_vetoes` (the
key-binding pattern the anchors generalise), `identity_candidate_findings` replay.

**Built here, and why**: the re-anchoring pass and the feed. No library re-attaches stable
IDs to a re-derived clustering of personal contacts. UUID v7 generation is about 15 lines
(stdlib `uuid.uuid7` arrives only in Python 3.14; `oittaa/uuid6-python` has 182 stars, below
our bar for a dependency this small).

## Out of scope

- Claim-level payloads for `claim_changed` (added by `contact-facts-ledger`).
- MCP tools for the feed and `resolve_person_id` (`agent-mcp-surface-v1`).
- Forget's data purge and re-import block (`vault-security`); this change covers only how a
  forgotten ID resolves.
- Cursor expiry by age; cursors are invalidated only by an epoch change.

## Open questions for the owner

1. Remove `merges_since` in 1.0.0 (proposed), or keep it through 1.x?
2. A `dormant` ID (every anchor gone after a rebuild, e.g. its source was deleted) resolves as
   `dormant`, not as unknown. Should the feed also announce it (a seventh event kind), or is
   `resolve_person_id` enough?
3. Back-fill `person_created` for every existing live person at migration so a new consumer
   can bootstrap from the feed alone, or leave bootstrap to `export`?
