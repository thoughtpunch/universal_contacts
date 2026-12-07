# Proposal: Prove Apple Contacts writeback before promising it (`writeback-feasibility-spike`)

Roadmap row **0s** (Phase 0, parallel with `owner-name-fixes`). No dependencies. Its verdict
decides how `contacts-writeback-removals` (W1) deletes cards.

## Prior Art

Checked on 2026-12-07.

**Reused:**
- **PyObjC** (`ronaldoussoren/pyobjc`, 835★, MIT, active) with `pyobjc-framework-Contacts`, already
  the `macos` extra: `CNContactStore`, `CNSaveRequest` (`transactionAuthor`),
  `CNChangeHistoryFetchRequest` (`additionalContactKeyDescriptors`, `includeGroupChanges`,
  `startingToken`), `CNContactVCardSerialization`.
- **`AppleContactsProvider`** in this repository for the per-container, fail-closed read pattern.
- **Apple's documentation** for save and history semantics:
  [`CNSaveRequest`](https://developer.apple.com/documentation/contacts/cnsaverequest) (last writer
  wins, no compare-and-swap) and
  [`CNChangeHistoryFetchRequest`](https://developer.apple.com/documentation/contacts/cnchangehistoryfetchrequest)
  (events may be coalesced). Both reviewers flagged that the documentation alone does not say
  whether a foreign edit just before our write is recoverable.

**Considered and not adopted:** a Swift command-line probe (would answer the same questions but
adds a toolchain; the shipped writer is PyObjC, so the probe must exercise PyObjC).
AppleScript/JXA (no author tag, no history).

**Built:** a small probe harness and a recorded, machine-readable verdict. Nothing published answers
"is a foreign edit made just before a delete or a multivalue replace recoverable, with full payload,
from change history, on iCloud, Google and On My Mac containers, from PyObjC".

## Why

The writeback design makes a destructive write terminal only after the change history proves no
foreign edit was lost (former `contacts-writeback` design §5). Codex's order review (P0) and agy's
(finding 9d) both point out that this proof is unverified: saves are last-writer-wins, history can
coalesce events, and the proof reads history *after* our save. If a foreign edit made just before a
delete is coalesced away, or arrives without its full payload, the archive cannot preserve it and
automated deletes would lose data silently. The owner's ~477 removals must not ship on an
assumption.

## What Changes

- **A probe harness** (`tools/writeback_probe/`, dev-only, not in the wheel) that runs only in a
  throwaway macOS user account populated with synthetic `example.com` contacts, and refuses to run
  otherwise.
- **A matrix of trials** on the target macOS version(s) and container types iCloud, Google
  (CardDAV through Internet Accounts) and On My Mac, using dedicated test accounts, never the
  owner's:
  - foreign edit (local, by a second process with a different author; and remote, synced from a
    second device signed into the same test account) made immediately before our **delete**;
  - the same before our **multivalue update** that replaces a phone or email list from a stale read;
  - coalescing: update-then-delete and add-then-update windows;
  - key coverage: note, image, dates, relations, labels, postal addresses, every key the archive
    holds; unreadable keys recorded;
  - author tag round-trip, event ordering, history token expiry;
  - identity: native ID stability, unified-ID churn when linking changes, and whether a native card
    maps to a stable server-side identity (vCard `UID` / CardDAV href) for later sync verification;
  - sync completion: whether a local delete and a restore reach the server, observed on the second
    device, and how long it takes.
- **A recorded verdict** (`docs/decisions/writeback-feasibility.md` plus
  `src/universal_contacts/data/writeback_feasibility.json`) with, per macOS major version, container
  type and operation, `proven` or `not_proven` and the evidence counts.
- **The decision it drives:**
  - `proven` for `delete` on a container type → W1 may run automated deletes there, behind the
    history proof;
  - otherwise → W1 offers, for that container type, a **removal preview and an owner-operated
    workflow** (W1 exports the reviewed list and archives; the owner deletes in Contacts.app; the
    next sync reconciles and tallies), and never deletes itself;
  - `multivalue_update` verdicts feed `contacts-writeback-updates-and-merges` (W2) the same way.
- **Release gate made conditional.** The 1.0 address-book line becomes: automated deletes are
  gated only for container types whose verdict is `proven`; for others the gate is the
  owner-operated workflow (preview, archive, reconcile, tally, restore) on the fake store plus one
  owner run. `docs/ROADMAP.md` is owned by the roadmap coordinator; this change states the wording
  and the coordinator applies it.

## Capabilities

### New Capabilities
- `writeback-feasibility`: the probe's safety guard, the trial matrix, the verdict record, and how
  writeback consumes the verdict.

## Impact

- Dev-only `tools/writeback_probe/` (PyObjC, already the `macos` extra). No new dependency.
- One packaged data file read by W1/W2 at plan time; one decision document.
- No change to the owner's address book or vault. No CLI command ships to users.

## Out of scope

- Any write to the owner's Contacts.
- The writer itself (W1/W2).
- Exchange containers (recorded as `not_tested`, therefore `not_proven`).
