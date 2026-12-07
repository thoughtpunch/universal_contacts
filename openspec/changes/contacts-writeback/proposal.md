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
- **From this repository:** `AppleContactsProvider` (fail-closed per-container read,
  status-only permission check), `directory_cards` and `sync_state`, `person_id` and lineage
  (`stable-person-ids`), Claims, `asserted_by`, `contact_revision` and forget purge
  (`contact-facts-ledger`), the encrypted store, the authorization matrix and the audit log
  (`vault-security`), and the `same_person.py` plan-token pattern.

**Reused as ideas:** msgvault (2,237★, MIT): publishing to a write target requires review of
inferred values, plus ETag/revision checks, idempotency keys and `operation_may_have_completed`.
`pimutils/khard` (676★, GPL-3.0; not a dependency): interactive vCard merge.
`pimutils/vdirsyncer` (1,925★): the read-only snapshot path that the roadmap keeps for non-Apple
books.

**Considered and not adopted for 1.0:**
- **Direct CardDAV** (our own client) and the **Google People API**
  (`googleapis/google-api-python-client`, 8,995★, Apache-2.0). Each adds a second remote commit
  boundary, credentials and an OAuth lifecycle. Contacts.app already syncs iCloud and Google
  CardDAV accounts, and writing through the Contacts framework reaches both books on every
  device.
- **AppleScript, JXA or Shortcuts.** These need a separate Automation permission, see only
  unified "people" rather than per-account cards, cost seconds per card, cannot tag a transaction
  author and cannot read change history.
- **A signed Swift helper** with its own permission grant. It needs Developer ID signing,
  notarization and a second toolchain. It remains a post-1.0 option if the owner wants a grant
  that does not belong to the terminal.

**Built, and why:** the planner (survivorship, `asserted_by` tiers, forget and container rules
belong to us), the write-ahead journal, receipts and reconcile (Contacts has no compare-and-swap
and no idempotency key), loss accounting, archives and undo. No library or app found does
reviewable, undoable, provenance-aware address-book cleanup.

## Why

The owner reviews duplicates and dead contacts in this tool, but Contacts.app, iCloud and Google
Contacts keep showing the bad cards on every device. Writing back is the fourth step of the
tool's job: map, de-duplicate, merge and write back. A one-off script would repeat the danger
named in review finding 20. A remote write that succeeds, followed by a local crash, leaves no
receipt. The next sync then reads our own write as a new source claim, and an agent's guess gains
source authority.

## What Changes

- **Plan, then apply.** `ucontacts push plan` reconciles, syncs Apple Contacts, and stores a
  reviewable plan with a `plan_id`:
  - deletes: cards of people the owner marked `remove`, and absorbed duplicates;
  - merges: enrich the surviving card first, then delete the absorbed cards;
  - field adds and retires from `owner` and `source` claims.

  `agent` and `inferred` values are excluded unless the owner opts in for that plan, and each
  one is then listed. Every item is bound to the card's content digest, the person's
  `contact_revision` and lineage, and the forget epoch. `push apply <plan-id>` is a dry run until
  `--commit` is given. It is CLI-only and owner-only: MCP may only preview a stored plan. Apply
  re-checks every item and skips stale ones.
- **Crash-safe commit.** For each item:
  1. archive the card (vCard plus a full snapshot, in the encrypted store);
  2. commit a journal intent locally;
  3. save with an author tag;
  4. write a receipt.

  Every sync and plan first **reconciles** any in-doubt intent. Until that intent is resolved, the
  card is held, so our own write can never return as a source claim. A value read back under a
  receipt keeps the authority it had when it was planned.
- **Never lose what we do not model.** A delete that would drop a photo, a note, an unmodelled
  field, or a value the surviving card's account cannot hold is blocked until the owner accepts
  that listed loss.
- **Containers.** The plan shows counts per account (iCloud, each Google account, On My Mac,
  Exchange). By default, values do not cross accounts. When most of one account's cards would be
  deleted, the plan recommends turning that account off instead.
- **Limits and undo.** Applies are capped per run (25 deletes and 100 writes by default).
  `push undo <plan-id>` restores deleted cards and reverts updates from the archive, through the
  same journal.
- **Owner decision** `push remove|keep <ref>`: an owner-only mark for people whose cards should
  leave the address book.

## Capabilities

### New Capabilities
- `address-book-writeback`: covers plans, binding, journal, receipts and reconcile, archives,
  loss accounting, containers, merges, limits, undo, the target and its permissions, and
  reporting.

### Modified Capabilities
- `source-ingest`: Apple Contacts sync reconciles the push journal before it ingests, and honours
  receipts.
- `export`: archived cards export as vCard.

## Impact

- New `writeback/` package (`planner.py` is pure; `journal.py`, `apply.py`, `reconcile.py`,
  `archive.py`, `capabilities.py`), `providers/contact_store.py` (a `ContactStore` protocol and an
  Apple implementation), and `testing/fake_contact_store.py`.
- Additive tables in the encrypted store that a rebuild never clears. CLI `push …`.
- **No new dependency.**
- Depends on `stable-person-ids`, `contact-facts-ledger` and `vault-security`.
- Shares the Apple `ContactFields` mapping with `source-adapters-v1`.
- **This change owns all address-book write-back in 1.0.** `source-adapters-v1` keeps sources
  and file export only.
- **Permission:** the process running the CLI needs Contacts access. In practice that means the
  terminal app that launched it (design §8).

## Out of scope

- Creating cards for people who have none.
- Linking contacts: there is no public API for it.
- Direct CardDAV, the Google People API, and other targets (post-1.0).
- Background or scheduled pushes.
- Heuristic "dead contact" deletion: the tool may suggest candidates, but only the owner's
  `remove` deletes a card.
