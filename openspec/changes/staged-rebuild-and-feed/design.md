# Design: Staged rebuild and change feed

## Context

After rows 1a and 2c: IDs live in `person_id_registry`, records in `person_records`, the
rebuild replays by membership but still resets and commits before the replay; every store opens
through `connect_store` under the maintenance lock; forget has record and key
tombstones and one block function. `merges_since(min_seq)` reads `merge_log`.

## Decisions

### D1. Staged atomic rebuild

`ucontacts rebuild --yes` (and `project_identities(reset=True)`) runs as one operation:

1. Read the findings log and membership at one read snapshot (watermark `W` = max feed seq).
2. Attach `people.db.staging` to the store connection through `connect_store` (1a; the same key
   if the optional row 6 has encrypted the home) and replay every
   finding into `stage_persons`, `stage_identifiers`, `stage_name_variants`, `stage_candidates`,
   `stage_projection_state`. Each bound record projects into its member's `person_id` (1a); the
   2c block function runs on every finding, so tombstoned records stay suppressed; unbound
   findings resolve against the staged state and mint new IDs.
3. Validate: every live registry ID has a staged record (else reported, never dormanted); no
   forgotten ID is staged; every standing veto, owner binding and owner correction applies to its
   registry ID. Held joins and splits (1a) are counted. A failure raises
   `RebuildValidationError` with counts; staging is dropped and nothing changes.
4. Publish in one `BEGIN IMMEDIATE` transaction: if the feed's max seq is still `W`, replace the
   rows of the derived tables (`persons`, `identifiers`, `name_variants`, `merge_candidates`,
   `soft_match_log`, `identity_projection_state`, `persons_fts`) from staging, append the
   `rebuild` marker to `merge_log`, and append `person_created` only for new people. If a write
   landed since `W`, abort and retry once from step 1; a second conflict fails typed.

WAL readers see the old projection until the publish commits. An interrupted rebuild leaves only
the staging file, deleted on the next open under the maintenance lock. Re-import from sources is
not part of rebuild; it is a normal ingest afterwards.

### D2. Feed tables

```
change_events(seq INTEGER PK AUTOINCREMENT, event_id, kind, person_id, related_ids_json,
              contact_revision, fields_json, cause, recorded_at, created_at, updated_at)
feed_meta(id INTEGER PK CHECK (id = 1), epoch, cursor_key, created_at, updated_at)
```

Events are appended in the mutation's transaction (single writer: commit order = `seq`). They
hold IDs, field names, revisions, causes and timestamps only.

| Operation (row 1a / 2c) | Events |
|---|---|
| new person | `person_created` |
| merge A→B | `merged {A, [B]}` |
| undo | `unmerged {A, [B]}` |
| split P→N | `person_created {N}`, `split {P, [N]}` |
| explicit bind | `reactivated` if the target was dormant, else `claim_changed` with `fields: ["records"]` |
| source deletion / return | `dormant` / `reactivated` |
| forget (2c, in its erase transaction) | `forgotten {F}` |

`cause` ∈ `ingest | owner | agent | review | agent_delegated | undo | split | forget |
source_deleted`.

### D3. Baseline

`baseline_snapshot(kinds=None)` reads, inside one read transaction, every registry row
(`person_id`, `status`, `redirect_to`, `contact_revision`), `watermark` = max `seq`, and a cursor
minted by the codec at `s = watermark` for that filter. `ucontacts changes baseline --out FILE
[--kinds …]` writes JSONL with watermark and cursor on the first line. There is no unsigned entry
point.

### D4. Cursor codec

`feed_cursor.encode/decode` (one module, used by engine, CLI and MCP): base64url of
`{"v":1,"e":epoch,"s":seq,"u":upper,"f":filter_hash}` plus an HMAC-SHA256 tag under
`feed_meta.cursor_key`. `changes_since(cursor=None, limit=100, kinds=None)`:

- no cursor → `s = 0` (a fresh consumer should take a baseline instead);
- the first page of a walk captures `u = max(seq)`; later pages keep `u`;
- returns eligible events (`s < seq ≤ u`, matching `kinds`), up to `limit` (max 500);
- `has_more` is true only if an eligible event with `seq ≤ u` lies after the last returned one
  (one indexed `EXISTS`);
- boundary `b` = last returned `seq`, or `u` when `has_more` is false; `complete_through = b`
  and `next_cursor` signs `b`;
- a surface that returns fewer events than the engine page calls `page.truncate(n)`, which
  recomputes `b`, `complete_through`, `next_cursor` and `has_more = true`; `FeedPage` has no
  cursor setter, so a cursor past the delivered set cannot be built;
- bad tag, unknown `v`, wrong epoch, filter mismatch, or `s` above the high-water mark →
  `InvalidCursorError` (`invalid_cursor`): restart from a baseline.

### D5. Epoch

The epoch changes only when the feed is reset. `feed.reset_epoch(conn)` rotates `epoch` and
`cursor_key`; the caller holds the exclusive maintenance lock. A migration that cannot continue the
sequence calls it, and any later operation that replaces the store file must call it (row 6's
`vault restore` does). The migration step that adds these tables creates
`feed_meta` with a new epoch and back-fills no events; consumers take a baseline.

### D6. `merges_since`

Deprecated: each call emits `DeprecationWarning` naming `baseline_snapshot` and `changes_since`.
Output is unchanged for events recorded before migration; a rebuild after migration adds no
`rebuild` entry, since IDs did not change. Removed in 1.0.0.

### D7. Table categories

| Table | Category | On reset / rebuild |
|---|---|---|
| `change_events` | `LOG_APPEND` | kept; rebuild appends only `person_created` |
| `feed_meta` | `STATE_META` | kept; epoch changes only on feed reset |
| `stage_*` (staging file) | `DERIVED` | created per rebuild, dropped at publish or next open |

## Review responses (condensed)

- **agy 14 / agy 8 (forgotten events enumerate forgotten IDs).** Kept, scoped: lookup answers a
  forgotten ID like a never-issued one (1a); the feed and baseline carry only the opaque ID with
  no name, value, revision history or reason. Downstream stores need the event to erase their
  own rows; feed readers are the `read` family, already trusted with every live ID.
- **16 (feed can stall or skip).** D4: signed baseline cursor, `has_more` over eligible events,
  the cursor signs the delivered boundary, `truncate`, `agent` cause.
- **Codex 19 / agy 14 (timestamp `complete_through`).** Adopted: a sequence.
- **Order review (Codex P1-6, agy 3).** Staged rebuild runs on 1a's store connection; it lands
  after 2c so replay honours tombstones and forget emits its event.
- **Owner decision 2026-12-07 (no vault).** No dependency on encryption (now the optional row 6,
  which lands later and calls `feed.reset_epoch` on restore); the `ON_RESTORE` hook is gone.
  Export `uid` moved to `trusted-sources-and-exports` (4a).
