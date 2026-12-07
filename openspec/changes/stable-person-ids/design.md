# Design: Stable person IDs and one change feed

## Context

`persons.id` is the canonical ID. It is minted with `uuid4()` in `resolution._create_person`,
stub creation, `merge.split_person` and `PeopleEngine.merge_persons_split_person`.
`storage.reset_identity_projection` deletes `persons`, `identifiers`, `name_variants`,
`merge_candidates`, `soft_match_log` and `identity_projection_state`, appends a `rebuild`
marker to `merge_log`, and commits before the replay (`engine.project_identities`, committing
in `PROJECTION_COMMIT_BATCH` chunks). The CLI `rebuild` only flushes and tells the owner to
run `sync`/`import`. IdentitySignals carry no record ID; card identity arrives as
`apple_contact_id` identifiers and `directory_cards(source, card_id)`.

## Decisions

### D1. The registry is the identity of a person

```
person_id_registry(person_id PK, status, redirect_to, contact_revision INTEGER NOT NULL
                   DEFAULT 0, minted_at, status_changed_at, cause, created_at, updated_at)
  status ∈ live | merged | dormant | forgotten
```

`persons.id` remains the projection key and equals a registry `person_id`; an insert trigger
rejects a `persons` row with no registry row. New tables of other changes (`claims`, review
decisions, owner bindings) declare `REFERENCES person_id_registry(person_id)`. `veto_pairs`
and `corrections` keep their columns; their values are registry IDs and stay valid because
rebuild no longer changes IDs. `contact_revision` lives here, not on `persons`, so a rebuild
never resets it. This column is the **only** `contact_revision`: `registry.bump_revision(conn,
person_id)` is the one writer, called in the same transaction as any claim write, merge, undo or
split, and `contact-facts-ledger`, the feed, ETags and decision tokens read it. No other table
holds a revision.

`ids.mint_person_id(now, rand)` is the only minting function: RFC 9562 v7 with the 48-bit
millisecond from the injected clock and a 12-bit counter in `rand_a` (§6.2 method 1) that
increments within the same millisecond, so IDs minted by one process are monotonic even under
a frozen test clock. A value already in the registry is regenerated.

### D2. Membership by durable source record

```
person_records(record_key, person_id, bound_at, released_at, release_reason,
               created_at, updated_at)        -- partial UNIQUE(record_key) WHERE released_at IS NULL
record_key = 'rec:<source>:<card id>'   when the signal carries apple_contact_id, or the record
                                        came from directory_cards, or a vCard/JSContact UID
           | 'obs:<finding id>'         otherwise ('identity-' || content_hash)
release_reason ∈ merged_away | split | forget | source_deleted
```

`record_key(finding)` is a pure function of the stored finding. Record keys hold no email or
phone value. Every person, including name-only and agent-claim-only people, has at least one
record (its first finding, or the owner action that created it: `rec:owner:<correction_id>`).
Membership changes only through recorded operations: ingest of a new record, merge, undo,
split, forget, whole-source deletion.

### D3. Lifecycle

| Operation | Registry | Membership | Feed |
|---|---|---|---|
| New record, new person | insert `live` | bind | `person_created` |
| Merge A→B (`execute_merge`) | A `merged`, `redirect_to=B` | move A's records to B | `merged` |
| Undo of A→B | A `live` | move the snapshot's records back | `unmerged` |
| Split of P | new ID N | move the allocated records | `person_created`, `split` |
| All of P's records deleted at source | P `dormant` | release (`source_deleted`) | `dormant` |
| A dormant ID's own record reappears | P `live` | rebind | `reactivated` |
| Forget P | P `forgotten` | release (`forget`) | `forgotten` |
| Card change | `contact_revision`+1 | — | `claim_changed` |

Reactivation needs the same `record_key`. A new record that only shares an email or phone
with a dormant ID resolves like any new record (it may match a live person, or create a new
one); it never revives the dormant ID.

Redirects collapse on read; a chain ending in `forgotten` resolves as unknown.

### D4. Split with explicit allocation

`preview_split(person_id, record_keys)` lists the records that move, the claims tied to those
records (`claims.source_record_id`) that move with them, and the **ambiguous** claims: owner or
agent claims with no source record whose value also appears on a moving record, or that were
recorded after the merge that brought any moving record. The commit must name every ambiguous
claim in `move_claims` or `keep_claims`; otherwise `SplitAllocationRequiredError` lists them.

Claims are immutable, so a split never rewrites `claims.person_id`. It appends, in one
transaction:

```
claim_allocations(allocation_id PK, claim_id, from_person_id, to_person_id, split_event_id,
                  allocated_at, created_at, updated_at)        -- LOG_APPEND, never reset
```

one row per moved claim (tied or allocated), stamped with the split's `allocated_at`; one
`merge_log` row (`merge_type = 'split'`) naming the moved records and the allocation IDs; the
record moves in `person_records` (release `split`, new open binding to N); two revision bumps;
and `person_created` then `split`. A claim's holder at time T is the `to_person_id` of its
newest allocation with `allocated_at ≤ T`, else `claims.person_id`; `registry.claim_holder`
is the one reader, used by the card, history and replay. Before `contact-facts-ledger` lands
there are no claims, so the ambiguous set is empty and only records move.

If the moving records are exactly the records a standing merge `X → P` moved (its snapshot)
and nothing has been allocated to X's records since, the split is refused with
`UseUndoError` naming the merge event: the exact reversal is `undo_merge`, which restores X.
Any other split mints a new ID. The owner is never split.

Who may commit a split, merge or undo, on which surface, is `vault-security`'s matrix.

### D5. Staged atomic rebuild

`ucontacts rebuild --yes` (and `project_identities(reset=True)`) runs as one operation:

1. Read the findings log and membership at one read snapshot (watermark `W` = max feed seq).
2. Replay every finding into staging tables (`stage_persons`, `stage_identifiers`,
   `stage_name_variants`, `stage_candidates`, `stage_projection_state`) in a staging schema
   attached to the same keyed connection. Each finding whose `record_key` has a membership
   row projects into that member's `person_id`. Findings without membership (never projected
   before) resolve normally against the staged state and mint new IDs.
3. Validate: every live registry ID has at least one staged record (else the rebuild reports
   it, never dormants it: dormancy comes only from source deletion); every standing veto and
   owner binding still holds; every owner decision recorded in `corrections` applies to its
   registry ID. Where the replayed resolver would have **joined** two members or **split** one,
   membership wins and the disagreement becomes a review candidate (`held_joins`,
   `held_splits` counts). A failure raises `RebuildValidationError` with counts; staging is
   dropped and nothing changes.
4. Publish in one `BEGIN IMMEDIATE` transaction: if the feed's max seq is still `W`, replace
   the rows of the derived tables (`persons`, `identifiers`, `name_variants`,
   `merge_candidates`, `soft_match_log`, `identity_projection_state`, `persons_fts`) from
   staging, append the `rebuild` marker to `merge_log`, and append feed events only for new
   records' `person_created`. If a write landed since `W`, abort and retry once from step 1.

WAL readers see the old projection until the publish commits. An interrupted rebuild leaves
only staging tables, dropped on the next open. Re-import from sources is not part of rebuild;
it is a normal ingest afterwards.

Owner decisions need no rebinding pass: they are keyed on registry IDs that do not change.
`rebind_key_vetoes` and `_rebind_owner_decisions` are retired once the migration has run.

### D6. Feed

```
change_events(seq INTEGER PK AUTOINCREMENT, event_id, kind, person_id, related_ids_json,
              contact_revision, fields_json, cause, recorded_at, created_at, updated_at)
feed_meta(id INTEGER PK CHECK (id = 1), epoch, cursor_key, created_at, updated_at)
```

Events are appended in the mutation's transaction (single writer: commit order = `seq`).

**Baseline.** `baseline_snapshot(kinds=None)` reads, inside one read transaction, every registry
row (`person_id`, `status`, `redirect_to`, `contact_revision`), `watermark` = max `seq`, and a
signed `cursor` minted by the codec at `s = watermark` for that filter. `ucontacts changes
baseline --out FILE [--kinds …]` writes JSONL with the watermark and cursor on the first line.
There is no unsigned entry point: a consumer resumes only from a codec-minted cursor.

**Cursor codec** (`feed_cursor.encode/decode`, one module, used by engine, CLI and MCP):
base64url of `{"v":1,"e":epoch,"s":seq,"u":upper,"f":filter_hash}` plus an HMAC-SHA256 tag
under `feed_meta.cursor_key`. `changes_since(cursor=None, limit=100, kinds=None)`:

- no cursor → `s = 0` (a fresh consumer should take a baseline instead); a baseline's cursor
  starts after its watermark;
- the first page of a walk captures `u = max(seq)`; later pages keep `u`;
- returns **eligible** events (`s < seq ≤ u`, matching `kinds`), up to `limit` (max 500);
- `has_more` is true only if at least one eligible event with `seq ≤ u` lies after the last
  returned one (one indexed `EXISTS` query), so a filtered walk never reports more with nothing
  left;
- the boundary `b` is the `seq` of the last returned event, or `u` when `has_more` is false
  (every eligible event through `u` was delivered); `complete_through = b` and `next_cursor`
  signs `b`;
- a surface that returns fewer events than the engine page (the MCP response budget) must call
  `page.truncate(n)`, which recomputes `b`, `complete_through`, `next_cursor` and
  `has_more = true` from the events actually kept. The codec is the only cursor minter and
  `FeedPage` has no setter for the cursor, so a cursor past the delivered set cannot be built;
- when `has_more` is false the next call starts a new walk with a new `u`;
- `cause` ∈ `ingest | owner | agent | review | agent_delegated | undo | split | forget |
  source_deleted`; `agent` marks an ordinary agent write (`observe` family claims) that
  changed a card;
- bad tag, unknown `v`, wrong epoch, filter mismatch, or `s` above the high-water mark →
  `InvalidCursorError` (`invalid_cursor`): restart from a baseline.

The epoch changes only when the feed is reset (restore from a backup taken before later
events, or a migration that cannot continue the sequence).

### D7. `merges_since`

Deprecated: each call emits `DeprecationWarning` naming `baseline_snapshot` and
`changes_since`. Output is unchanged for events recorded before migration. For rebuilds after
migration it returns no `rebuild` entry, since IDs did not change. Removed in 1.0.0.

### D8. Migration

Idempotent, in `create_tables`, guarded by an empty registry, in one transaction:

1. Registry rows: `live` for active untombstoned `persons`, `merged` (redirect) for
   soft-deleted rows, `forgotten` for tombstoned rows; `minted_at = persons.created_at`.
2. Membership: for each finding with a `identity_projection_state.canonical_id`, bind its
   `record_key` to that ID's end of redirect chain; bind activated `directory_cards`.
   A record key projected into two live IDs is bound to neither and listed as `held` for
   owner review (counts only in the log).
3. `feed_meta` with new epoch and cursor key. No events are back-filled; consumers take a
   baseline.

IDs minted before the newest rebuild marker no longer exist and resolve as unknown.

### D9. Table categories and reset behaviour

Every table below has `created_at` and `updated_at` and a `PeopleDB.TABLE_CATEGORIES` entry
checked by `assert_table_categories`. "Kept" means `reset_identity_projection()` and the
staged rebuild never touch it; its contents come back only from a backup.

| Table | Category | On reset / rebuild |
|---|---|---|
| `person_id_registry` | `STATE_META` | kept; rows are never deleted |
| `person_records` | `STATE_META` | kept; rows only gain `released_at` |
| `claim_allocations` | `LOG_APPEND` | kept |
| `change_events` | `LOG_APPEND` | kept; rebuild appends only `person_created` |
| `feed_meta` | `STATE_META` | kept; epoch changes only on feed reset (D6) |
| `stage_*` (staging schema) | `DERIVED` | created per rebuild, dropped at publish or next open |

Forget's erasure of rows in these tables (e.g. a forgotten person's `person_records` keys) is
`vault-security`'s cascade; this change only fixes their categories.

## Review responses

- **agy 14 / agy 8 (forgotten events let a reader enumerate forgotten IDs).** Kept, with the
  promise scoped. The roadmap lists `forgotten` as a feed event, and downstream stores need it
  to erase their own rows. The privacy promise covers **lookup only**: `resolve_person_id`,
  `contacts_resolve` and `contacts_get` answer a forgotten ID exactly like a never-issued one.
  The feed (`forgotten` event) and the baseline (a row with `status: forgotten`) do carry the
  opaque retired ID, with no name, value, revision history or reason. Readers of the feed are
  the `read` family, already trusted with every live ID.
- **New 7 (two revision owners; split mutates immutable claims).** Fixed: D1 makes the registry
  column the only revision; D4 appends timestamped `claim_allocations` rows.
- **16 (feed can stall or skip).** Fixed in D6: signed baseline cursor, `has_more` over
  eligible events, the cursor signs the delivered boundary (with `truncate`), `agent` cause.
- **agy 20 (table categories).** Fixed: D9 lists category and reset behaviour for every table.
- **Codex 7 (every merge from a rebuild must go through `execute_merge`).** Satisfied by
  construction: a rebuild never merges; a join the replay proposes becomes a review candidate.
- **Codex 19 / agy 14 (timestamp `complete_through`).** Adopted: it is a sequence.
