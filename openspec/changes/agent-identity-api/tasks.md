# Tasks

## 0. Preconditions
- [ ] 0.1 `person-id-registry`, `vault-authorization-and-receipts`, `vault-forget-erasure`, `linkable-keys-and-holder-rule`, `location-enrichment` and `name-folding-and-scorer-v3` archived
- [ ] 0.2 Before archive, reconcile the MODIFIED "Hard-identifier auto-merge and ambiguity fail-closed" block with the text `0b close-out`, `owner-bridge-review` and `linkable-keys-and-holder-rule` left in that requirement (ordered archive rehearsal)

## 1. Retrieval
- [ ] 1.1 Query parsing (`AttributeQuery`, reference classification, `<name> from|at <org>` split, `include_phone_location`), `InvalidQueryError`
- [ ] 1.2 `identity_name_keys` from 7a's key functions (`native`, `ordered`, `reversed`, `folded`, `mononym`, `alias`)
- [ ] 1.3 `identity_attribute_keys`: `given@org`, `surname@org`, `given@domain`, `given@city`, `surname@city`; city keys from surviving `location` claim localities only
- [ ] 1.4 `phone_location` opt-in: matched at query time from row 5's read model as matched field `phone_location`, never a `given@city` row, never a `CITY` match-key token
- [ ] 1.5 Derived tables: `TABLE_CATEGORIES` derived, rebuild with the projection and the staged rebuild, same-transaction updates on claim, merge, undo, split and forget, cleared by projection reset
- [ ] 1.6 Register `identity_api.purge_forgotten_index` in `vault-forget-erasure`'s purger registry
- [ ] 1.7 FTS recall path; `resolution.block_candidates` shared with activation; 200-candidate cap
- [ ] 1.8 `matched_fields`, `needed_to_disambiguate`; `FrequencyTables`/shared-value cache keyed on `PRAGMA data_version`

## 2. Judgment
- [ ] 2.1 `matching.LIKELY_SAME_THRESHOLD = 0.95`
- [ ] 2.2 Level precedence (D4): `reference_binding` assertion kind (owner only), band value with `band_source`, `probability` null unless validated, `review_eligible` independent; match key; Explanation
- [ ] 2.3 `resolve` status over all candidates, calibrated-only scored `resolved`, ranking, limit, size cap
- [ ] 2.4 `compare` with virtual records and `next_action`

## 3. Linking and review
- [ ] 3.1 Contested pair → `different`/`conflict`/`held` from 3b's `key_status`; locate only on `held` keys
- [ ] 3.2 `review.list_review_items` with held, contested, bridge-card, opaque-stub and `observe_bridge` items included by default, `min_level` opt-in
- [ ] 3.3 Opaque stubs review-only (MODIFIED scenario)
- [ ] 3.4 `observe`: locate via held keys, agent claims through `update_contact`, `held`, `if_unmatched`, duplicate guard, `unapplied`, receipts via row 2b's `operation_receipts`

## 4. Explanations and tokens
- [ ] 4.1 `how` and `why`
- [ ] 4.2 `identity_api.verify_binding` registered with row 2b's decision path; recompute under `BEGIN IMMEDIATE`; `StaleDecisionError` on any change; `reject_merge` token; `explain_match` `review_token`
- [ ] 4.3 `identity_api.SCHEMAS` (query and result JSON schema, incl. `include_phone_location` and `matched_fields`) for `agent-mcp-surface-v1`

## 5. Tests (synthetic only; 100% line and branch coverage of new and changed modules)
- [ ] 5.1 Each D4 row incl. veto over shared key, contested over agreement, binding with and without competitors, alias without binding is scored, calibrated band below 0.20 with `review_eligible` true, `probability` null when unvalidated
- [ ] 5.2 Retrieval: Bob from Acme (string and structured), Bob in Denver via `location`, Bob linked to Denver only by `phone_location` absent by default and present with `include_phone_location` as `phone_location`, mononym, family-first, native script, reversed two-token, compound surname, 2-character CJK name, forgotten dropped
- [ ] 5.3 Derived tables: rebuild equals incremental state, projection reset clears them, forget purges them in the forget transaction, no value absent from a claim or name variant
- [ ] 5.4 `resolve` statuses, runner-up beyond `limit`, uncalibrated `likely_same` → `ambiguous`, candidates on abstention, determinism and read-only
- [ ] 5.5 `compare` symmetry, virtual non-write, every `next_action`
- [ ] 5.6 `observe`: agent values never tenure, survive replay without authority, `held`, default no-mint, duplicate guard, forget/refusal indistinguishable, receipt replay and `idempotency_key_reused`
- [ ] 5.7 Contested and unheld scenarios against 3b's rule; opaque stub queued not merged; review listing includes held items below `possibly_same`
- [ ] 5.8 Tokens: stale after value, `key_status` or model change; no commit without delegation (format, TTL and error order tested in `vault-authorization-and-receipts`)
- [ ] 5.9 `how` basis and paging; `why` reasons

## 6. Docs
- [ ] 6.1 README: Identity API, retrieval (incl. city and the `phone_location` opt-in), levels, authority of agent evidence, tokens
- [ ] 6.2 AGENTS.md: layout line; invariant 2 points to 3b's holder rule and states agent authority
- [ ] 6.3 `openspec validate --all --strict`
