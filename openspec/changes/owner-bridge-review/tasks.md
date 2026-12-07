# Tasks: Card review items for bridging cards

## 1. Decide and verify
- [ ] 1.1 Confirm 0b has landed the stricter bridge rule on `main`; rebase this change's delta onto the requirement text 0b leaves

## 2. Hold
- [ ] 2.1 Failing behavioural tests first: a card whose email is held by one person and phone by another raises exactly one card item and no person pair; existing holders keep their values; no quarantine stub is created
- [ ] 2.2 Additive DDL for `card_review_items`, `card_review_values`, `card_decisions`; categories and timestamps; migration idempotency test
- [ ] 2.3 `_resolve_blocked_hard` raises items for card signals (design D1, D3); remove the arrival quarantine for card signals and delete dead code
- [ ] 2.4 Revision binding: a changed card supersedes its item (D5)

## 3. Actions
- [ ] 3.1 `card_review.py`: preview token, `attach`, `separate`, `defer` (D4); attach via `execute_merge` (and split-then-merge for an established held person)
- [ ] 3.2 Undo of an attach reopens the item; `separate` raises nothing for the same revision; no person or identifier veto is written by any action
- [ ] 3.3 CLI `review` shows card items first; `review cards`, `card show|attach|separate|defer`, all with `--json`
- [ ] 3.4 MCP review listing includes `kind: card` items with preview only

## 4. Migration
- [ ] 4.1 `maintenance migrate-bridge-pairs [--dry-run]` (D7); idempotent; counts-only report
- [ ] 4.2 Test: 11 synthetic bridge pairs from 11 cards become 11 items and 11 superseded pairs; a pair no card explains stays open with neutral wording

## 5. Prove
- [ ] 5.1 A test for every scenario in the spec deltas
- [ ] 5.2 Forget purges `card_review_values` naming the person; logs hold counts and IDs only
- [ ] 5.3 100% line and branch coverage on changed code, hermetic
- [ ] 5.4 Owner smoke, aggregates only: run the migration in `--dry-run` on the owner's store and report counts
- [ ] 5.5 README review section; `openspec validate --all --strict`; quote the commit measured at
