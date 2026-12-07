# Design: Stable person IDs and one change feed

## Context

`persons.id` is the canonical ID today. It is minted with `uuid4()` in three places
(`resolution._create_person`, `merge.split_person`, `PeopleEngine.merge_persons_split_person`),
plus stub creation in `resolution.py`. `storage.reset_identity_projection` deletes `persons`,
`identifiers`, `name_variants`, `merge_candidates`, `soft_match_log` and
`identity_projection_state` and appends a `rebuild` marker (`REBUILD_MARKER_ID = "*"`) to
`merge_log`. The replay mints new IDs, so `corrections`, `veto_pairs` and `merge_log` rows
written before the rebuild name IDs that no longer exist; `rebind_key_vetoes` and
`_rebind_owner_decisions` patch vetoes and the owner back by identity key.

## Decisions

### D1. `persons.id` is the `person_id`

No rename and no second ID column. `persons.id` stays the primary key and every foreign column
(`identifiers.canonical_id`, `merge_log.*_canonical_id`, `corrections.entity_canonical_id`,
`veto_pairs`) keeps working. "Canonical ID" and `person_id` mean the same string; public
surfaces say `person_id`. Existing values are UUID v4; new values are UUID v7. Consumers MUST
treat the string as opaque and never parse the version or the timestamp.

`ids.mint_person_id(now, rand)` is the only minting function. It takes the injected clock and
an injectable random source (tests pass a seeded one), builds an RFC 9562 v7 value, and
retries if the value already exists in `person_id_registry`.

### D2. Two durable tables

```
person_id_registry(person_id PK, status, redirect_to, minted_at, status_changed_at,
                   cause, created_at, updated_at)
  status ∈ live | merged | forgotten | dormant
person_anchors(anchor PK-part, person_id PK-part, bound_at, released_at, created_at, updated_at)
  anchor = 'key:<identifier_type>:<normalized_value>'   -- the veto_keys form
         | 'card:<source>:<card_id>'                    -- directory card or apple_contact_id
```

Both are `TableCategory.LOG_APPEND`-like ledgers: rows are added and closed
(`released_at`), never deleted, and `reset_identity_projection` leaves them alone. An anchor
is "open" while `released_at IS NULL`. One anchor may have several open bindings only
transiently inside a merge transaction; at commit each anchor has at most one open binding
(enforced by a partial unique index on `anchor WHERE released_at IS NULL`).

Anchors are written by the same code that writes identifiers: insert/repoint/close of an
`identifiers` row opens/moves/closes its key anchor; directory activation binds the card.
Identifier types excluded from `veto_keys` (`org`, `job_title`, `department`, `url`) are not
anchors; `apple_contact_id` is an anchor of kind `card`.

### D3. Lifecycle

| Operation | Registry | Anchors | Feed |
|---|---|---|---|
| New person | insert `live` | bind its keys | `person_created` |
| Merge A→B | A: `merged`, `redirect_to=B` | move A's anchors to B | `merged{from:A, into:B}` |
| Undo of A→B | A: `live`, `redirect_to=NULL` | move the snapshot's anchors back to A | `unmerged{restored:A, from:B}` |
| Split of P | new part: reclaimed or new | move carved anchors | `split{from:P, into:[X]}` (+ `person_created` if new) |
| Forget P | `forgotten` | release all | `forgotten{person_id:P}` |
| Card change | — | — | `claim_changed{person_id, fields}` |

Redirects collapse on read: `resolve_person_id` follows `redirect_to` until a non-`merged`
row (cycles are impossible because a `merged` row's target was live when written; a guard
raises `PersonIdCycleError` anyway). If the end of the chain is `forgotten`, the answer is
"unknown".

**Split reclaim rule.** Let P be split and C the carved identifier rows. For each `merge_log`
event `X→P` that still stands (not undone) and has a snapshot, let `M(X)` be the anchors of
its `moved_identifiers`. The carved part reclaims X when `|anchors(C) ∩ M(X)| * 2 > |M(X)|`
and X's registry row is `merged` with `redirect_to = P`. If several X qualify, pick the
largest overlap, then the latest merge `seq`. Otherwise mint a new ID. The rest of P keeps
P's ID; the owner is never split (unchanged).

### D4. Rebuild re-anchoring

`project_identities(reset=True)` and CLI `rebuild` + re-import replay the findings and mint
provisional IDs. Before the transaction that ends the rebuild commits, `reanchor(conn)` runs:

1. Snapshot, before the reset, the open bindings `anchor → person_id` for `live` IDs, and
   each ID's owner-anchor set (anchors named by its `corrections` and `veto_pairs` rows).
2. For each rebuilt cluster K (a provisional person) and each old ID `p` bound to at least
   one of K's anchors, score `(owner_overlap, card_overlap, key_overlap)` = counts of K's
   anchors bound to `p` that are owner anchors, card anchors, key anchors.
3. Sort all `(K, p)` pairs by score descending (lexicographic on the tuple), then `p`'s
   `minted_at` ascending (older wins), then `p` ascending, then K's smallest anchor ascending.
   Walk the list greedily: assign `p` to K if neither is taken.
4. **Conflicts.**
   - Two clusters claim one `p`: the higher-ranked cluster gets it; the other takes its next
     untaken candidate, else a new ID with `person_created` and `split{from:p, into:[new],
     cause:"rebuild"}`.
   - One cluster holds anchors of several old IDs (the replay joined people that were
     separate): it keeps the winner; each other `p` whose anchors all landed in K becomes
     `merged → winner` with `merged{cause:"rebuild"}`. Such a merge is subject to the normal
     veto checks; if a veto stands between them, the replay is wrong and `reanchor` raises
     `RebuildVetoConflictError` (the rebuild transaction rolls back; same class as today's
     `same_person` count in `rebind_key_vetoes`).
   - An old `live` ID with no anchor in any cluster becomes `dormant`. It keeps its anchor
     history, is never reused, and rebinds if any of its anchors reappears in a later
     rebuild or ingest (first-come by the same ranking).
5. Rewrite the provisional IDs to the assigned IDs in every derived table
   (`persons`, `identifiers`, `name_variants`, `merge_candidates`, `identity_projection_state`,
   `persons_fts`, `directory_cards.activated_canonical_id`) in one transaction.

The pass is a pure function of (pre-reset bindings, rebuilt clusters), so the same inputs give
the same assignment (determinism test). Because owner corrections, vetoes and the owner flag
are keyed on canonical IDs that now come back, `_rebind_owner_decisions` only has to handle
clusters that received a new ID.

**Rebuild marker.** `reset_identity_projection` still appends a `merge_type='rebuild'` row:
`merge_undo` uses it to mark older snapshots as not undoable (their identifier `seq`s are
gone). The feed never shows it.

### D5. Change feed

```
change_events(seq INTEGER PK AUTOINCREMENT, event_id, kind, person_id, related_ids_json,
              fields_json, cause, recorded_at, created_at, updated_at)
feed_meta(epoch TEXT)          -- random, set at migration
```

Events are appended in the same transaction as the mutation (single writer, so commit order
equals `seq` order). `changes_since(cursor, limit=100)` (max 500):

- cursor = base64url of `{"v":1,"e":epoch,"s":seq}`; `None` means from zero.
- reads `limit + 1` rows with `seq > s`; `has_more` is whether the extra row exists.
- `next_cursor` encodes the last returned `seq` (or the input `seq` on an empty page).
- `complete_through` = `recorded_at` of the newest committed event at read time; every event
  with `recorded_at` ≤ it is at or before the end of the walk.
- malformed cursor, unknown `v`, epoch mismatch, or `s` above the high-water mark →
  `InvalidCursorError` (`code: invalid_cursor`, `user_action`: restart with no cursor).

A consumer restarting from zero and an incremental consumer converge on the same state
because the feed is append-only and later events supersede earlier ones (an `unmerged`
follows its `merged`). Unlike `merges_since`, the feed does not hide an undone merge from a
fresh consumer; it shows both, in order.

### D6. `merges_since` as a deprecated view

Unchanged output for events recorded before migration. For a rebuild performed after
migration it emits no `rebuild` entry (nothing needs discarding); merges that re-anchoring
records as `merged{cause:"rebuild"}` are emitted as ordinary `merge` entries, using the
`merge_log` rows that re-anchoring writes. `change_cursor_for_merge_seq(seq)` returns the
cursor positioned after the last feed event derived from `merge_log.seq ≤ seq`.

### D7. Migration

Idempotent, inside `create_tables`, guarded by registry emptiness:

1. `live` row per `persons` row with `is_active=1` and no tombstone; `merged` with
   `redirect_to = merged_into_canonical_id` per soft-deleted row; `forgotten` per tombstoned
   row. `minted_at = persons.created_at`.
2. Bind `key:` anchors from open `identifiers` rows and `card:` anchors from
   `apple_contact_id` rows and activated `directory_cards`.
3. Set `feed_meta.epoch`. Back-fill `merged`/`unmerged`/`split` events from standing
   `merge_log` rows with `seq` above the newest rebuild marker, in `seq` order, `cause =
   "backfill"`. IDs minted before the newest rebuild no longer exist and resolve as unknown.

## Risks

- **Rewrite cost on rebuild.** Step 5 rewrites a few thousand rows; measured on the synthetic
  benchmark, budget < 2 s for 10k people.
- **Anchor drift.** An identifier re-keyed by `renormalize_phone_identifiers` or
  `rekey_email_family_identifiers` must move its anchor in the same transaction; both
  functions get a test.
