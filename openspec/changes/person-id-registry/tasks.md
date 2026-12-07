## 1. Preconditions
- [ ] 1.1 Row 0b is done (`merge-provenance-undo`, `probabilistic-matching`, `add-read-only-mcp` archived and synced); rebase these deltas on the synced specs, keeping every scenario name
- [ ] 1.2 Owner answers the open question in proposal.md

## 2. Migrations and tables
- [ ] 2.1 Failing tests for `migrations.run_migrations`: ordered steps, `user_version` set per step, `SchemaTooNewError`, rollback with `MigrationError`, pinned shipped steps
- [ ] 2.2 Failing tests for the DDL: registry checks, `persons` insert trigger, `person_records` partial unique index, `created_at`/`updated_at`, D9 categories, reset leaves both tables unchanged
- [ ] 2.3 Add the tables, `record_key(finding)` and the seed migration (step 2) with idempotency, double-projected-key and populated-store tests
- [ ] 2.4 `registry.bump_revision` as the only revision writer; `ids.mint_person_id` (RFC 9562 v7, §6.2 counter, collision retry); route every minting site through it

- [ ] 2.5 `schemas.db.connect_store` (replacing `connect_user_store`): shared lock, journal check, pragmas, FTS5 `secure-delete` check (`StoreBuildError`, remove the `LIKE` fallback), migrations under `LOCK_EX | LOCK_NB` (`StoreBusyError`), `read_only`; AST test against other `sqlite3.connect` calls; route staging and backup paths through it
- [ ] 2.6 Maintenance lock tests across processes (`StoreBusyError`, `StoreMaintenanceError`); `vault_meta` with `vault_id`, category and reset test

## 3. Lifecycle
- [ ] 3.1 `execute_merge` writes the redirect and moves records; `undo_merge` restores the ID and moves records back
- [ ] 3.2 `preview_split` / split commit by records, `UseUndoError`, revision bumps
- [ ] 3.3 `registry.bind_record` (redirect collapse, dormant reactivation, `PersonNotFoundError`, `RecordBoundElsewhereError`, revision bump); membership wins on later projection
- [ ] 3.4 Whole-source deletion → `dormant`; same record key → `live`; recycled email/phone never reactivates
- [ ] 3.5 Forget marks `forgotten` and releases records; lookup answers like a never-issued ID
- [ ] 3.6 `resolve_person_id`; every person reference accepts merged-away IDs and reports `redirected_from`

## 4. Rebuild by membership
- [ ] 4.1 Replay projects bound records into their member's ID; held joins/splits become review candidates with counts; retire `rebind_key_vetoes` / `_rebind_owner_decisions`
- [ ] 4.2 Tests: rebuild of an unchanged store keeps every ID and membership; standing vetoes and owner corrections apply unchanged

## 5. Prove
- [ ] 5.1 End-to-end: one `person_id` survives merge, undo, split and rebuild; a restored record bound with `bind_record` returns to its person
- [ ] 5.2 Property test over random merge/undo/split/bind/rebuild/source-deletion sequences: no ID issued twice, every redirect chain ends in a non-merged row, rebuild never changes membership
- [ ] 5.3 Determinism: rebuild twice gives identical derived tables
- [ ] 5.4 100% line and branch coverage for new and changed code; `uv run ruff check` clean on touched files

## 6. Docs
- [ ] 6.1 README: `person_id`, `rebuild` keeps IDs
- [ ] 6.2 AGENTS.md invariants: person IDs are never reused and survive merge, undo, split and rebuild; schema changes are appended migration steps
- [ ] 6.3 `openspec validate --all --strict`
