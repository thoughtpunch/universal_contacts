# Tasks: Location enrichment

## 1. Prerequisites
- [ ] 1.1 Confirm `contact-facts-ledger` and `source-adapters-v1` are archived first
- [ ] 1.2 Owner answers the open question (per-person suppression of `phone_location`)

## 2. Schema and pure core
- [ ] 2.1 Add `location` and `phone_location` to the `claims` field CHECK with a tier guard (`location` ∈ owner/source; `phone_location` = inferred); migration test
- [ ] 2.2 `location.py`: value shapes, `value_normalized`, country-text→code table built from phonenumbers, `zoneinfo` TZ validation
- [ ] 2.3 `derive()` per §4 table, NANP locality parse, time zones, confidence table, `rule_version`; extract the shared lookup from `local_heuristics.py`
- [ ] 2.4 Conflict detection by level, halved confidence, person-level summary listing distinct values
- [ ] 2.5 `best_location()` display rule and labels (including country-only)

## 3. Ingest
- [ ] 3.1 `apple_mapping.py`: postal-address key, `CNPostalAddress` → `address` + `location` (basis `card_address`); mocked-contact fixtures
- [ ] 3.2 `file_contacts.py`: vCard `ADR` → address + location; `TZ` → timezone/`utc_offset`; CSV/JSON `addresses`
- [ ] 3.3 Ingest hook: re-derive a person in the transaction that changes their phone Claims

## 4. Command and surfaces
- [ ] 4.1 `ucontacts enrich location` (dry run default, `--yes`, `--person`, `--json`), aggregate plan output, stale-`rule_version` sweep
- [ ] 4.2 Engine read model fields; MCP schemas regenerate from the engine; response-size test under 12,000 characters
- [ ] 4.3 Attribute index: `given@city` from `location` only; `include_phone_location` opt-in as `phone_city`
- [ ] 4.4 Refuse agent `location` writes with a typed error; confirm no Apple mapping exists for either field so writeback cannot plan them

## 5. Prove and document
- [ ] 5.1 A test for every scenario in every delta; fixtures use 555-01xx numbers and `example.com`, and test countries use reserved or fictional values
- [ ] 5.2 Determinism test: the same store run twice gives identical Claims and no revision bump; shuffled input order gives identical output
- [ ] 5.3 Forget test: both fields erased; re-import after forget derives nothing
- [ ] 5.4 Log test: only counts are logged, never a place or a number
- [ ] 5.5 100% line and branch coverage of new and changed code; hermetic, no network
- [ ] 5.6 README and `contacts_guide`: the display rule and the "area code suggests" label
- [ ] 5.7 `openspec validate --all --strict`; ruff on touched files; quote the commit measured at
