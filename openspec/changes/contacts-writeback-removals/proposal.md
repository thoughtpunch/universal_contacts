# Proposal: Reviewed removals pushed to the address book (`contacts-writeback-removals`)

Roadmap row **W1** (Phase 2, first owner release). Depends on `writeback-feasibility-spike` (0s),
`person-id-registry` (1a) and `agent-permissions-and-receipts` (2b); it does not need the
optional `store-encryption` (row 6). Runs in parallel with `forget-erasure` (2c). Re-homed from the former
`contacts-writeback` change, which is split into W1 (this), `contacts-writeback-updates-and-merges`
(W2) and `contacts-writeback-forget` (W3).

## Prior Art

Repositories checked with `gh api` on 2026-12-07.

**Reused:**
- **Apple Contacts framework through PyObjC** (`ronaldoussoren/pyobjc`, 835★, MIT, pushed
  2026-12-01), already the `macos` extra: non-unified `CNContactFetchRequest` per container,
  `CNSaveRequest` with `transactionAuthor`, `CNChangeHistoryFetchRequest`,
  `CNContactVCardSerialization` for archives.
- **`py-vobject/vobject`** (58★, Apache-2.0), already the `vcard` extra, to read archives back.
- **vdirsyncer** (`pimutils/vdirsyncer`, ~1.9k★, BSD-3) as the owner-managed, read-only transport
  for an optional per-account snapshot used only to verify that deletes reached iCloud or Google.
- **From this repository and sibling rows:** `AppleContactsProvider` (fail-closed per-container
  read), `directory_cards`; from 1a the `person_id` registry, `person_records` and its
  explicit-target rebind, `connect_store` and the maintenance lock; from 2b the CLI-only
  `push.*` policy table, `operation_receipts` and the audit log; from 0s the feasibility verdict.

**Reused as ideas:** msgvault's `operation_may_have_completed`; Reltio/MDM "never reuse a retired ID".

**Built, and why:** the native-card inventory, the removal policy and tally, the writer lock, the
journal, reconcile, the history proof for deletes, archives and restore-to-original-person, and the
owner-operated fallback. Contacts has no compare-and-swap and no idempotency key, and no tool found
does reviewable, undoable, provenance-aware address-book removals.

## Why

The owner has reviewed about 477 cards that should leave the address book, but Contacts.app,
iCloud and Google keep showing them on every device. A delete writes no field value, so it cannot
launder an agent's guess into source authority (review finding 20) and does not need the facts
ledger (3a), the Apple field mapping (4a) or location (5). Both order reviews asked for removals to
ship first, on their own, behind a proven-safe delete path.

## What Changes

- **Native-card inventory** (`ucontacts push inventory`): every per-container (non-unified) card,
  mapped native → unified → `directory_cards` → `person_id`. It shows, per account: live mapped
  cards, **unactivated** cards (a directory card no person was activated from), **unmapped** cards
  (no directory card), stale cards, held cards, and the **protected Me card**, plus what a delete
  would lose by account.
- **Removal decisions** `push remove|keep <ref>`: owner-only marks on a person **or a single card**
  (so unactivated and unmapped cards can be removed), with `--from-file` to import the owner's
  reviewed list in one step and a report of matched, unmatched and protected refs. The Me card and
  the owner can never be marked.
- **Delete-only plan, apply, undo.** `push plan` turns current `remove` marks into delete items bound
  to card digest, policy revision, person revision and forget epoch. `push apply <plan> --commit
  --approve <digest>` deletes, per item: archive (vCard + full snapshot, in the store, so encrypted iff the store is) → journal intent
  → tagged save → verify and history proof → outcome. Receipts (`operation_receipts`), reconcile of
  in-doubt intents before every push and sync, and batch limits make it crash-safe and resumable.
  `push undo` re-creates deleted cards verbatim from the archive and rebinds each to its original
  `person_id` through 1a's explicit-target rebind.
- **Only where proven.** A container type whose 0s `delete` verdict is not `proven` gets the
  **owner-operated workflow**: the plan lists its cards as `owner_operated`, `push export-checklist`
  writes the list and the archives, the owner deletes them in Contacts.app, and the next sync
  reconciles which reviewed cards disappeared and tallies them. Apply never deletes those cards.
- **Per-account sync verification** (`push verify`) for iCloud and Google: a deleted (or restored)
  card is `verified` when an owner-supplied read-only vdir snapshot of that account confirms it,
  `attested` when the owner confirms on another device, else `unverified`.
- **Resumable tally** (`push status --removals`): of the reviewed removal set, how many are removed
  and verified, removed locally, pending, owner-operated, held, skipped by reason, or kept after
  review, by account. It survives restarts and spans plans.
- **Writes no field values**, so it needs no claims and no write ledger.

## Capabilities

### New Capabilities
- `address-book-writeback`: inventory, removal policy, delete plan and approval, writer lock,
  journal, reconcile, history proof, archives, loss reporting, limits, undo and restore,
  owner-operated mode, verification, tally, target and permission, reporting.

### Modified Capabilities
- `source-ingest`: Apple Contacts sync takes the writer lock, reconciles push intents and skips held
  native cards before unification.
- `export`: push archives export as vCard; the owner-operated checklist.

## Impact

- New `writeback/` package (`inventory.py`, `planner.py` pure, `journal.py`, `apply.py`,
  `reconcile.py`, `proof.py`, `archive.py`, `feasibility.py`, `tally.py`),
  `providers/contact_store.py`, `testing/fake_contact_store.py`.
- Additive categorized tables in the store; CLI `push …`. No MCP surface.
- No new dependency (vdirsyncer is an owner-run tool, not imported).
- **Permission:** the process running the CLI needs Contacts access, in practice the terminal app
  that launched it.

## Out of scope (moved to W2 and W3)

- Field updates, merges of duplicate cards, `--home` cross-account collapse, value loss carrying,
  the write ledger and the per-native-card sync hook (W2).
- Deleting a forgotten person's cards (`forget_delete`, W3).
- Creating cards for people who have none; linking contacts (no public API); direct CardDAV or
  Google People API targets; scheduled pushes; heuristic "dead contact" deletion.

## Review history (condensed from the former `contacts-writeback`)

- **Round 1 (f925550):** plan/apply through the Contacts framework, one target that Contacts.app
  syncs to iCloud and Google; archive, write-ahead journal, tagged save, receipts and
  reconcile-before-ingest against finding 20 (remote success + local crash laundering our write).
- **Round 2, Codex verification (c76b026):** one writer lock for push and sync; holds and filtering
  per native card before unification; destructive writes only after a change-history proof;
  approval binds the exact plan digest, policy revision and loss decisions; journal keyed by
  item+attempt+phase; restored cards recovered from tagged history and bound through membership;
  zero-authority-increase gate; CLI-only; `operation_receipts`; Apple mapping owned by the sources
  change; categorized tables.
- **Round 3, order review (Codex and agy, 2026-12-07):** prove the history recovery before promising
  deletes (now 0s, with an owner-operated fallback and a conditional release gate); split into
  removals, updates-and-merges and forget; removals need no claims; inventory must include
  unactivated and unmapped cards and the protected Me card; batch `remove --from-file` and plan-level
  loss acceptance (unreadable notes); per-account cloud verification and a resumable tally;
  `forget_delete` must not key on the churnable unified ID (W3); explicit-target rebind in 1a; a
  CLI-only policy table in 2b.
