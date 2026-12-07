# Tasks: Source adapters for 1.0

## 1. Decide and pin
- [ ] 1.1 Owner answers the open questions (msgvault listing route, trust ranks, large-drop threshold)
- [ ] 1.2 Pin msgvault's minimum `api_schema_version` and its participant listing route against v0.26; record them in design.md §4
- [ ] 1.3 Confirm `contact-facts-ledger` and `agent-identity-api` (`observe`, ingest bridge hold) are archived first

## 2. Contract and trusted sources
- [ ] 2.1 `AdapterManifest` (with `authority`), `SourceAdapter`, `SyncResult`; lazy registry; tests that authority cannot be overridden per record
- [ ] 2.2 Apple Contacts: `apple_mapping.py`, the one bidirectional mapping (keys-to-fetch, labels, services, modelled flag) that `contacts-writeback` imports; read/write round-trip fixture tests over mocked `CNMutableContact` objects
- [ ] 2.3 File importer: vCard 3.0 via vobject, 4.0 via the ledger's `vcard4.parse` (provenance in `params`, import tier kept) with Apple label groups; typed refusal of vCard 2.1; optional CSV and JSON columns; synthetic fixtures
- [ ] 2.4 `ucontacts import vdir`: directory mode keyed by file name, all five complete-snapshot checks, `--confirm-empty`, `--confirm-deletions`, `incomplete_snapshot`; tests for each check, including a file changed mid-read

## 3. Agent-authority sources
- [ ] 3.1 msgvault adapter: version gate, profiles and participants routed through `observe`, API key from `SecretStore`; `httpx.MockTransport` tests, including name-only participants and a new phone stored as an agent Claim
- [ ] 3.2 `signals_jsonl.py`: validation, preview / `--yes`, `observe` routing, bridge hold, idempotent re-push; `docs/signals-jsonl.md` with a JSON Schema

## 4. Export
- [ ] 4.1 `person_id` first in CSV and JSON exports; vCard and JSContact through the ledger; redirect test after a merge

## 5. Prove and document
- [ ] 5.1 A test for every scenario in both deltas
- [ ] 5.2 100% line and branch coverage of new and changed code; hermetic, with no network
- [ ] 5.3 README: supported sources; the vdirsyncer setup recipe for iCloud, Fastmail, Nextcloud and Google; msgvault as evidence; the push format; the post-1.0 list. AGENTS.md: agent-authority sources never link
- [ ] 5.4 `openspec validate --all --strict`; ruff on touched files; quote the commit measured at
