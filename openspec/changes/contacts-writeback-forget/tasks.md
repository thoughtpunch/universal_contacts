# Tasks: Remove a forgotten person's cards

## 1. Decide and verify
- [ ] 1.1 Confirm W1, 2c and 3a are archived; confirm 2c's purger ordering and record tombstone API

## 2. Build
- [ ] 2.1 Forget purger writing native record tombstones before the inventory purge (design §1)
- [ ] 2.2 `forget_delete` planning with `--include-forgotten`, nameless listing, binding
- [ ] 2.3 Live-holder rule at plan and apply
- [ ] 2.4 Archive erasure at the terminal outcome and on hold resolution; not undoable

## 3. Prove
- [ ] 3.1 A test for every scenario in the spec delta, against `FakeContactStore`
- [ ] 3.2 Unified-ID churn after forget still matches the card by native record key
- [ ] 3.3 No archive, item value or log line holds the forgotten person's data after the outcome
- [ ] 3.4 100% line and branch coverage on changed code; `openspec validate --all --strict`; quote the commit measured at
