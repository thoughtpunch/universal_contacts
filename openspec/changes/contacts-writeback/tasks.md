# Tasks: Push cleanup back to the address book

## 1. Decide and verify
- [ ] 1.1 Confirm `stable-person-ids`, `contact-facts-ledger` and `vault-security` are archived, and that `source-adapters-v1` no longer specifies write-back (`WritableSourceAdapter`, `write_back_receipts`, CardDAV `PUT`) so this change owns it alone
- [ ] 1.2 Spike on a synthetic contact in a throwaway macOS user account (never the owner's account): `CNContactFetchRequest` with `unifyResults = False` per container, `unifiedContactWithIdentifier` mapping, `CNSaveRequest.transactionAuthor`, `CNChangeHistoryFetchRequest` from PyObjC, note and image key readability. Record results in design.md §1 and §5; if change history is unusable, amend §5 to the safe fallback before task 3
- [ ] 1.3 Owner confirms defaults: 50% / 25-card account-note threshold, 25 deletes and 100 writes per apply, 7-day plan expiry, cross-account values off by default

## 2. Store and protocol
- [ ] 2.1 `ContactStore` protocol and `AppleContactStore` (`providers/contact_store.py`), status-only permission check, `push doctor [--request]`
- [ ] 2.2 `testing/fake_contact_store.py`: containers by type with capabilities, native and unified IDs, change history with transaction authors, photo, note and unreadable keys, and fault injection at every apply step (after archive, after intent, after save, after outcome)
- [ ] 2.3 Card digest and `capabilities.py` (per container type); determinism test (same card twice, same digest)
- [ ] 2.4 Additive DDL for `push_plans`, `push_items`, `push_journal` (append-only trigger), `push_receipts`, `push_archives`, `push_person_policy`; migration idempotency test; `reset_identity_projection` keeps them

## 3. Plan
- [ ] 3.1 Pure planner: removals, per-container merges with survivor choice and `depends_on`, `--home`, field adds from owner and source Claims, owner retires, `--include` tiers, `--cross-account`, `--include-forgotten` with the shared-identifier guard
- [ ] 3.2 Loss accounting, `blocked_loss`, `--accept-loss`, `--carry`
- [ ] 3.3 Container summary and `account_note`; `--exclude-container`, `--per-card-in`
- [ ] 3.4 Binding (digest, `contact_revision`, lineage, Claim IDs, forget epoch), `plan_digest`, expiry; `push plan|show|remove|keep`

## 4. Apply, reconcile, undo
- [ ] 4.1 Apply: dry run by default, maintenance lock, re-validation reasons, archive, intent, tagged save, verify, receipts, post-write history check, batch limits, idempotent resume
- [ ] 4.2 Reconcile with the four outcomes; held cards; `push reconcile [--accept-current]`; `push status` with `operation_may_have_completed`
- [ ] 4.3 Sync hook: reconcile before Apple Contacts ingest; receipt-governed read-back (owner/agent/inferred: no Claim; source: `carried_by`)
- [ ] 4.4 Undo plan from archives; `_card` markers; `changed_since_push`; `push archive export|prune`
- [ ] 4.5 Forget coverage for plan values, archives and value receipts; audit rows for apply and undo

## 5. Prove and document
- [ ] 5.1 A test for every scenario in the three spec deltas, against `FakeContactStore`
- [ ] 5.2 Crash matrix: a fault at each apply step, then sync; assert no laundered Claim, no lost archive, correct reconcile outcome
- [ ] 5.3 Privacy test: logs and audit rows after a synthetic session contain no name, value, account name or digest
- [ ] 5.4 100% line and branch coverage for `writeback/` and `providers/contact_store.py` (`pytest --cov --cov-branch`), hermetic
- [ ] 5.5 `--real-data` tier: plan-only against the live store by default; a write round trip (create two synthetic `example.com` duplicates, push the merge, undo, remove them) only with `--real-data --allow-contacts-writes`, reporting aggregates only
- [ ] 5.6 README: the push workflow, the permission prerequisite, the account note, and undo; AGENTS.md: the journal and receipt invariant and "MCP never applies"
- [ ] 5.7 `openspec validate --all --strict`; `uv run ruff check` on touched files; quote the commit measured at
