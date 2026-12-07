# Tasks: Reviewed removals pushed to the address book

## 1. Decide and verify
- [ ] 1.1 Confirm `writeback-feasibility-spike`, `person-id-registry`, `vault-encryption-and-lock` and `vault-authorization-and-receipts` are archived; record which container types the 0s verdict makes `automated`
- [ ] 1.2 Confirm consumed contracts: 1a explicit-target rebind of a record key to a `person_id`; 2b CLI-only `push.*` policy row, `operation_receipts` for `push.apply` and `push.undo`, audit log; 2a maintenance lock and keyed opener
- [ ] 1.3 Owner confirms defaults: 50% / 25-card account note, 25 deletes per apply (hard cap 500), 7-day plan expiry, 30-second lock wait

## 2. Store, lock, schema
- [ ] 2.1 `ContactStore` protocol and `AppleContactStore` (non-unified fetch, delete and create saves with author, history); status-only permission check; `push doctor [--request]`
- [ ] 2.2 `testing/fake_contact_store.py` per design §1
- [ ] 2.3 Writer lock with bounded wait and `AddressBookBusyError`
- [ ] 2.4 Card digest with `unreadable:<key>`; determinism test
- [ ] 2.5 Additive DDL for the seven tables in design §12; append-only triggers on `push_journal`, `push_removal_policy`, `push_verifications`; migration idempotency test; category-contract test

## 3. Inventory and policy
- [ ] 3.1 `push inventory` with the six states and per-account loss summary
- [ ] 3.2 `push remove|keep` on person and card refs; `--from-file` with matched/unmatched/protected/already counts; owner and Me card refused
- [ ] 3.3 `writeback/feasibility.py` reads the 0s verdict; unknown cells are `owner_operated`

## 4. Plan
- [ ] 4.1 Pure planner: delete items, mode per item, bindings, loss report, account note, container summary
- [ ] 4.2 `push accept-loss` per item or per class and container; `plan_revision`, `plan_digest`, expiry; `push plan|show`

## 5. Apply, reconcile, undo
- [ ] 5.1 Apply per design §5 with receipts, re-validation reasons, archive and `T0`, intent, tagged save, proof, outcome, limits and resume
- [ ] 5.2 `proof.py`: `applied`, `conflict_preserved` with payload archived, `held_no_conditional`
- [ ] 5.3 Reconcile per design §6 in every push command and every Apple Contacts sync; `push reconcile [--accept-current]`; held cards skipped by sync
- [ ] 5.4 Owner-operated mode: `push export-checklist`, `removed_by_owner` on reconcile
- [ ] 5.5 Undo and restore: latest archive, tagged add recovery, `ambiguous_create`, explicit-target rebind to the original `person_id`
- [ ] 5.6 `push verify` (snapshot and attest); `push status --removals` tally
- [ ] 5.7 Forget purgers for items, archives and inventory

## 6. Prove
- [ ] 6.1 A test for every scenario in the spec deltas, against `FakeContactStore`
- [ ] 6.2 Crash matrix: a fault at each apply and undo step, then a sync: no lost archive, correct reconcile outcome, restored card bound to the original `person_id`, no Claim or identifier recorded from a held card
- [ ] 6.3 Races: sync during apply blocks or fails busy; foreign edit between digest check and save ends `conflict_preserved`; unified-ID churn between push and sync leaves holds and items attached by native ID
- [ ] 6.4 `remove → plan → keep → apply` deletes nothing; a loss decision after approval yields `plan_changed`
- [ ] 6.5 Privacy: logs and audit rows hold no name, value, account name or digest
- [ ] 6.6 100% line and branch coverage for `writeback/` and `providers/contact_store.py`, hermetic
- [ ] 6.7 `--real-data` tier: inventory and plan-only by default; one owner plan of at most 10 deletes applies, verifies per account and undoes only with `--real-data --allow-contacts-writes`; aggregates only
- [ ] 6.8 README push workflow (inventory, remove, plan, apply or checklist, verify, status, undo); AGENTS.md lock and journal invariants and "no MCP push"; `openspec validate --all --strict`; quote the commit measured at
