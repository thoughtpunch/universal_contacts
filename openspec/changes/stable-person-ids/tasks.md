## 1. Decide
- [ ] 1.1 Owner answers the three open questions in proposal.md (removal release for `merges_since`, `dormant` on the feed, `person_created` back-fill)

## 2. Schema and minting
- [ ] 2.1 Write failing tests for the registry, anchor, `change_events` and `feed_meta` DDL, append-only behaviour, and the partial unique index on open anchors
- [ ] 2.2 Add the tables and the idempotent migration in `storage.create_tables` (seed registry, bind anchors, set epoch, back-fill feed from `merge_log`); register table categories in `PeopleDB.TABLE_CATEGORIES`
- [ ] 2.3 Add `ids.mint_person_id(now, rand)` (RFC 9562 v7, collision retry) and route `resolution._create_person`, stub creation, `merge.split_person` and `PeopleEngine.merge_persons_split_person` through it
- [ ] 2.4 Open, move and close anchors wherever `identifiers` rows are inserted, repointed or closed, including `renormalize_phone_identifiers` and `rekey_email_family_identifiers`

## 3. Lifecycle
- [ ] 3.1 `execute_merge` writes the redirect, moves anchors and appends `merged`
- [ ] 3.2 `undo_merge` lifts the redirect, moves anchors back and appends `unmerged`
- [ ] 3.3 Split reclaim rule (largest overlap, then latest `seq`) and `split` / `person_created` events
- [ ] 3.4 `forget_person` marks `forgotten`, releases anchors, appends `forgotten`; reattach and reclaim skip forgotten IDs
- [ ] 3.5 `claim_changed` on preferred-name, identifier add, remove, release and transfer
- [ ] 3.6 `resolve_person_id` with chain collapse and cycle guard; person references accept merged-away IDs and report `redirected_from`

## 4. Rebuild re-anchoring
- [ ] 4.1 Snapshot pre-reset bindings and owner anchors in `project_identities(reset=True)` and the CLI `rebuild` path
- [ ] 4.2 `reanchor`: ranking, greedy assignment, conflict rules, `dormant`, `RebuildVetoConflictError`, rewrite of derived tables in one transaction
- [ ] 4.3 Shrink `_rebind_owner_decisions` to newly minted clusters; CLI `rebuild --json` reports `ids_kept`, `ids_merged`, `ids_new`, `ids_dormant`

## 5. Feed and deprecation
- [ ] 5.1 `changes_since` (cursor codec, lookahead, clamp, `complete_through`, `InvalidCursorError`)
- [ ] 5.2 `merges_since` deprecation warning, post-migration rebuild behaviour, `change_cursor_for_merge_seq`
- [ ] 5.3 CLI `changes` and `resolve-id`; `uid` in vCard, JSContact, CSV and JSON exports

## 6. Prove
- [ ] 6.1 End-to-end test: one `person_id` survives merge, undo, split (reclaim) and rebuild; a forgotten ID resolves like a random UUID (the 1.0 release-gate test)
- [ ] 6.2 Determinism tests: rebuild twice gives identical assignments; feed walked from zero equals feed applied incrementally
- [ ] 6.3 Property test over random merge/undo/split/rebuild sequences: no `person_id` is ever issued twice, every redirect chain ends in a live, dormant or forgotten row
- [ ] 6.4 Rebuild timing on the synthetic 10k-person benchmark stays under 2 s for re-anchoring
- [ ] 6.5 100% line and branch coverage for new and changed code (`uv run pytest --cov --cov-branch`), `uv run ruff check` clean on touched files

## 7. Docs
- [ ] 7.1 README: `person_id`, `resolve-id`, `changes`, deprecation of `merges_since` with its removal release
- [ ] 7.2 AGENTS.md: the person-ID invariant (never reused; survives merge, undo, split, rebuild)
- [ ] 7.3 Consumer guide section for Hermes, OpenClaw, Honcho and msgvault: store `person_id`, follow the feed, restart on `invalid_cursor`
- [ ] 7.4 `openspec validate stable-person-ids --strict` and `openspec validate --all --strict`
