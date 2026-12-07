# Tasks: Location enrichment (row 5)

## 1. Prerequisites
- [ ] 1.1 Confirm rows 1a, 2c, 3a and 4a are archived first
- [ ] 1.2 Owner answers the open question (per-person suppression of `phone_location`)

## 2. Schema and pure core
- [ ] 2.1 Enable `location` and `phone_location` in the `claims.py` field registry; tier-guard trigger (`location` ∈ owner/source; `phone_location` = inferred) with no table rebuild; migration idempotency test
- [ ] 2.2 `location.py`: value shapes, `value_normalized`, country-text→code table built from phonenumbers, `zoneinfo` TZ validation
- [ ] 2.3 `derive()` per design §4 table, NANP locality parse, time zones, confidence table, `rule_version`; extract the shared lookup from `local_heuristics.py`
- [ ] 2.4 Conflict detection by level, halved confidence, person-level summary listing distinct values
- [ ] 2.5 `best_location()` display rule and labels (including country-only)

## 3. Ingest
- [ ] 3.1 For each `address` source Claim from row 4a's importers, write the `location` Claim (basis `card_address`, `address_claim_id`) in the same transaction; retire it with its address; fixtures over mocked Apple contacts and vCard `ADR`
- [ ] 3.2 `file_contacts.py`: vCard `TZ` → timezone / `utc_offset`; other values dropped and counted
- [ ] 3.3 Ingest hook: re-derive a person in the transaction that changes their phone Claims

## 4. Command and read model
- [ ] 4.1 `ucontacts enrich location` (dry run default, `--yes`, `--person`, `--json`), aggregate plan output, stale-`rule_version` sweep
- [ ] 4.2 Engine read model: `location`, `phone_location`, `best_location` on `get_card` with basis, confidence and tier
- [ ] 4.3 Refuse agent `location` writes in `update_contact` with a typed error; test that `apple_mapping.py` has no entry for either field

## 5. Prove and document
- [ ] 5.1 A test for every scenario in every delta; fixtures use 555-01xx numbers and `example.com`, and test countries use reserved or fictional values
- [ ] 5.2 Determinism test: the same store run twice gives identical Claims and no revision bump; shuffled input order gives identical output
- [ ] 5.3 Forget test: both fields erased; re-import after forget derives nothing
- [ ] 5.4 Log test: only counts are logged, never a place or a number
- [ ] 5.5 100% line and branch coverage of new and changed code; hermetic, no network
- [ ] 5.6 README: the display rule and the "area code suggests" label (the `contacts_guide` wording is row 9a's)
- [ ] 5.7 `openspec validate --all --strict`; ruff on touched files; quote the commit measured at
