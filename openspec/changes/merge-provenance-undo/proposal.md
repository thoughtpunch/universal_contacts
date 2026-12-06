# Proposal: Unified Merge Provenance and Undo (`merge-provenance-undo`)

## Prior Art

### Reused from this repository
- **`merge_log` (`storage.py`)**: Already the append-only merge ledger (`seq`, `merged_from_canonical_id`, `merged_into_canonical_id`, `reason`, `merged_at`, `merge_type`, `confidence`, `source_identifiers_snapshot`), consumed downstream via `merges_since(min_seq)` and `get_merge_history_for_canonical()`.
- **`persons` soft-delete columns (`storage.py`)**: `is_active`, `merged_into_canonical_id`, and `merged_at` already exist and are used by `PeopleEngine.merge_persons` and `storage.soft_delete_person`.
- **`corrections` (`storage.py`)**: Append-only audit log for owner mutations (`merge`, `split`, `owner_fact`, etc.).
- **`veto_pairs` + `merge_veto` (`storage.py`)**: Dual canonical-ID and source-contact-ID veto ledgers (`record_person_veto`, `carry_person_vetoes`, `person_pair_blocked`) that already survive re-ingest.
- **Two-step state-bound confirmation token (`same_person.py`)**: `preview_merge` -> SHA-256 token over canonicalized state -> `confirm_merge` with `hmac.compare_digest`, giving CLI and MCP clients human-in-the-loop safety without custom client support.
- **`split_person` / `merge_persons_split_person` (`engine.py`, `merge.py`)**: Retained for ad-hoc partial splits (carving selected identifiers off a person, or separating pre-snapshot legacy merges).
- **Additive schema helpers (`schemas/db.py`, `schemas/timestamps.py`)**: `BaseDB.add_column_if_missing` and `iso_utc`.

### Reused library and ecosystem patterns (no new dependencies)
- **Non-destructive entity redirects (`nomenklatura`, MIT — cited in `README.md`)**: Keep absorbed entities as soft-deleted redirect rows (`merged_into_canonical_id`) rather than hard-deleting them, preserving referential integrity and reversal fidelity.
- **Append-only compensating events + typed snapshot (`pydantic>=2.7`, stdlib `sqlite3`/`hashlib`/`hmac`)**: Model undo as a compensating event (`merge_type = 'undo'`, `undoes_seq = <orig_seq>`) rather than mutating or deleting history, backed by a versioned Pydantic JSON snapshot stored on the original merge event.

### What is new and why
1. **One transactional soft-delete merge primitive** shared by all four merge paths (`same_person`/direct merge, `accept_merge`, automatic hard-key `merge_ops.merge_persons`, and `_apply_owner_projection`). Today two paths hard-delete (`DELETE FROM persons`, cascading `name_variants`), one skips `merge_log` and vetoes entirely, and `source_identifiers_snapshot` stores only `apple_contact_id`s—making exact undo impossible for email, phone, CSV, JSON, or MCP merges.
2. **Additive provenance + snapshot columns on `merge_log`** capturing trigger source, confirmation token, and a complete `MergeSnapshot` sufficient to reverse any merge losslessly.
3. **Exact `preview_undo` / `undo_merge` workflow** with fail-closed conflict checks, automatic post-undo vetoing, and provenance surfaced in `get_person`, CLI, and MCP.

---

## Scope and Non-Goals

- **In scope**: Recording complete provenance on every merge path; exact transactional undo of a recorded merge; conflict detection; surfacing merge provenance and undo in Engine, CLI, and MCP.
- **Out of scope**: Arbitrary history rewriting, multi-step auto-cascading chain undos, CRM fields, or UI work.

---

## Design

### 1. Unified Merge Provenance Event (All 4 Merge Paths)

Every merge path routes through one internal helper `merge.execute_merge(conn, ...)` inside a `BEGIN IMMEDIATE` transaction:

| Path | `merge_type` | `source` | `confirmation_token` |
|---|---|---|---|
| `same_person.confirm_merge` / `engine.merge_persons` | `owner_correction` | `cli` \| `mcp` \| `import:<label>` \| caller | token (if via `same_person`), else `NULL` |
| `accept_merge` (review candidate) | `soft` | `cli` \| `mcp` \| `auto` (`deep_dive`) | token (once candidate accept adopts preview), else `NULL` |
| `merge_ops.merge_persons` (hard-key co-occurrence) | `hard` | `import:<label>` \| `auto` | `NULL` |
| `_apply_owner_projection` (self-signal fold) | `owner_fold` | `import:<label>` \| `auto` | `NULL` |

Multi-way hard-key merges (`[A, B, C]` -> `A`) execute sequentially in deterministic `created_at ASC, rowid ASC` order, recording one pairwise `(absorbed -> survivor)` event per absorbed person.

**Rules enforced in `execute_merge`:**
1. Validate both persons are live (`storage.is_live_person`), distinct, `absorbed != owner`, and not blocked by `storage.person_pair_blocked` (unless an explicit owner override is passed; see §2).
2. Capture `MergeSnapshot` (`snapshot_version = 1`, strict Pydantic model serialized with `model_dump_json()`) *before* mutating any table:
   - `absorbed_person`: `{canonical_id, preferred_name, entity_kind, entity_kind_source, birth_year, created_at, updated_at, entity_kind_assertion}`
   - `absorbed_name_variants`: exact pre-merge rows `[{variant, source, observed_count, created_at, updated_at}]`
   - `carried_name_variant_deltas`: `[{variant, delta}]` — exact `observed_count` increments applied to `survivor` by `carry_name_variants` (deduplicated so `preferred_name` already in `name_variants` is not double-counted, and opaque handle names are excluded)
   - `moved_identifiers`: every `identifiers` row moving from `absorbed` to `survivor` (`[{seq, identifier_type, value, normalized_value, source, observed_at, created_at, updated_at, ingested_at, valid_from, valid_until}]`)
   - `carried_vetoes`: only `veto_pairs` newly inserted onto `survivor` from `absorbed` (`[{other_canonical_id, reason, vetoed_at}]`), excluding vetoes `survivor` already held
   - `absorbed_owner_fact_ids`: `correction_id`s of `owner_fact` rows referencing `absorbed` (retained in `corrections` untouched; lineage is controlled by active `merge_log` edges)
   - `affected_candidates`: every `merge_candidates` row transitioned during this merge (`[{candidate_id, previous_status, new_status}]`), covering both the pair's own candidate and superseded third-party candidates
   - `survivor_pre_merge`: `{canonical_id, preferred_name, updated_at}`
3. **Soft-delete only**: Call `storage.soft_delete_person(conn, absorbed, survivor, now)` on *all* four paths—remove `storage.delete_person` from `merge.py` so `persons`, `name_variants`, and FK provenance are never destroyed.
4. Repoint `identifiers` by exact `seq` (`UPDATE identifiers SET canonical_id = ? WHERE seq = ?`), repoint `identity_projection_state`, update `persons_fts` for both persons, update `directory_cards.activated_canonical_id` where pointing to `absorbed`, and append one `merge_log` row (with `event_id = uuid4()`, `source`, `confirmation_token`, `snapshot_version = 1`, `pre_merge_snapshot_json`, plus existing `source_identifiers_snapshot` kept populated for backward compatibility).
5. Stamp all timestamps via `schemas.timestamps.iso_utc(now)` (injected clock only).

**Lineage and `merges_since` compatibility:**
- `_NAME_KEYS_CTE` and `read_owner_facts` (`storage.py`) traverse `merge_log` edges where `COALESCE(m.merge_type, '') NOT IN ('split', 'undo') AND NOT EXISTS (SELECT 1 FROM merge_log u WHERE u.undoes_seq = m.seq)`. Undoing a merge immediately detaches `absorbed`'s owner facts and aliases from `survivor` back to `absorbed` without editing `corrections` or `merge_log`.
- `merges_since(min_seq)` is a typed feed (`event`: `merge`, `undo`, `rebuild`). A standing merge is `{seq, event, merged_from, merged_into}`. An undo is `{seq, event, undoes_seq, restored, survivor}` (no `merged_from`/`merged_into`, so it cannot be misread as a forward merge) and is sent only to a consumer that already read the merge it reverses; a consumer that has not is shown neither, so incremental and from-zero consumers converge.

---

### 2. Undo Semantics (`preview_undo` and `undo_merge`)

Both `preview_undo(event_id)` and `undo_merge(event_id, confirmation_token, *, source, reason)` share one read/check helper; `undo_merge` runs the check, token comparison, and write inside a **single `BEGIN IMMEDIATE` transaction** (no TOCTOU gap).

**Token binding:**
`confirmation_token = sha256(canonical_json({shown, event_id, survivor_id, absorbed_id, survivor name and updated_at, every moved row and every row the survivor holds (holder, type, value, normalized key, tenure), carried name counts, vetoes to remove, the pair's standing veto, reopening candidates, statuses of every candidate naming either person}))[:16]`, where `shown` is the preview exactly as returned to the caller. It is checked via `hmac.compare_digest` against a plan recomputed under the write lock. `preview_undo` reads inside one read transaction. Any change to what the preview showed, or to state the undo reads or rewrites, invalidates the token and raises `MergeConfirmationError`.

**Transactional execution of `undo_merge`:**
1. Re-run conflict checks (see §3); verify `confirmation_token`.
2. **Restore `absorbed` person**: `UPDATE persons SET is_active = 1, merged_into_canonical_id = NULL, merged_at = NULL, preferred_name = ?, entity_kind = ?, entity_kind_source = ?, updated_at = ? WHERE id = ?`, and restore `entity_kind_assertions` if snapshotted.
3. **Move back exact identifiers**: For each item in `moved_identifiers`, `UPDATE identifiers SET canonical_id = ?, updated_at = ? WHERE seq = ? AND canonical_id = ?` (assert `rowcount == 1`). Original `valid_from`, `valid_until`, `source`, `observed_at`, `created_at`, and `ingested_at` stay intact. Any identifiers added to `survivor` *after* the merge have different `seq`s and remain untouched on `survivor`.
4. **Restore names**: Restore `absorbed`'s snapshotted `name_variants`; on `survivor`, subtract only `carried_name_variant_deltas` (deleting a row only if `observed_count <= 0`), leaving `survivor`'s own variants and later edits untouched.
5. **Restore vetoes and record post-undo veto**:
   - Delete only the carried-over `veto_pairs` in `snap.carried_vetoes` from `survivor` (`absorbed`'s own pre-merge vetoes were never deleted and remain active).
   - Call `storage.record_person_veto(conn, survivor_id, absorbed_id, f"Undo of merge {event_id}: {reason}", now)` to insert both `veto_pairs` and `merge_veto` cross-pairs of current `apple_contact_id`s. This guarantees re-importing the same source will NOT auto-re-merge the pair (Invariant 4).
6. **Repair `merge_candidates`**:
   - For each candidate in `affected_candidates` with `new_status == 'superseded'` and `previous_status in ('pending', 'asked')`: if its current status is still `'superseded'` and its other canonical is live and not vetoed against `absorbed`, restore `status = previous_status`.
   - The `{survivor, absorbed}` pair's own candidate becomes `'vetoed'` via `record_person_veto`.
7. **Repair derived indexes**: Refresh `persons_fts` for both `survivor` and `absorbed`, invalidate `identity_projection_state` for both canonicals, and repoint any `directory_cards` matching `absorbed`'s restored `apple_contact_id`s back to `absorbed`.
8. **Append provenance events** (strictly append-only):
   - Insert a `merge_log` row with `event_id = uuid4()`, `merged_from_canonical_id = survivor_id`, `merged_into_canonical_id = absorbed_id`, `merge_type = 'undo'`, `undoes_seq = target.seq`, `source = source`, `confirmation_token = confirmation_token`, `reason = reason`, `merged_at = now`.
   - Insert a `corrections` row with `correction_type = 'undo_merge'`, `entity_canonical_id = survivor_id`, `entity_b_canonical_id = absorbed_id`, `old_value = target.event_id`, `new_value = undo_event_id`, `reason = reason`, `source = source`, `applied_at = now`.

**Re-doing a merge after undo:**
Because undo records a veto, automatic imports and normal `propose_merge` refuse to re-merge `{survivor, absorbed}`. To intentionally re-merge later, the owner passes explicit `override_veto=True` to `preview_merge` (CLI `--override-veto`; MCP `propose_merge(..., override_veto=True)`), which surfaces the prior undo/veto reason in the preview, binds the override into the confirmation token, appends a `veto_override` correction row, and records a brand-new undoable `merge_log` event (`seq = M2`).

---

### 3. Conflict Rules (Fail-Closed, Strict LIFO on Chains)

**Policy choice: Fail closed with a typed `UndoConflictError(MergeError)`—never auto-cascade chains and never silently partial-undo.**

**Justification:**
- Auto-cascading a chain (`B -> A` then `A -> C`) would undo `A -> C` without the human ever reviewing or confirming `A -> C`'s identifiers and post-merge state, violating human-in-the-loop.
- Silent partial undo (skipping a removed or transferred identifier) would either lose data invisibly or resurrect an owner-removed identifier (violating Invariant 5). Failing closed tells the caller *exactly* what blocked undo and which prior undo or manual `split` to run.

**Exact conflict conditions** (checked identically in `preview_undo` and inside `undo_merge`'s `BEGIN IMMEDIATE` transaction):

| Condition | Typed conflict code | Behavior & remediation (`details.user_action`) |
|---|---|---|
| Unknown `event_id` | `MergeEventNotFoundError` | Fail closed; list merges via `list_merges` / `history`. |
| Target row is `split` or `undo` | `UndoConflictError` (`not_a_merge`) | Fail closed; only merge events can be undone. |
| Already undone (`EXISTS undoes_seq = target.seq`) | `UndoConflictError` (`already_undone`) | Fail closed; include `undone_by_event_id`. |
| Legacy row (`pre_merge_snapshot_json IS NULL`) | `UndoConflictError` (`no_snapshot`) | Fail closed; direct caller to `split --identifier-rows`. |
| Survivor was merged away later (`is_active = 0`, `merged_into_canonical_id IS NOT NULL`) | `UndoConflictError` (`survivor_merged_later`) | Fail closed; include `blocking_event_id` of the downstream merge; tell caller to undo that event first (LIFO). |
| Survivor is forgotten or demoted | `UndoConflictError` (`survivor_not_live`) | Fail closed; unforget or revive survivor before undoing. |
| Absorbed person is already live | `UndoConflictError` (`absorbed_already_live`) | Fail closed; DB inconsistency. |
| Any moved identifier `seq` was deleted (`remove_identifier` / retraction) | `UndoConflictError` (`identifier_removed`) | Fail closed; list affected identifier(s) and suggest `split --identifier-rows` if partial separation is wanted. |
| Any moved identifier `seq` now belongs to a third person (later `split` or transfer) | `UndoConflictError` (`identifier_reassigned`) | Fail closed; list `seq` and current holder. |
| Any moved identifier `seq` had `valid_from` or `valid_until` changed (later release/transfer) | `UndoConflictError` (`identifier_tenure_changed`) | Fail closed; list `seq` and interval change. |

**Non-conflicts (explicitly allowed):**
- Later additions to `survivor` (new identifiers, new notes, new `preferred_name` rename, new owner facts on `survivor`).
- An independent later merge `C -> survivor` (`M2` into the *same* live survivor) whose moved `seq`s do not touch `M1`'s moved `seq`s—both events are cleanly independent and `M1` can be undone without disturbing `C`'s identifiers on `survivor`.

---

### 4. Surfaces

#### Engine (`PeopleEngine`)
- `list_merges(reference: str | None = None, *, limit: int = 20) -> list[dict[str, Any]]`
- `get_person_merge_provenance(canonical_id: str) -> list[dict[str, Any]]`
- `preview_undo(merge_event_id: str) -> dict[str, Any]`
- `undo_merge(merge_event_id: str, confirmation_token: str, *, source: str, reason: str = "Owner undid merge") -> dict[str, Any]`

All MCP and CLI front ends call these public engine methods—never `engine._conn_or_raise()` directly.

#### MCP (`mcp_server.py`)
- **`list_merges(reference: str | None = None, limit: int = 20)`** (`_READ`): Lists recent merges across the store or for one resolved person (active + absorbed lineage), returning `event_id`, `merge_type`, `source`, `reason`, `merged_at`, `survivor`, `absorbed`, `identifiers_moved_count`, `undone_by_event_id`, `can_undo`.
- **`preview_undo(merge_event_id: str)`** (`_READ`): Returns `{blocked, conflicts, event_id, survivor, restore_person, identifiers_returning, survivor_identifiers_remaining, candidates_reopening, veto_will_be_recorded, summary, confirmation_token}`.
- **`undo_merge(merge_event_id: str, confirmation_token: str, reason: str = "Owner undid merge")`** (`_DESTRUCTIVE`): Executes the undo and returns `{undo_event_id, restored_canonical_id, survivor_canonical_id, identifiers_restored, candidates_reopened, veto_recorded}`.
- **`get_person(reference: str)`** (`_READ`): Adds `"merge_provenance"` to its response payload:
  ```json
  {
    "person": { ... },
    "owner_facts": [ ... ],
    "merge_provenance": [
      {
        "event_id": "3f2a...",
        "direction": "absorbed",
        "other_canonical_id": "9c1b...",
        "other_name": "Tovias Brindle",
        "merged_at": "2026-01-15T12:00:00.000000+00:00",
        "source": "mcp",
        "merge_type": "owner_correction",
        "reason": "Owner confirmed these are the same person",
        "undone": false,
        "can_undo": true,
        "summary": "Merged from 'Tovias Brindle' on 2026-01-15 via mcp (Owner confirmed these are the same person)"
      }
    ]
  }
  ```
- **Error surface**: Format `UniversalContactsError` into MCP `ToolError` including `code`, `message`, and `details` (so `UndoConflictError.details["blocking_event_id"]` and `conflicts` reach the agent intact).

#### CLI (`cli.py`)
- `universal-contacts merges [--person REF] [--limit 20] [--json]`: Lists merge events with `event_id`, date, `source`, `merge_type`, `absorbed -> survivor`, status (`active`/`undone`).
- `universal-contacts history <REF> [--json]`: Resolves via `engine.require_person_id` and displays `event_id`, `source`, `reason`, `identifiers_moved`, and `[undone]`/`[undoable]`.
- `universal-contacts show <REF>` / `whois <REF>`: Adds a `Merge provenance:` section (and `"merge_provenance"` in `--json`) using the same summary strings as MCP `get_person`.
- `universal-contacts undo-merge <EVENT_ID> [--reason TEXT] [--yes] [--json]`: Calls `preview_undo`, prints summary/returning identifiers, prompts `Undo this merge? [y/N]` unless `--yes`, then calls `undo_merge(..., source="cli")`.

---

### 5. Schema (Additive-Only Migration on `merge_log`)

No new table is needed. Existing `merge_log` is extended idempotently in `storage.create_tables()` via `BaseDB.add_column_if_missing`:

```sql
-- Additive columns on existing merge_log table (all nullable for legacy DB compatibility)
ALTER TABLE merge_log ADD COLUMN event_id TEXT;
ALTER TABLE merge_log ADD COLUMN source TEXT;
ALTER TABLE merge_log ADD COLUMN confirmation_token TEXT;
ALTER TABLE merge_log ADD COLUMN snapshot_version INTEGER;
ALTER TABLE merge_log ADD COLUMN pre_merge_snapshot_json TEXT;
ALTER TABLE merge_log ADD COLUMN undoes_seq INTEGER REFERENCES merge_log(seq);

-- Backfill deterministic event_id on pre-existing rows (idempotent)
UPDATE merge_log SET event_id = 'legacy-' || seq WHERE event_id IS NULL;

-- Enforcement and lookup indexes
CREATE UNIQUE INDEX IF NOT EXISTS idx_merge_log_event_id
    ON merge_log(event_id) WHERE event_id IS NOT NULL;

CREATE UNIQUE INDEX IF NOT EXISTS idx_merge_log_undoes_seq
    ON merge_log(undoes_seq) WHERE undoes_seq IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_merge_log_into
    ON merge_log(merged_into_canonical_id);

CREATE INDEX IF NOT EXISTS idx_merge_log_from
    ON merge_log(merged_from_canonical_id);
```

- `idx_merge_log_undoes_seq` enforces at the SQLite layer that no merge event can be undone twice, even under concurrent writers.
- `merge_log` remains `TableCategory.LOG_APPEND` and strictly append-only (no `UPDATE`/`DELETE` on merge events after insert; legacy `event_id` backfill runs once during migration).
- `reset_identity_projection` must NOT delete from `merge_log` (preserving Invariant 3); it appends a `rebuild` marker event instead.

---

## Open question for the owner

`reset_identity_projection()` (projection rebuild) deletes `merge_log` today and the current
`universal-schema` spec says so. Once `merge_log` carries undo snapshots it becomes provenance, so
this change keeps it through a reset (AGENTS.md invariant 3). The rebuild then has to reconcile
replayed merges with retained events. Decide before apply: keep all events, or keep only owner
merges and undos and re-derive automatic ones.

**Implemented (keep all events; hardening after review):** neither a projection reset nor the CLI
`rebuild` deletes anything from `merge_log`, `merge_veto`, `veto_pairs` or `corrections`. A reset
appends one `rebuild` marker event. Every event before the newest marker names canonical IDs from
before the rebuild (the replay mints new ones), so it is history: listed with
`superseded_by_rebuild`, and `preview_undo` reports it as blocked (`superseded_by_rebuild`).
Merges the replay re-derives are appended after the marker as new events. Replaying owner merges
onto rebuilt records is not part of this change.

## Test plan
1. **Unified provenance across all 4 merge paths**: Execute (a) `same_person.confirm_merge`, (b) `accept_merge`, (c) automatic hard-key merge via `assert_identities`, and (d) `_apply_owner_projection` fold; verify each soft-deletes the absorbed row (no hard delete), records `event_id`, `source`, `reason`, `confirmation_token`, `snapshot_version=1`, and a valid `MergeSnapshot`.
2. **Exact undo round-trip**: Merge two people with emails, phones, `apple_contact_id`, time-sliced closed tenure, `name_variants`, `entity_kind`, owner facts, pre-existing vetoes, and a third-party pending candidate; run `preview_undo` -> `undo_merge`; verify absorbed person is restored identically, moved `identifiers.seq` rows return with unchanged `valid_from`/`valid_until`, survivor's variant deltas subtract cleanly, only carried vetoes are removed, third-party candidate reopens, owner facts return to absorbed, `persons_fts` passes `health(check_fts=True)` with zero missing/surplus/stale, and both `merge_log(merge_type='undo', undoes_seq=...)` and `corrections(correction_type='undo_merge')` are appended.
3. **Determinism**: Run identical ingest -> merge -> `preview_undo` -> `undo_merge` twice on fresh DBs with the same injected `now`; assert identical preview payloads, identical confirmation tokens, and structurally identical final DB state.
4. **Undo after later survivor edits**: After merging `B -> A`, add a new email to `A` and rename `A`; run `undo_merge`; verify `B` gets only its original identifiers/name back while `A` retains its post-merge email and new name.
5. **Conflict rules (fail-closed)**:
   - Remove a moved identifier (`remove_identifier`) -> `preview_undo` returns `blocked` (`identifier_removed`) and `confirmation_token=None`; `undo_merge` raises `UndoConflictError`.
   - Split or transfer/release a moved identifier -> `UndoConflictError` (`identifier_reassigned` / `identifier_tenure_changed`).
   - Undo same `event_id` twice -> `UndoConflictError` (`already_undone`) and DB unique index `idx_merge_log_undoes_seq` rejects duplicate undo rows.
   - Legacy `merge_log` row with `pre_merge_snapshot_json = NULL` -> `UndoConflictError` (`no_snapshot`).
   - Mutate survivor between `preview_undo` and `undo_merge` (or pass wrong token) -> `MergeConfirmationError`, zero writes.
6. **Chain merges (LIFO)**: Merge `B -> A` (`M1`), then `A -> C` (`M2`); verify `preview_undo(M1)` and `undo_merge(M1)` fail closed with `UndoConflictError(survivor_merged_later)` naming `M2`; undo `M2` then undo `M1`; verify `A`, `B`, `C` are all live with exact original identifiers and clean FTS. Also verify independent merges `B -> A` (`M1`) and `D -> A` (`M2`) allow undoing `M1` without undoing `M2`.
7. **Undo of an auto merge + re-import does not re-merge**: Import a file/signal that auto-merges `B -> A` on shared hard key; undo that auto merge; re-import the exact same file/signal; verify `A` and `B` remain separate (veto holds) and `identity_projection_state` does not serve stale cached merge results. Then verify explicit `preview_merge(..., override_veto=True)` -> `confirm_merge` re-merges them as a new undoable event `M2`.
8. **Additive migration on legacy DB**: Open a pre-migration SQLite DB with legacy `merge_log` rows; run `initialize()`; verify legacy rows get `legacy-<seq>` event IDs, remain readable via `history`/`list_merges`/`get_person`, and fail closed on `preview_undo` without breaking existing queries or `merges_since`.
9. **MCP and CLI surfaces**: Exercise `get_person` (`merge_provenance`), `list_merges`, `preview_undo`, and `undo_merge` over FastMCP in-memory session (including `UndoConflictError` details propagation), and Click `CliRunner` for `merges`, `history`, `show`, and `undo-merge` (interactive `n`/`y` and `--yes --json`).

_Design drafted by agy (Antigravity) on 2026-12-06 at the owner's request: "merging needs provenance, undo"._
