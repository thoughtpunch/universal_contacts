## 1. Preconditions
- [ ] 1.1 `merge-provenance-undo` and the other close-out changes are archived and synced first; rebase the deltas here on the synced specs, keeping every scenario name
- [ ] 1.2 Owner answers the two open questions in proposal.md

## 2. Registry, membership, feed tables
- [ ] 2.1 Failing tests for the DDL: registry checks, `persons` insert trigger, `person_records` partial unique index, `change_events` kinds, single-row `feed_meta`, `claim_allocations`, `created_at`/`updated_at`, the D9 `TABLE_CATEGORIES` entries and reset behaviour for every new table
- [ ] 2.2 Add the tables; `record_key(finding)`; migration (seed registry, bind membership, hold double-projected keys, new epoch and cursor key) with idempotency and populated-store tests
- [ ] 2.3 `registry.bump_revision` as the only revision writer and `registry.claim_holder` as the only allocation reader, with tests
- [ ] 2.4 `ids.mint_person_id` (RFC 9562 v7, §6.2 counter, collision retry); route every minting site through it

## 3. Lifecycle
- [ ] 3.1 `execute_merge` writes the redirect, moves records, appends `merged`
- [ ] 3.2 `undo_merge` restores the ID, moves records back, appends `unmerged`
- [ ] 3.3 `preview_split` / split commit with ambiguous-claim allocation appended to `claim_allocations` (no `claims` update), `SplitAllocationRequiredError`, `UseUndoError`, revision bumps, events
- [ ] 3.4 Whole-source deletion → `dormant`; same record key → `reactivated`; recycled email/phone never reactivates
- [ ] 3.5 Forget marks `forgotten`, releases records, appends `forgotten` (erasure itself is `vault-security`)
- [ ] 3.6 `resolve_person_id`; every person reference accepts merged-away IDs and reports `redirected_from`

## 4. Staged rebuild
- [ ] 4.1 Staging schema on the keyed connection; replay into it by membership; new records resolve normally
- [ ] 4.2 Validation (`RebuildValidationError`), held joins/splits as review candidates, publish in one `BEGIN IMMEDIATE` with the watermark check and one retry
- [ ] 4.3 CLI `rebuild --yes` runs the whole operation and reports counts; remove the "now re-import" step; retire `rebind_key_vetoes` / `_rebind_owner_decisions` after migration
- [ ] 4.4 Tests: interrupted replay (kill between batches), validation failure, write during rebuild, reader during publish, against a populated upgraded store

## 5. Feed
- [ ] 5.1 `baseline_snapshot` with its signed cursor and `ucontacts changes baseline`
- [ ] 5.2 `feed_cursor` codec (HMAC, epoch, filter, upper sequence) as the only minter; `changes_since` with `has_more` over eligible events and the signed delivered boundary; `FeedPage.truncate`; `agent` cause; CLI `changes`
- [ ] 5.3 Tests: filtered walk ends with `has_more: false`, truncated page resumes with no skipped event, baseline cursor round-trip
- [ ] 5.4 `merges_since` deprecation; exports carry `urn:uuid:` uid

## 6. Prove
- [ ] 6.1 End-to-end: one `person_id` survives merge, undo, split and rebuild; a forgotten ID resolves like a never-issued UUID (release-gate test)
- [ ] 6.2 Feed tests: shortened pages, writes mid-walk, restore from an older backup, migration, fresh vs incremental convergence
- [ ] 6.3 Property test over random merge/undo/split/rebuild/source-deletion sequences: no ID issued twice, every redirect chain ends in a non-merged row, rebuild never changes membership
- [ ] 6.4 Determinism: rebuild twice gives identical derived tables
- [ ] 6.5 100% line and branch coverage for new and changed code; `uv run ruff check` clean on touched files

## 7. Docs
- [ ] 7.1 README: `person_id`, `resolve-id`, `rebuild`, `changes`, baseline, `merges_since` removal in 1.0.0
- [ ] 7.2 AGENTS.md invariant: person IDs are never reused and survive merge, undo, split and rebuild; rebuild never changes membership
- [ ] 7.3 Consumer guide: take a baseline, walk the feed, restart on `invalid_cursor`
- [ ] 7.4 `openspec validate --all --strict`
