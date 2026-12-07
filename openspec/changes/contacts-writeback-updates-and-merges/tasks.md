# Tasks: Field updates and duplicate merges

## 1. Decide and verify
- [ ] 1.1 Confirm W1, 3a, 3b, 4a and 5 are archived; confirm 4a's per-native-card read and Apple mapping (incl. postal addresses and labels); record the 0s `multivalue_update` verdicts
- [ ] 1.2 Owner confirms defaults: 100 writes per apply, cross-account values off

## 2. Plan
- [ ] 2.1 Value planner (design §1): tiers, `--include agent`, inferred and `phone_location` impossible, `--cross-account`, owner retires
- [ ] 2.2 Merges per container with survivor choice, `depends_on`, `--survivor`, `--home`
- [ ] 2.3 Loss accounting, `push carry`, `capabilities.py`; multivalue items `owner_operated` where not proven

## 3. Apply, ledger, sync
- [ ] 3.1 Update apply through W1's journal and proof; `push_writes` in the outcome transaction and on reconcile recovery
- [ ] 3.2 Sync hook: holds, then write-ledger tags per native card before unification and Claim stamping; carried source Claims
- [ ] 3.3 Update undo with `post_digest`; `changed_since_push`

## 4. Prove
- [ ] 4.1 A test for every scenario in the spec deltas, against `FakeContactStore`
- [ ] 4.2 Crash matrix at every update and merge step, then a sync: zero authority increases; every carried source value names its original Claim IDs
- [ ] 4.3 Races: unified-ID churn between push and sync records no new Claim; foreign edit before a multivalue write is preserved or the item is `owner_operated`
- [ ] 4.4 No plan ever contains an `inferred` value or a `phone_location`
- [ ] 4.5 100% line and branch coverage on changed code, hermetic; `--real-data --allow-contacts-writes` merge round trip on two synthetic `example.com` cards, aggregates only
- [ ] 4.6 README merge and update workflow; `openspec validate --all --strict`; quote the commit measured at
