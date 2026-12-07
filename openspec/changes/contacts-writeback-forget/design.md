# Design: Remove a forgotten person's cards

Shared machinery is W1's (`contacts-writeback-removals` design). This adds:

## Decisions

### 1. Native record tombstones

A forget purger, registered in 2c's registry with order "before W1 inventory purge", reads the
person's rows in `native_card_inventory` and writes one 2c `kind = record` tombstone per
`rec:apple_native:<container_id>:<native_id>`, using 2c's `HMAC(forget_salt, key)`. If the inventory
is older than the latest Apple Contacts sync, the purger refreshes the person's native cards first
(under the writer lock). No contact value is kept.

### 2. Items

`push plan --include-forgotten` reads the inventory (native cards of no live person) and plans a
`forget_delete` for each card whose native record key's HMAC matches a record tombstone. Identifier
matches alone never qualify. The item binds `pre_digest`, `forget_epoch` and `record_tombstone_id`.
Listing shows account, field types and counts only.

### 3. Live-holder rule

Not planned, listed `live_holder`, if the card's record key is a current member of a live person
(1a membership), or the card carries a hard identifier that a live person currently holds (3a;
current tenure once 3b lands). Apply re-checks it with the digest and forget epoch.

### 4. Loss and archive

There is no survivor: every property is `lost` by design and the owner's approval of the item is the
acceptance. The archive exists only for crash recovery and is erased with `secure_delete` in the
outcome transaction; a held item's archive is erased when the hold is resolved. `push undo` reports
these items as not undoable.

## Migration Plan

Additive column `push_items.record_tombstone_id`; purger registration. People forgotten before W3
have no native tombstones; their leftover cards appear in W1's inventory as `unactivated` or
`unmapped` and can be removed with an ordinary card mark.
