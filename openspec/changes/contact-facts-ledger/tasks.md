# Tasks: Contact facts ledger

## 1. Decide
- [ ] 1.1 Owner answers the open questions (JSContact vendor prefix, `note_person`, receipt retention)
- [ ] 1.2 Confirm the `stable-person-ids` interfaces: `person_id_registry`, lineage as of a time, the merge/undo/split hooks for revision bumps, `claim_changed`

## 2. Schema
- [ ] 2.1 `claims` (FK registry, `kind`, empty-interval-legal CHECK, retraction-only trigger) and `contact_revisions`; `TABLE_CATEGORIES` entries; migration idempotency test
- [ ] 2.2 Rebuild `correction_idempotency_keys` with `(endpoint, principal, idempotency_key)` and `request_digest`; 30-day prune
- [ ] 2.3 `directory_cards.fields_json`
- [ ] 2.4 Backfill with `migrated_from`; non-linkable rows migrated with `linkable = false`; rerun is a no-op
- [ ] 2.5 Rebuild test with `PRAGMA foreign_keys = ON`: Claims and revisions unchanged

## 3. Pure core
- [ ] 3.1 `is_linkable_key` in `normalization.py` (role mailboxes, placeholders, truncated and non-person LinkedIn/Facebook URLs, empty handles), used by every tenure-opening and locating path
- [ ] 3.2 `claims.py`: models, field registry, `HANDLE_SERVICE_MAP`, normalizers, `ClaimValueError`
- [ ] 3.3 Survivorship in the §3 order (known_at visibility → lineage at known_at → as_of applicability → rank; deny; retirement mask; authority before `PREF`); conflicts
- [ ] 3.4 Determinism and shuffled-order property tests; the disjoint-tenure and same-instant scenarios

## 4. Engine
- [ ] 4.1 `reconcile_tenure` and its call sites (every Claim transition, merge, undo, split, forget, replay before attachment); a single-timeline agreement test (card, `lookup_identifier`, replay)
- [ ] 4.2 `update_contact` (atomic batch, CAS, principal-scoped idempotency returning the receipt before freshness checks, savepoint dry run, `operation_may_have_completed`, conflicts with a separately committed review candidate)
- [ ] 4.3 Authority stamping at each ingestion path; `promote_claim` CLI-only
- [ ] 4.4 Source Claims from card activation and change (retire only after a complete read) and from signals
- [ ] 4.5 Re-express `correct_person`, `add_identifier` and `assert_fact` (alias, relationship); `preferred_name` written only from the card
- [ ] 4.6 Forget contribution: lineage Claims, inbound relationships, receipts, interval-scoped keys handed to the `vault-security` cascade; transferred-number test
- [ ] 4.7 `corrections` audit row and `claim_changed` per committed write

## 5. Reads, export, CLI
- [ ] 5.1 `get_card(as_of, known_at)`, `field_history`, `list_conflicts`, with `content_warning`
- [ ] 5.2 `vcard4.py` serializer (escaping, folding, `PID`/`CLIENTPIDMAP`) plus golden-file tests; `jscontact.py`
- [ ] 5.3 CLI `card`, `claims`, `update` (`--deny`, `--yes`), `promote`, all with `--json`

## 6. Prove and document
- [ ] 6.1 A test for every scenario in the four deltas, using only `example.com` and `+1555-01xx` data
- [ ] 6.2 100% line and branch coverage of new and changed code (`pytest --cov --cov-branch`)
- [ ] 6.3 README (fact-rememberer, CLI); AGENTS.md invariants: agent Claims never link; one entitlement rule; linkable keys
- [ ] 6.4 `openspec validate --all --strict`; ruff on touched files; quote the commit measured at
