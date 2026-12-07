# Proposal: Push cleanup back to the address book (`contacts-writeback`)

## Prior Art

Repositories checked with `gh api` on 2026-12-07.

**Reused:**
- **Apple Contacts framework through PyObjC** (`ronaldoussoren/pyobjc`, 835★, MIT per its
  LICENSE file (GitHub reports no SPDX id), pushed 2026-12-01). `pyobjc-framework-Contacts` is
  already the `macos` extra. `CNSaveRequest` updates and deletes cards; its `transactionAuthor`
  tags our writes; `CNChangeHistoryFetchRequest` reads who changed what since a history token;
  `CNContactVCardSerialization` writes archive vCards.
- **`py-vobject/vobject`** (58★, Apache-2.0, pushed 2026-12-07), already the `vcard` extra, to
  read archive vCards back.
- **From this repository and its sibling changes:**
  - `AppleContactsProvider` (fail-closed per-container read, status-only permission check);
  - the Apple field mapping (`source-adapters-v1`);
  - `directory_cards`;
  - `person_id`, lineage and the `person_records` membership ledger (`stable-person-ids`);
  - Claims, `asserted_by` and `contact_revision` (`contact-facts-ledger`);
  - from `vault-security`: the encrypted store, the authorization matrix, `operation_receipts`,
    record tombstones, the forget purgers and the audit log.

**Reused as ideas:**
- msgvault (2,237★, MIT): inferred values are reviewed before publish; also
  `operation_may_have_completed`.
- `pimutils/khard` (676★, GPL-3.0): interactive vCard merge.

**Considered and not adopted for 1.0:**
- **Direct CardDAV** (our own client) and the **Google People API**
  (`googleapis/google-api-python-client`, 8,995★, Apache-2.0). Each adds a second remote commit
  boundary, credentials and an OAuth lifecycle. Contacts.app already syncs iCloud and Google
  CardDAV accounts, and writing through the Contacts framework reaches both books on every
  device.
- **AppleScript, JXA or Shortcuts.** These need a separate Automation permission, see only
  unified "people", are slow, and have no author tag and no change history.
- **A signed Swift helper** with its own permission grant: it needs signing, notarization and a
  second toolchain (post-1.0 option).

**Built, and why:**
- The planner: survivorship, `asserted_by` tiers, forget and container rules belong to us.
- The writer lock, the journal, the write ledger, reconcile, and the history proof for
  destructive writes. Contacts has no compare-and-swap and no idempotency key.
- Loss accounting, archives and undo.

No library or app found does reviewable, undoable, provenance-aware address-book cleanup.

## Why

The owner reviews duplicates and dead contacts in this tool, but Contacts.app, iCloud and Google
Contacts keep showing the bad cards on every device. Write-back is the fourth step of the tool's
job. A one-off script would repeat the danger named in review finding 20. A remote write that succeeds, followed by a local crash, leaves no
receipt. The next sync then reads our own write as a new source claim, and an agent's guess gains
source authority.

## What Changes

- **Plan, then apply.** `ucontacts push plan` takes the address-book writer lock, reconciles,
  syncs Apple Contacts, and stores a reviewable plan with a `plan_id`:
  - deletes: cards of people the owner marked `remove`, and absorbed duplicates;
  - merges: enrich the surviving card first, then delete the absorbed cards;
  - field adds and retires from `owner` and `source` claims.

  `agent` and `inferred` values are excluded unless the owner opts in for that plan, and each
  one is then listed. Every item is bound to the card's digest, the person's `contact_revision`
  and lineage, the owner's removal-policy revision, and the forget epoch.

  `push apply <plan-id> --commit --approve <plan_digest>` is owner-only. The digest covers every
  item and every loss decision. Without `--commit`, apply is a dry run. Apply re-checks every
  item and skips stale ones. Push is CLI-only in 1.0, with no MCP preview.
- **Crash-safe commit.** Push and sync share one address-book writer lock. For each item:
  1. archive the card and record a history token;
  2. commit a journal intent keyed by item, attempt and phase;
  3. save with an author tag;
  4. write the outcome and the write-ledger rows.

  Every sync and plan first **reconciles** in-doubt intents. It holds an unresolved native card,
  and it filters values we wrote per native card before unification. Our write can never return
  with more authority than it had: a carried source value names its original Claims.
- **Destructive writes are proven or held.** A delete or retire is terminal only after the store's
  change history shows that no foreign edit touched the card. A foreign edit is preserved in the
  archive. If the store cannot prove this, destructive items are held.
- **Never lose what we do not model.** A delete that would drop a photo, a note, an unmodelled
  field, or a value the surviving card's account cannot hold is blocked until the owner accepts
  that listed loss.
- **Containers.** The plan shows counts per account (iCloud, each Google account, On My Mac,
  Exchange). By default, values do not cross accounts. When most of one account's cards would be
  deleted, the plan recommends turning that account off instead.
- **Forgotten people.** An owner-approved, delete-only item covers a forgotten person's cards.
  It is keyed by a record tombstone, guarded against live holders, and its archive is erased at
  the outcome.
- **Limits and undo.** Applies are capped per run (25 deletes and 100 writes by default).
  `push undo <plan-id>` restores deleted cards and reverts updates from the archive, through the
  same journal. A restored card's new ID comes from the tagged history and is bound through the
  membership ledger.
- **Owner decision** `push remove|keep <ref>`: an owner-only mark for people whose cards should
  leave the address book.

## Capabilities

### New Capabilities
- `address-book-writeback`: covers plans and approval, the writer lock, the journal, the write
  ledger, reconcile, destructive-write proofs, archives, loss accounting, containers, merges,
  forget cleanup, limits, undo, the target and reporting.

### Modified Capabilities
- `source-ingest`: Apple Contacts sync takes the writer lock, reconciles, and filters holds and
  values we wrote per native card before unification.
- `export`: archived cards export as vCard.

## Impact

- New `writeback/` package (`planner.py` is pure; `journal.py`, `apply.py`, `reconcile.py`,
  `proof.py`, `archive.py`, `capabilities.py`), `providers/contact_store.py`, and
  `testing/fake_contact_store.py`.
- Additive categorized tables in the encrypted store. CLI `push …`.
- **No new dependency.**
- Depends on `stable-person-ids`, `vault-security`, `contact-facts-ledger` and
  `source-adapters-v1` (which owns the Apple field mapping).
- **This change owns all address-book write-back in 1.0.** `source-adapters-v1` keeps sources
  and file export only.
- **Permission:** the process running the CLI needs Contacts access. In practice that means the
  terminal app that launched it (design §9).

## Out of scope

- Creating cards for people who have none.
- Linking contacts: there is no public API for it.
- Direct CardDAV, the Google People API, and other targets (post-1.0).
- Background or scheduled pushes.
- Heuristic "dead contact" deletion: the tool may suggest candidates, but only the owner's
  `remove` deletes a card.
