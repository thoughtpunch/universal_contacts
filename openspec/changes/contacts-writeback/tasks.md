# Tasks: Push cleanup back to the address book

## 1. Decide and verify
- [ ] 1.1 Confirm `stable-person-ids`, `vault-security`, `contact-facts-ledger` and `source-adapters-v1` are archived, in that order
- [ ] 1.2 Confirm the shared contracts this change consumes:
  - `vault-security`: the `push.*` authorization row (CLI owner commit, no MCP, not delegable), `operation_receipts` for `push.apply` and `push.undo`, purger registration, record tombstones;
  - `stable-person-ids`: the membership operation that binds a restored card's record key to an explicit `person_id`;
  - `source-adapters-v1`: the Apple field mapping, plus a per-native-card hook that runs before unification
- [ ] 1.3 Spike on synthetic contacts in a throwaway macOS user account (never the owner's account). Check:
  - non-unified fetch per container, and unified-ID mapping and churn when linking changes;
  - `transactionAuthor`;
  - `CNChangeHistoryFetchRequest` from PyObjC: author, ordering, and full payloads for every archived key via `additionalContactKeyDescriptors`;
  - tagged add events for creates;
  - note and image key readability.

  Record the results in design.md §1, §5 and §6. If history cannot carry full payloads, amend the proposal: 1.0 push is adds-only and destructive items are held
- [ ] 1.4 Owner confirms the defaults: 50% / 25-card account-note threshold, 25 destructive items and 100 writes per apply, 7-day plan expiry, 30-second lock wait, cross-account values off

## 2. Store, lock and schema
- [ ] 2.1 `ContactStore` protocol and `AppleContactStore`; status-only permission check; `push doctor [--request]`
- [ ] 2.2 `testing/fake_contact_store.py`:
  - containers by type with capabilities;
  - native and unified IDs with injectable unified-ID churn;
  - ordered change history with authors and payloads, plus a mode with history unavailable;
  - foreign edits injectable between any two steps;
  - fault injection at every apply step
- [ ] 2.3 Address-book writer lock with bounded wait and `AddressBookBusyError`
- [ ] 2.4 Card digest; `capabilities.py`; determinism test
- [ ] 2.5 Additive DDL for the six tables in design.md §12, with categories and timestamps and the append-only triggers on `push_journal` and `push_person_policy`; migration idempotency test; reset keeps them; category-contract test passes

## 3. Plan
- [ ] 3.1 Pure planner:
  - removals bound to `policy_revision`;
  - per-container merges with survivor choice and `depends_on`, and `--home`;
  - adds from owner and source Claims; owner retires;
  - `--include` tiers, `--cross-account`
- [ ] 3.2 `forget_delete`: record-tombstone match, live-holder rule, binding to digest and forget epoch, nameless listing
- [ ] 3.3 Loss accounting; `push accept-loss` and `push carry` as plan revisions
- [ ] 3.4 Container summary and `account_note`; `--exclude-container`, `--per-card-in`
- [ ] 3.5 Binding, `plan_revision`, `plan_digest` and expiry; `push plan`, `show`, `remove` and `keep` with audit rows

## 4. Apply, reconcile, undo
- [ ] 4.1 Apply:
  - `--commit --approve <digest>`, with `plan_changed`;
  - `operation_receipts` idempotency;
  - re-validation reasons, including `policy_changed`;
  - archive and `T0`, then intent per attempt, tagged save, verify;
  - outcome and write-ledger rows in one transaction;
  - batch limits and resume
- [ ] 4.2 Destructive-write proof (`proof.py`): `applied` versus `conflict_preserved` with the payload archived; `held_no_conditional` when history cannot prove
- [ ] 4.3 Reconcile:
  - all eight outcome rows in design.md §6, with the proof repeated after a crash;
  - create recovery from tagged add events and `ambiguous_create` holds;
  - `push reconcile [--accept-current]` and `push status`
- [ ] 4.4 Sync hook: lock, then reconcile, then per-native holds and write-ledger tags before unification and Claim stamping; source read-back carries `carried_from` and `carried_by`
- [ ] 4.5 Undo plan: latest archived state; `changed_since_push`; membership binding of the restored record key; `forget_delete` not undoable; `push archive export|prune`
- [ ] 4.6 Forget purgers for plan values, archives and the write ledger; `forget_delete` archive erasure at the terminal outcome

## 5. Prove and document
- [ ] 5.1 A test for every scenario in the three spec deltas, against `FakeContactStore`
- [ ] 5.2 Crash matrix: a fault at each apply and undo step, then a sync. Assert:
  - zero authority increases;
  - no lost archive;
  - the correct reconcile outcome;
  - the restored card bound to the original `person_id`
- [ ] 5.3 Race tests:
  - a sync started during an apply blocks or fails busy;
  - a foreign edit between the digest check and the save ends `conflict_preserved` with its payload archived;
  - unified-ID churn between push and sync records no new Claim
- [ ] 5.4 `remove → plan → keep → apply` deletes nothing; a loss decision after approval yields `plan_changed`
- [ ] 5.5 Privacy test: logs and audit rows after a synthetic session hold no name, value, account name or digest; `forget_delete` leaves no archive row
- [ ] 5.6 100% line and branch coverage for `writeback/` and `providers/contact_store.py` (`pytest --cov --cov-branch`), hermetic
- [ ] 5.7 `--real-data` tier:
  - plan-only against the live store by default;
  - a write round trip (create two synthetic `example.com` duplicates, push the merge, undo, remove them) only with `--real-data --allow-contacts-writes`;
  - aggregates only
- [ ] 5.8 README: the push workflow, the permission prerequisite, the account note, undo and its limits; AGENTS.md: the lock, journal and write-ledger invariants, and "no MCP push in 1.0"
- [ ] 5.9 `openspec validate --all --strict`; `uv run ruff check` on touched files; quote the commit measured at
