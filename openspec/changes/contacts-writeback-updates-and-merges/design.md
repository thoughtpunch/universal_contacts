# Design: Field updates and duplicate merges

Shared machinery (store protocol, writer lock, journal, reconcile, archives, history proof,
approval, receipts, limits, owner-operated mode, verification, reporting) is W1's
(`contacts-writeback-removals` design §1–§13). This design adds only what values need.

## Decisions

### 1. Value set per card

A card's value set is the person's survivorship card (3a) restricted to `asserted_by in {owner,
source}`. `--include agent` adds agent values for this plan only, each listed with its tier.
`inferred` values and every `phone_location` are excluded by construction (a planner test proves no
path can include them). A `source` value whose supporting cards are all in other containers needs
`--cross-account`; owner values may enter any container. A `retire` is planned only for a value whose
governing owner Claim is retired or denied, or whose 3b tenure was closed by the owner.

### 2. Items

`update` on one `native_id` with operations `add (field, value, params)`, `retire (field, value)`,
`carry_unmodelled` (photo or note, §4). Merges produce one survivor `update` plus `delete` items with
`depends_on`; a skipped survivor update skips its deletes (`dependency_skipped`). Each item binds W1's
fields plus the governing `claim_ids` and lineage sequence.

Multivalue fields (phones, emails, addresses, URLs) are written by read-modify-write of the current
card under the digest check; where the 0s `multivalue_update` verdict is not `proven`, such items
are `owner_operated`.

### 3. Write ledger and read-back

`push_writes` (`DERIVED`, purged by forget): `write_id`, `plan_id`, `item_id`, `native_id`, `field`,
`value_normalized`, `governing_tier`, `original_claim_ids`, `post_digest`. Written in the outcome
transaction; reconcile writes it for an `applied` recovery. It never expires while the card exists.

Apple Contacts sync, through 4a's per-native-card read, applies **before unification, record keys
and Claim stamping**: (1) W1 holds; (2) tag each value that matches a `push_writes` row for that
`native_id`. Then:

| Tag | Claim recorded |
|---|---|
| `owner` or `agent` | none; the original Claim still governs |
| `source` | a source Claim from the survivor card with `params.carried_from = <original_claim_ids>` and `params.carried_by = <plan_id>:<item_id>` |

Because the filter is per native card, a unified-ID change between push and sync cannot detach a
value from its ledger row. **Zero authority increase:** after read-back no value's governing tier is
higher than at plan time.

### 4. Loss accounting for merges

For every delete of an absorbed card and every value removal, each property is `carried`,
`present`, `retired` or `lost` (unmodelled, excluded by tier or account, `unrepresentable` per
`capabilities.py` keyed by container type, `unreadable`). A lost entry blocks the item until
`push accept-loss` or `push carry` (photo or note copied verbatim into an empty survivor slot).

### 5. Undo of updates

From `push_writes` and archives: revert an updated card only while its digest equals `post_digest`,
else skip `changed_since_push`. Deleted absorbed cards restore as in W1 §8.

### 6. Tables

Adds `push_writes`; extends `push_items` with `depends_on`, `lineage_seq`, `governing_claims_json`,
`planned_json` (additive columns, purged by forget).

## Risks / Trade-offs

- **Read-modify-write of multivalue fields** is last-writer-wins; the 0s verdict decides whether it
  runs automatically.
- **Cross-account merges** can move a personal value into a work account; off by default.

## Migration Plan

Additive table and columns; purgers; sync hook change behind W1's lock. No backfill.
