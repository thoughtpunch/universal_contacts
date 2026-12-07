# Proposal: Remove a forgotten person's cards from the address book (`contacts-writeback-forget`)

Roadmap row **W3** (Phase 3). Depends on `contacts-writeback-removals` (W1),
`vault-forget-erasure` (2c) and `contact-facts-core` (3a). Parallel with W2. Re-homed from the
former `contacts-writeback` (`forget_delete`).

## Prior Art

W1's store, lock, journal, reconcile and proof; 2c's record tombstones (`HMAC(forget_salt, record
key)`), purger registry and `forget_jobs`; 3a's current holders. No external library covers
forget-aware address-book cleanup.

## Why

Forget erases a person from the vault and keeps them forgotten across re-import, but their cards
stay in Contacts, iCloud and Google, so the next sync would re-observe them (and be suppressed
forever by the tombstone, leaving junk in the owner's address book). The owner needs a way to remove
those cards too. Forget purges the mapping that normal planning uses, so cleanup must key on
something forget keeps: a record tombstone. The former design keyed it on the unified card ID, which
Apple can re-key when linking changes (Codex order review, P1 #5); this slice keys on native card
records instead.

## What Changes

- **Native record tombstones at forget time.** When a person is forgotten, a purger registered with
  2c first writes a `kind = record` tombstone for each of the person's native cards in W1's
  inventory (`rec:apple_native:<container_id>:<native_id>`), then the inventory rows are purged.
- **`forget_delete` items** with `push plan --include-forgotten`: delete-only, one per native card
  whose native record key matches a record tombstone. Listed without names (account, field types,
  count).
- **Live-holder rule.** Withheld as `live_holder` when the card's record is a member of a live person
  or the card carries a hard identifier a live person currently holds.
- **Binding and approval** as W1, plus the forget epoch; re-checked at apply.
- **Archive erasure.** The crash-recovery archive is erased with `secure_delete` in the same
  transaction as the terminal outcome (on resolution, if held). Not undoable; the plan says so.
- Obeys the 0s `delete` verdict: where not proven, items are `owner_operated` and the checklist names
  cards by account and card ref only.

## Capabilities

### Modified Capabilities
- `address-book-writeback`: `forget_delete` items, native record tombstones, live-holder rule,
  archive erasure.

## Impact

- `writeback/planner.py` (forget items), a forget purger hook, `push_items.record_tombstone_id`
  (additive). No new dependency. CLI only.

## Review history

See `contacts-writeback-removals` ("Review history"); round 2 introduced record-tombstone keying and
the live-holder rule, round 3 moved the key from unified to native card records.
