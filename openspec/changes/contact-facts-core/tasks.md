# Tasks: Contact facts core (row 3a)

## 1. Decide
- [ ] 1.1 Owner answers the open question (`note_person`)
- [ ] 1.2 Confirm rows 1a, 1b, 2a, 2b, 2c are archived first; confirm their interfaces (registry `contact_revision`, lineage as of a time, the split primitive's hook point, the change-event writer, `operation_receipts`, maintenance lock, `FORGET_PURGERS`, tombstone step)

## 2. Schema
- [ ] 2.1 `claims` (FK registry, field CHECK incl. `location`/`phone_location`, `kind`, empty-interval-legal CHECK, retraction-only trigger); `TABLE_CATEGORIES`; migration idempotency test
- [ ] 2.2 `claim_allocations` (sole owner; no-update trigger; `LOG_APPEND`); test that no other module defines it
- [ ] 2.3 Registry `contact_revision` bump in every Claim-write transaction
- [ ] 2.4 `directory_cards.fields_json`, covered by `content_digest`
- [ ] 2.5 Rebuild test with `PRAGMA foreign_keys = ON`: Claims, allocations and registry revisions unchanged

## 3. Pure core
- [ ] 3.1 `claims.py`: models, field registry (location fields reserved, `field_not_enabled`), `HANDLE_SERVICE_MAP` with `issuer_scoped`, normalizers, `ClaimValueError`, `SOURCE_TRUST_RANK`
- [ ] 3.2 Survivorship in the design §3 order; deny; retirement mask; authority before `PREF`; conflicts
- [ ] 3.3 Determinism and shuffled-order property tests; disjoint-tenure, disjoint-supersession, pre-split read and same-instant scenarios

## 4. Engine
- [ ] 4.1 `update_contact` (atomic batch, CAS on the registry revision, receipts in `operation_receipts` returned before freshness checks, savepoint dry run, `operation_may_have_completed`, `identifier_held`/`identifier_unavailable` with a separately committed review candidate)
- [ ] 4.2 Authority stamping at each existing ingestion path; owner/source hard Claims open tenure through the existing writer, agent/inferred never; `promote_claim` CLI-only
- [ ] 4.3 Source Claims from card activation and change (retire only after a complete read) and from signals
- [ ] 4.4 Re-express `correct_person`, `add_identifier` and `assert_fact` (alias, relationship) as Claim writes
- [ ] 4.5 `preferred_name` projection from the card (design §4); tests for owner > source > inferred and for placeholders
- [ ] 4.6 Split step: `preview_split` lists tied and ambiguous Claims; commit requires `move_claims`/`keep_claims`, appends allocations
- [ ] 4.7 Forget: register the `claims` and `claim_allocations` purgers in `FORGET_PURGERS`; pass interval-scoped keys to the tombstone step; transferred-number test
- [ ] 4.8 `corrections` audit row and `claim_changed` per committed write

## 5. Backfill
- [ ] 5.1 Backfill under the maintenance lock: principal recovery (owner CLI corrections, Apple `directory_identifiers`, `mcp` → agent), unknown origin as evidence, agent-only tenures closed; rerun is a no-op; aggregates-only report
- [ ] 5.2 `migration_origin` review items per label; `ucontacts migrate origin <label> --as source:<adapter>|agent [--yes] [--json]`; MCP preview-only test

## 6. Reads and CLI
- [ ] 6.1 `get_card(as_of, known_at)`, `field_history`, `list_conflicts`
- [ ] 6.2 CLI `card`, `claims`, `update` (`--deny`, `--yes`), `promote`, all with `--json`

## 7. Prove and document
- [ ] 7.1 A test for every scenario in the three deltas, using only `example.com` and `+1555-01xx` data
- [ ] 7.2 100% line and branch coverage of new and changed code (`pytest --cov --cov-branch`)
- [ ] 7.3 README (fact-rememberer, CLI); AGENTS.md invariants: agent Claims never link; backfill never raises authority; `claim_allocations` has one owner
- [ ] 7.4 `openspec validate --all --strict`; ruff on touched files; quote the commit measured at
