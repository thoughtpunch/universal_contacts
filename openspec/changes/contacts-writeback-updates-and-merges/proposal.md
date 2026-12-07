# Proposal: Field updates and duplicate merges pushed to the address book (`contacts-writeback-updates-and-merges`)

Roadmap row **W2** (Phase 3, full owner release). Depends on `contacts-writeback-removals` (W1),
`contact-facts-core` (3a), `linkable-keys-and-holder-rule` (3b), `trusted-sources-and-exports`
(4a) and `location-enrichment` (5). Parallel with `contacts-writeback-forget` (W3). Re-homed from
the former `contacts-writeback`.

## Prior Art

Same as W1 (PyObjC Contacts, vobject, this repository's `ContactStore`, lock, journal, reconcile,
archives and proofs from W1). Added here:
- **Claims, `asserted_by`, survivorship and `contact_revision`** (3a); **issuer-scoped link keys and
  tenure** (3b); **the Apple field mapping including postal addresses and labels, and the per-native-card
  read** (4a); **`location` vs `phone_location`** (5).
- msgvault (2,237★, MIT): inferred values are reviewed before publish. `pimutils/khard` (676★,
  GPL-3.0): interactive vCard merge, as an idea only.

**Built, and why:** the value planner (tiers, containers, survivor choice), the write ledger that
stops our write from returning as new source authority (review finding 20), the per-native-card
sync filter, loss carrying, and update undo.

## Why

Removals (W1) clear dead cards. Duplicate cards and stale values remain: a person with two cards in
iCloud, a retired number still on a card, an owner-confirmed email missing. Writing values back is
where finding 20 bites: a value we write must never come back on the next sync with more authority
than it had.

## What Changes

- **Update items** on one native card: `add` and `retire` value operations from `owner` and
  `source` Claims; `agent` values only with `--include agent`, each listed; **`inferred` values are
  never pushed**, and no `phone_location` ever reaches a plan.
- **Merges per container.** For a lineage with two or more cards in one container: one survivor card
  (owner `--survivor`, else most modelled values, else lowest native ID; the Me card always survives)
  is updated with the absorbed cards' values, then each absorbed card is deleted with
  `depends_on` = the survivor update. Deletes use W1's machinery and obey the 0s `delete` verdict.
- **Cross-account.** By default no deletes across containers and no `source` value written into a
  container no card of that person supports; `--home <container>` collapses duplicates into one home
  card; `--cross-account` lets source values cross.
- **Write ledger** (`push_writes`): one row per written value, with its governing tier and original
  Claim IDs. The Apple Contacts sync (now reading per native card before unification, through 4a)
  tags values that match a ledger row: owner/agent values record no Claim; a source value records a
  source Claim naming `carried_from` and `carried_by`. **Zero authority increase.**
- **Loss accounting for merges**: `carried`, `present`, `retired`, `lost` (unmodelled, excluded by
  tier or account, unrepresentable in the survivor's container, unreadable); `push carry` copies a
  photo or note verbatim into an empty survivor slot; `push accept-loss` as in W1.
- **Multivalue updates only where proven.** An update that replaces a multivalue field runs
  automatically only where the 0s `multivalue_update` verdict is `proven`; elsewhere it is planned
  `owner_operated` and listed for the owner to apply by hand.
- **Undo of updates**: revert only while the card's digest equals the recorded post-write digest,
  else `changed_since_push` with `push archive export` offered.
- Write limit: 100 writes per apply by default (`--max-writes`).

## Capabilities

### Modified Capabilities
- `address-book-writeback`: update items, merges, value tiers, containers, write ledger, read-back
  filtering, loss carrying, update undo, write limits.
- `source-ingest`: Apple Contacts sync tags written values per native card before unification.

## Impact

- `writeback/planner.py` (values, merges), `writeback/ledger.py`, `writeback/capabilities.py`
  (per container type), sync hook in the Apple provider, one new table `push_writes`.
- No new dependency. CLI only.

## Out of scope

- Forgotten-person cleanup (W3). Creating cards for people who have none. Linking contacts.

## Review history

See `contacts-writeback-removals` ("Review history"). This slice carries rounds 1–2's finding-20
defences (write ledger, per-native filtering, zero-authority gate) and round 3's split: it owns the
per-native-card sync hook and runs only after claims (3a/3b), the Apple mapping (4a) and location (5).
