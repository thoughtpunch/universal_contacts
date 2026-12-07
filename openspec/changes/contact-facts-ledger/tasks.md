# Tasks: Contact facts ledger

## 1. Decide
- [ ] 1.1 Owner answers the open questions (JSContact vendor prefix, `note_person`, `issuer_scoped` types)
- [ ] 1.2 Confirm the `stable-person-ids` interfaces (registry `contact_revision`, lineage as of a time, the split primitive writing `claim_allocations`, `claim_changed`) and the `vault-security` ones (`operation_receipts`, maintenance lock, forget cascade hook)

## 2. Schema
- [ ] 2.1 `claims` (FK registry, `kind`, empty-interval-legal CHECK, retraction-only trigger) and `claim_allocations` (no-update trigger); `TABLE_CATEGORIES` entries; migration idempotency test; no ledger revision or receipt table
- [ ] 2.2 Registry `contact_revision` bump in every Claim-write transaction
- [ ] 2.3 `directory_cards.fields_json`
- [ ] 2.4 Backfill under the maintenance lock: principal recovery (owner CLI corrections, Apple `directory_identifiers`, `mcp` → agent), unknown-origin rows as non-linkable evidence with per-label `migration_origin` review items and `ucontacts decide migration-origin`; rerun is a no-op; aggregates-only report
- [ ] 2.5 Rebuild test with `PRAGMA foreign_keys = ON`: Claims, allocations and registry revisions unchanged

## 3. Pure core
- [ ] 3.1 `is_linkable_key` in `normalization.py` (role mailboxes, placeholders, truncated and non-person LinkedIn/Facebook URLs, empty handles), used by every tenure-opening and locating path
- [ ] 3.2 `claims.py`: models, field registry, `HANDLE_SERVICE_MAP`, normalizers, `ClaimValueError`
- [ ] 3.3 Survivorship in the §3 order (known_at visibility → lineage and allocations at known_at → as_of applicability → supersession among applicable → rank; deny; retirement mask; authority before `PREF`); conflicts
- [ ] 3.4 Determinism and shuffled-order property tests; the disjoint-tenure, disjoint-supersession, pre-split read and same-instant scenarios
- [ ] 3.5 `link_key` (issuer-qualified `scoped_value`, `issuer_missing` fail-closed) and `key_status` (claimants counted first; shared → held → contested → unheld), exported for `agent-identity-api` blocking and scoring

## 4. Engine
- [ ] 4.1 `reconcile_tenure` from `key_status` (only `held` runs in `identifiers`; one contested review item per key) and its call sites (every Claim transition, merge, undo, split, forget, replay before attachment); a single-timeline agreement test (card, `lookup_identifier`, scoring, replay) through a second and third claimant
- [ ] 4.2 `update_contact` (atomic batch, CAS on the registry revision, receipts in `operation_receipts` returned before freshness checks, savepoint dry run, `operation_may_have_completed`, conflicts with a separately committed review candidate)
- [ ] 4.3 Authority stamping at each ingestion path; `promote_claim` CLI-only
- [ ] 4.4 Source Claims from card activation and change (retire only after a complete read) and from signals
- [ ] 4.5 Re-express `correct_person`, `add_identifier` and `assert_fact` (alias, relationship); `preferred_name` written only from the card
- [ ] 4.6 Forget contribution: lineage Claims, their allocations, inbound relationships, interval-scoped keys handed to the `vault-security` cascade; transferred-number test
- [ ] 4.7 `corrections` audit row and `claim_changed` per committed write

## 5. Reads, export, CLI
- [ ] 5.1 `get_card(as_of, known_at)`, `field_history`, `list_conflicts`, with `content_warning`
- [ ] 5.2 `vcard4.py` reader and writer (escaping, folding, `PID`/`CLIENTPIDMAP`); property-level round-trip test per `provenance` mode, a synthetic golden corpus, and the re-import-keeps-tier test; `jscontact.py`
- [ ] 5.3 CLI `card`, `claims`, `update` (`--deny`, `--yes`), `promote`, all with `--json`

## 6. Prove and document
- [ ] 6.1 A test for every scenario in the four deltas, using only `example.com` and `+1555-01xx` data
- [ ] 6.2 100% line and branch coverage of new and changed code (`pytest --cov --cov-branch`)
- [ ] 6.3 README (fact-rememberer, CLI); AGENTS.md invariants: agent Claims never link; one holder rule (`key_status`); issuer-qualified linkable keys; backfill never raises authority
- [ ] 6.4 `openspec validate --all --strict`; ruff on touched files; quote the commit measured at
