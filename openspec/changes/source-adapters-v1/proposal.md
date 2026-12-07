# Proposal: Source adapters for 1.0 (`source-adapters-v1`)

**This change supersedes `add-universal-source-adapters`**, which has been deleted. That change
specified 21 adapters and completed none of its 32 tasks. Its adapter contract idea is kept.
After review, direct CardDAV and Google write-back, OAuth and write-back receipts are cut from
1.0. The roadmap lists them under "Cut from 1.0".

## Prior Art

Research: [entity resolution and standards](../../../docs/research/2026-12-07-entity-resolution-and-standards.md)
§2.1–2.3 ("reuse vdirsyncer's vdir format rather than writing a DAV client");
[msgvault](../../../docs/research/2026-12-07-msgvault-hermes-openclaw.md) §1.2 and §1.5.
Repositories were checked with `gh api` on 2026-12-07.

**Reused:**
- **`pimutils/vdirsyncer`** (1,925★, BSD-3-Clause per its LICENSE; GitHub reports
  NOASSERTION; pushed 2026-11) runs as the owner's own tool. It syncs iCloud, Fastmail,
  Nextcloud or Google into a local, read-only **vdir**, which is one `.vcf` file per card. We
  never import it and never speak DAV.
- **`py-vobject/vobject`** (Apache-2.0), already the `vcard` extra, parses vCard 3.0.
- **The existing file importer** (`file_contacts.py`), `DirectoryCardSink`,
  `SourceRecordRetractor` and `sync_state`.
- **msgvault's documented local HTTP API** (`kenn-io/msgvault`, 2,237★, MIT).
- **The `contact-facts-ledger` writers**, which supply Claims, authority stamping, the vCard 4.0
  serializer and JSContact.

**Built, and why:**
- A complete-snapshot check, because vdir has no completeness marker.
- The msgvault mapping.
- The `uc.identity-signal/1` line format, because no standard covers identity observations
  pushed by agents.

**Not adopted for 1.0:** a CardDAV client, the Google People API, OAuth, and write-back. These
add a second commit boundary that cannot be made safe cheaply (Codex review 20).

## Why

The **Linker** needs more evidence for question 1, and the **Exporter** needs files keyed by
`person_id`. This change delivers both with the least new code:
- address books arrive as trusted source records through a snapshot the owner controls;
- msgvault and agents contribute evidence that, under the roadmap's Authority rule, cannot link
  or merge on its own.

## What Changes

- **Lean adapter contract.** A `SourceAdapter` with `manifest`, `check_health` and `sync`.
  `AdapterManifest` carries `source_name`, `authority` (`source` or `agent`), `trust_rank`,
  `required_credentials` and `extra_dependency`. The cursor lives in `sync_state.watermark`.
  There is no writable adapter in 1.0.
- **Apple Contacts** is trusted. It maps every Claim field through `apple_mapping.py`, the one
  bidirectional Apple field mapping, which this change owns and `contacts-writeback` reuses.
- **Files and vdir snapshots** are trusted.
  - `ucontacts import vdir PATH --source vdir:<name>` reads one card per file. The card's
    identity is the file name, which is the vdir item ID.
  - vCard 3.0 (vobject) and 4.0 (the ledger's provenance-preserving reader) are supported,
    including Apple `itemN.X-ABLabel`. CSV and JSON gain
    optional columns.
  - Absent cards are retired only with **complete-snapshot evidence**: every file parsed, no
    partial or temporary files, and a directory that did not change during the read. An empty
    snapshot, or a large drop, needs an explicit owner confirmation.
- **msgvault is an agent-authority evidence source.** Profiles and participants are read
  through its API after a schema-version gate. They may locate a person by an existing linkable
  key; every new value becomes an `agent` Claim.
- **The JSONL push format** (`uc.identity-signal/1`) carries agent authority. It previews by
  default and applies with `--yes`. Errors are reported per line, without values. `is_self` is
  refused, and a line that bridges two people is held for review.
- **File exports are keyed by `person_id`.**
  - vCard 4.0 and JSContact (from the ledger) carry `uid` = `urn:uuid:<person_id>`.
  - CSV and JSON gain a `person_id` column.
  - Any consumer, msgvault included, can import those files. Dedicated downstream maps come
    after 1.0.
- **Post-1.0 list:** CardDAV and Google write-back, OAuth, the Google People API, CRMs,
  Microsoft Graph, Gmail and calendar headers, Slack, Signal, Telegram, LinkedIn exports,
  WhatsApp and iMessage readers, and downstream ID maps. Apple Contacts write-back is its own
  1.0 change, `contacts-writeback`.

## Capabilities

### Modified Capabilities
- `source-ingest`: the contract, Apple Contacts fields, files and vdir, msgvault, JSONL, and the
  connector inventory.
- `export`: `person_id` in every file format; removes the stale "no file exporters" baseline.

## Impact

- New `providers/base.py`, `providers/vdir.py` (a thin wrapper over `file_contacts`),
  `providers/msgvault.py` and `signals_jsonl.py`.
- `apple_contacts.py`, `file_contacts.py` and `cli.py` change.
- No new dependency.
- Requires `contact-facts-ledger`. The bridge holds and `observe` semantics are
  `agent-identity-api`'s. Forget blocking is `vault-security`'s.

## Out of scope

Everything in the post-1.0 list. Background sync. Running vdirsyncer for the owner. Any write to
a remote address book or to msgvault.

## Open questions

1. msgvault participant enumeration: the documented routes are `/api/v1/people/directory` and
   `/api/v1/participants/{id}`. Should the listing route be pinned against v0.26, or should we
   fall back to the CLI's `--json`?
2. Default trust ranks. Proposed: Apple Contacts and vdir 10, files 20. msgvault and pushed
   lines are `agent` tier, so the rank does not apply to them.
3. What large-drop threshold should require confirmation? Proposed: retiring more than
   max(5, 20%) of a source's cards.
