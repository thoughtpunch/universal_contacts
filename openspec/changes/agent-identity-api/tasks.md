# Tasks

## 1. Scorer and shared identifiers
- [ ] 1.1 `matching.LIKELY_SAME_THRESHOLD = 0.95`; `PersonEvidence.domains` compared only at domain levels; regression test that empty `domains` leaves every existing score byte-identical
- [ ] 1.2 `FrequencyTables.shared_values` and `MatchModel.shared_identifier_min_holders = 3`; `email.shared_identifier` / `phone.shared_identifier` neutral lines; `MODEL_VERSION = "fs-2026.12-3"`
- [ ] 1.3 Shared-value detection in `resolution.py` (role mailbox, contradicting-holder count over `directory_identifiers` and all `identifiers` intervals, owner assertions); excluded from hard links and `_block_keys`
- [ ] 1.4 `assert_fact` kinds `identifier_shared` / `identifier_personal` through the corrections store
- [ ] 1.5 `find_duplicate_groups` lists people merged on a now-shared value

## 2. Identity API (`identity_api.py`)
- [ ] 2.1 Query parsing (`AttributeQuery`, reference classification), `InvalidQueryError`
- [ ] 2.2 Evidence sufficiency rule
- [ ] 2.3 `resolution.block_candidates` shared with activation's anchor blocking
- [ ] 2.4 Level mapping, match key, Explanation, response size cap with `truncated`
- [ ] 2.5 `resolve`: candidates, ranking, status rules, `limit`
- [ ] 2.6 `compare`: virtual records, `next_action`, symmetry
- [ ] 2.7 `observe`: hard link, bridge refusal, create-and-queue, `insufficient_evidence`, `unapplied`, `if_exists`, idempotency via `correction_idempotency_keys`, source validation, context note; agent claims through `contact-facts-ledger` when present
- [ ] 2.8 `how` and `why` from merge events and pre-merge snapshots

## 3. Review tokens
- [ ] 3.1 `review_token` over candidate, recomputed reasons, shared status, merge state, forget epoch; returned by `explain_match` (plus `confirmation_token` alias)
- [ ] 3.2 `confirm_candidate_merge` and `reject_merge(candidate_id, *, review_token)` recheck under `BEGIN IMMEDIATE`; `StaleReviewError`
- [ ] 3.3 CLI and MCP callers of accept/reject pass the token (no new tools; renames belong to `agent-mcp-surface-v1`)

## 4. Tests (synthetic data only; 100% line and branch coverage of every touched module)
- [ ] 4.1 Level mapping table: one test per row, including the exact-full-name floor and the all-zero `insufficient_evidence` row
- [ ] 4.2 `resolve`: each status, the margin rule, two `same` candidates, unique exact name → `ambiguous`, owner alias → `resolved`, ranking ties, limit cap, truncation
- [ ] 4.3 Determinism (same query twice → identical JSON) and read-only (`total_changes` unchanged) for `resolve`, `compare`, `how`, `why`
- [ ] 4.4 Forget: forgotten email response equals unknown email response; `how`/`why`/`compare` raise as for unknown; `observe` `unapplied` reason identical for forgotten and fail-closed values
- [ ] 4.5 Blocking parity: for seeded synthetic stores, every pair `generate_name_collision_merge_candidates` queues is a scored `resolve` candidate when one side is posed as a query
- [ ] 4.6 `compare` symmetry, virtual-record non-write, every `next_action`
- [ ] 4.7 `observe`: each status, bridge refusal queues `observe_bridge`, idempotency replay and conflict, `if_exists="error"`, source validation, preferred name unchanged
- [ ] 4.8 Shared identifiers: three contradicting holders demote, two keep today's quarantine, role mailbox, owner overrides both ways, past merge flagged not undone, version-only difference when no shared value
- [ ] 4.9 Review tokens: stale after identifier added, name added, value shared, model version change; recheck under lock (precondition race test); reject requires token
- [ ] 4.10 `how` paging and basis derivation; `why` for each `not_merged_because`

## 5. Docs
- [ ] 5.1 README: Matching section (levels, match key, shared identifiers, review tokens) and an "Identity API" section; MCP section notes the token change
- [ ] 5.2 AGENTS.md layout line for `identity_api.py`; invariant 2 mentions shared-identifier demotion
- [ ] 5.3 `openspec validate agent-identity-api --strict` and `openspec validate --all --strict` pass
