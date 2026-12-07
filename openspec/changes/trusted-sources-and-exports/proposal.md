# Proposal: Trusted sources and exports (`trusted-sources-and-exports`, roadmap row 4a)

Split from `source-adapters-v1` on the 2026-12-07 order review, which found a 4 → 7 → 5 → 4
dependency cycle: msgvault and JSONL route through row 7b's `observe`, but row 5 and row W2
need this row's Apple mapping first. This row is the trusted (`source`-authority) half plus the
file codecs moved from `contact-facts-ledger`; row 4b (`agent-evidence-adapters`) is the agent
half and lands after row 7b. `source-adapters-v1` itself superseded
`add-universal-source-adapters` (21 adapters, 0 of 32 tasks done); its adapter-contract idea is
kept.

## Prior Art

Research: [entity resolution and standards](../../../docs/research/2026-12-07-entity-resolution-and-standards.md)
§2.1–2.3 ("reuse vdirsyncer's vdir format rather than writing a DAV client"). Repositories were
checked with `gh api` on 2026-12-07.

**Reused:**
- **`pimutils/vdirsyncer`** (1,925★, BSD-3-Clause per its LICENSE; GitHub reports
  NOASSERTION; pushed 2026-11) runs as the owner's own tool, syncing iCloud, Fastmail,
  Nextcloud or Google into a local, read-only **vdir** (one `.vcf` per card). We never import
  it and never speak DAV.
- **`py-vobject/vobject`** (Apache-2.0), already the `vcard` extra, parses vCard 3.0.
- The existing file importer (`file_contacts.py`), `DirectoryCardSink`,
  `SourceRecordRetractor`, `sync_state`, and the Apple connector, which already fetches
  `CNContactPostalAddressesKey`.
- Row 3a's Claims, authority stamping, `ContactFields`, `HANDLE_SERVICE_MAP` and static trust
  map; row 3b's `link_key`.
- JSContact (RFC 9553, updated by RFC 9982) and vCard `PID`/`CLIENTPIDMAP` (RFC 6350).

**Built, and why:**
- A small vCard 4.0 reader and writer (`vcard4.py`). vobject targets vCard 3.0 (RFC 2426),
  cannot emit `PID`/`CLIENTPIDMAP`, `ANNIVERSARY` or `SOCIALPROFILE`, and its 4.0 parsing has
  no provenance round-trip guarantee.
- A JSContact converter (`jscontact.py`). No maintained Python library exists.
- A complete-snapshot check, because vdir has no completeness marker.

**Not adopted for 1.0:** a CardDAV client, the Google People API and OAuth (ROADMAP "Cut from
1.0"). Address-book write-back **is** in 1.0, through the local Contacts framework only, as rows
W1–W3 (`contacts-writeback-*`).

## Why

The **Linker** needs richer trusted evidence for question 1, the **Fact-rememberer** needs the
fields address books already hold (nicknames, postal addresses with labels, birthdays, URLs,
relations), and the **Exporter** needs files keyed by `person_id`. Row W2 needs one Apple
mapping it can import for writes, and row 5 needs postal addresses as Claims.

## What Changes

- **Lean adapter contract.** `SourceAdapter` (`manifest`, `check_health`, `sync`) and
  `AdapterManifest` (`source_name`, `authority` `source|agent`, `trust_rank`,
  `required_credentials`, `extra_dependency`). The manifest's `authority` is stamped on every
  Claim with no per-record override; its `trust_rank` replaces row 3a's static map. Every
  adapter in this row is `source`; row 4b adds the `agent` ones.
- **Apple mapping.** `apple_mapping.py` is the one bidirectional Apple field mapping, which
  row W2 imports for writes: keys-to-fetch; every Claim field the card carries, **including
  `postalAddresses` → structured `address` and `CNLabel*` / custom labels ↔ `params.label`**;
  service strings ↔ `HANDLE_SERVICE_MAP`; a `modelled` / `unmodelled` flag per key. A
  read/write round-trip test pins it. Postal-address and label edits change the card digest.
- **Files and vdir snapshots** are trusted. vCard 3.0 (vobject) and 4.0 (`vcard4.py`) with
  Apple `itemN.X-ABLabel` and `X-ABRELATEDNAMES`; vCard 2.1 refused; optional CSV/JSON columns.
  `ucontacts import vdir PATH --source vdir:<name>` retires absent cards only with
  complete-snapshot evidence.
- **Exports keyed by `person_id`.** vCard 4.0 (`provenance=none|pid|full`, round-trip proof)
  and JSContact carry `uid` = `urn:uuid:<person_id>`; CSV and JSON lead with `person_id`.
  Forgotten people are never exported.
- **The baseline export boundary is restated** (MODIFIED): file exports exist; no direct
  CardDAV, Google or msgvault writes; the only address-book write path is rows W1–W3 through
  the local Contacts framework.
- **The connector inventory is restated** (MODIFIED): `apple_contacts`, `file`, `vdir`.

## Capabilities

### Modified Capabilities
- `source-ingest`: the adapter contract, the Apple mapping, files and vdir, the connector
  inventory (MODIFIED).
- `export`: vCard 4.0, JSContact, `person_id` in every file format, the export boundary
  (MODIFIED).

## Impact

- New `providers/base.py`, `providers/apple_mapping.py`, `providers/vdir.py` (thin wrapper over
  `file_contacts`), `vcard4.py`, `jscontact.py`. `apple_contacts.py`, `file_contacts.py`,
  `claims.py` (trust rank from manifests) and `cli.py` change.
- No new dependency.
- Depends on rows 1a, 2c (forget blocking at ingest), 3a, 3b. Rows 5, W2 and 4b build on it.

## Out of scope

Agent-authority sources (row 4b). Location claims from addresses (row 5). The per-native-card
(non-unified) sync hook and any write (row W2). Background sync. Running vdirsyncer for the
owner. Downstream ID maps.

## Open questions

1. Default trust ranks. Proposed: Apple Contacts and vdir 10, files 20.
2. What large-drop threshold should require confirmation? Proposed: retiring more than
   max(5, 20%) of a source's cards.
3. Which domain does the project control for the JSContact vendor-extension prefix?
