# Tasks: Trusted sources and exports (row 4a)

## 1. Decide
- [ ] 1.1 Owner answers the open questions (trust ranks, large-drop threshold, JSContact vendor prefix)
- [ ] 1.2 Confirm rows 1a, 2c, 3a and 3b are archived first

## 2. Contract
- [ ] 2.1 `AdapterManifest` (with `authority`), `SourceAdapter`, `SyncResult`; lazy registry; test that authority cannot be overridden per record
- [ ] 2.2 Replace row 3a's `SOURCE_TRUST_RANK` with manifest ranks; survivorship tests unchanged and green

## 3. Apple Contacts
- [ ] 3.1 `apple_mapping.py`: keys-to-fetch, every mapped field incl. postal addresses (structured, with label) and email/phone/URL/relation labels, service strings ↔ `HANDLE_SERVICE_MAP`, `modelled` flag; no `location`/`phone_location` entry
- [ ] 3.2 Read/write round-trip fixture tests over mocked `CNMutableContact` objects; address-only and label-only edit changes `content_digest`
- [ ] 3.3 `AppleContactsProvider` as a `source` `SourceAdapter` filling `ContactFields` through the mapping

## 4. Files and vdir
- [ ] 4.1 `vcard4.py` reader and writer (escaping, folding, `PID`/`CLIENTPIDMAP`); synthetic golden corpus
- [ ] 4.2 File importer: 3.0 via vobject, 4.0 via `vcard4.parse` (provenance in `params`, import tier kept), Apple label groups, `X-ABRELATEDNAMES`, `ADR`; typed refusal of 2.1; optional CSV/JSON columns
- [ ] 4.3 `ucontacts import vdir`: directory mode keyed by file name, all five checks, `--confirm-empty`, `--confirm-deletions`, `incomplete_snapshot`; a test per check incl. a file changed mid-read

## 5. Export
- [ ] 5.1 vCard 4.0 export with `provenance` modes; property-level round-trip test per mode; re-import-keeps-tier test
- [ ] 5.2 `jscontact.py` with stable keys
- [ ] 5.3 `person_id` first in CSV and JSON; redirect test after a merge; forgotten-person test

## 6. Prove and document
- [ ] 6.1 A test for every scenario in both deltas
- [ ] 6.2 100% line and branch coverage of new and changed code; hermetic, no network
- [ ] 6.3 README: supported trusted sources; the vdirsyncer recipe for iCloud, Fastmail, Nextcloud and Google; export formats. AGENTS.md: one Apple mapping, imported by write-back
- [ ] 6.4 `openspec validate --all --strict`; ruff on touched files; quote the commit measured at
