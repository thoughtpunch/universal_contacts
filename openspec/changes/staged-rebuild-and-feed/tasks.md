## 1. Preconditions
- [ ] 1.1 Rows 1a (`person-id-registry`), 2a (`vault-encryption-and-lock`) and 2c (`vault-forget-erasure`) are archived and synced
- [ ] 1.2 Owner answers the open question in proposal.md

## 2. Staged rebuild
- [ ] 2.1 Failing tests: interrupted replay (kill between batches), validation failure, write during rebuild, reader during publish, forgotten record stays suppressed, against a populated upgraded encrypted store
- [ ] 2.2 Keyed staging file attached to the vault connection; replay by membership with the 2c block function; leftover staging removed on open
- [ ] 2.3 Validation (`RebuildValidationError`), publish in one `BEGIN IMMEDIATE` with the watermark check and one retry
- [ ] 2.4 CLI `rebuild --yes` runs the whole operation and reports counts; remove the "now re-import" step

## 3. Feed
- [ ] 3.1 Migration step: `change_events`, single-row `feed_meta`, D7 categories, no back-fill
- [ ] 3.2 Events appended in the transaction of every operation in D2 (1a lifecycle, 2c forget)
- [ ] 3.3 `feed_cursor` codec as the only minter; `changes_since` with `has_more` over eligible events and the signed delivered boundary; `FeedPage.truncate`; CLI `changes`
- [ ] 3.4 `baseline_snapshot` and `ucontacts changes baseline`
- [ ] 3.5 `ON_RESTORE` hook rotating epoch and cursor key; `merges_since` deprecation

## 4. Prove
- [ ] 4.1 Feed tests: filtered walk ends with `has_more: false`, truncated page resumes with no skipped event, writes mid-walk, restore from an older backup, fresh vs incremental convergence
- [ ] 4.2 Determinism: rebuild twice gives identical derived tables and no events
- [ ] 4.3 100% line and branch coverage for new and changed code; `uv run ruff check` clean on touched files

## 5. Docs
- [ ] 5.1 README: `rebuild`, `changes`, baseline, `merges_since` removal in 1.0.0
- [ ] 5.2 Consumer guide: take a baseline, walk the feed, restart on `invalid_cursor`
- [ ] 5.3 `openspec validate --all --strict`
