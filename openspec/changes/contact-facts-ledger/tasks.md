# Tasks: Contact facts ledger

## 1. Decide
- [ ] 1.1 Owner answers the open questions in proposal.md (MCP writes as `agent`, JSContact vendor prefix, `note_person`, trust-rank overrides)
- [ ] 1.2 Confirm the `stable-person-ids` interfaces this change consumes: `person_id`, the lineage CTE, and `claim_changed` emission

## 2. Schema and backfill
- [ ] 2.1 Additive DDL in `storage.py`: the `claims` table, its indexes and the retraction-only update trigger, `persons.contact_revision`, `directory_cards.fields_json`; migration idempotency test
- [ ] 2.2 Backfill from `identifiers`, `identity` corrections, `identifier_add` corrections and `owner_fact` alias/relationship rows, with `params.migrated_from`; a rerun is a no-op; synthetic-store fixture test
- [ ] 2.3 `reset_identity_projection` leaves `claims` untouched (test)

## 3. Claim model and survivorship (`claims.py`, pure)
- [ ] 3.1 `Claim`, `ContactFields` and `CardValue` Pydantic models (frozen, strict); field registry; per-field normalizers reusing `normalize_email`, `normalize_phone_e164` and `normalization.normalize`; `ClaimValueError`
- [ ] 3.2 Ranking, governing claim, denial, current-at-`as_of`, visibility at `known_at`, multi/single cardinality, `preferred`, `alternatives`, `basis`
- [ ] 3.3 Conflict derivation (the three kinds) and `list_conflicts`
- [ ] 3.4 Determinism test: the same claims twice give a byte-identical card; property test over shuffled claim order

## 4. Engine writes
- [ ] 4.1 `update_contact` with add/replace/retire/retract, atomic `BEGIN IMMEDIATE`, per-op results, `contact_revision`/ETag, `expected_revision` CAS, idempotency via `correction_idempotency_keys` with request digest, savepoint dry run, `operation_may_have_completed`
- [ ] 4.2 Hard-field path: `insert_identifier` for owner/source claims only; `identifier_held` conflict plus a `contact_claim` review candidate committed separately; `identifier_unavailable` for a forgotten holder
- [ ] 4.3 Owner retire calls `record_identifier_release`; owner retract writes a denial; later non-owner claims for a denied value are stored already retracted
- [ ] 4.4 `promote_claim` (owner only)
- [ ] 4.5 Re-express `correct_person`, `add_identifier` and `assert_fact` (alias, relationship) as claim writes; `persons.preferred_name` written only from the card projection; FTS refreshed
- [ ] 4.6 Source claims from activated directory cards (`fields_json`) and from projected signals; retire on disappearance; card deletion retires its claims
- [ ] 4.7 One `corrections` row (`claim_update`, claim IDs only) and one `claim_changed` event per committed write; contact revision bump on merge, undo and split

## 5. Reads, forget, export
- [ ] 5.1 `get_card(as_of, known_at)`, `field_history`; contact text marked untrusted
- [ ] 5.2 Forget purges lineage claims; writes refuse forgotten lineages; unforget does not restore
- [ ] 5.3 vCard 4.0 exporter in `file_contacts.py` with `provenance=none|pid|full` and `exclude_asserted_by`; vobject round-trip test
- [ ] 5.4 `jscontact.py` (RFC 9553/9982) with stable map keys and vendor-prefixed provenance

## 6. Surfaces
- [ ] 6.1 MCP: `update_contact` (`observe` family, agent writer), `get_card`, `field_history`, `list_conflicts`; `promote_claim` hidden unless `review` is enabled; responses under 12,000 characters
- [ ] 6.2 CLI: `claims`, `card`, `history --field`, `promote`, `update` (owner writer), all with `--json`
- [ ] 6.3 `health` reports any owner or source hard claim without a matching tenure

## 7. Prove and document
- [ ] 7.1 Scenario tests for every scenario in the four spec deltas, using only `example.com` / `+1555-01xx` data
- [ ] 7.2 100% line and branch coverage for `claims.py`, `jscontact.py` and the new engine and storage paths (`pytest --cov --cov-branch`)
- [ ] 7.3 Update README (fact-rememberer section, CLI and MCP reference), AGENTS.md (claims invariant: agent claims never link or merge; forget purges claims), and the ROADMAP role row
- [ ] 7.4 `openspec validate --all --strict`; `uv run ruff check` on touched files; quote the commit measured at
