# Tasks

## 1. Retrieval
- [ ] 1.1 Query parsing (`AttributeQuery`, reference classification, `<name> from|at <org>` split), `InvalidQueryError`
- [ ] 1.2 Derived name index (`native`, `ordered`, `folded`, `mononym`, `alias`) rebuilt with the projection
- [ ] 1.3 Attribute index (`given@org`, `given@domain`, `given@city`, `surname@org`) from identifiers and claims
- [ ] 1.4 FTS recall path over `persons_fts` and name variants; `resolution.block_candidates` shared with activation; 200-candidate cap
- [ ] 1.5 `matched_fields`, `needed_to_disambiguate`; `FrequencyTables`/shared-value cache keyed on `PRAGMA data_version`
- [ ] 1.6 Replace `unidecode` with `anyascii` in `pyproject.toml`, `name_utils` and `matching`; regression-check retrieval recall on Greek, Cyrillic, Arabic and unspaced CJK fixtures (drop > 0.02 blocks); a test asserts no module imports `unidecode`
- [ ] 1.7 Compound surnames (every non-suffix token after the given name), per-token surname keys, reversed two-token `ordered` key (`name_order_swapped`), short non-Latin names in `clean_display_name`

## 2. Judgment
- [ ] 2.1 `LIKELY_SAME_THRESHOLD`, ordered-token exact comparison, `compound_surname_partial` level, `fs-2026.12-3`
- [ ] 2.2 Level precedence (D4): `reference_binding` assertion kind (owner only), band value (calibrated if validated, else raw) with `band_source`, `probability` null unless validated, `review_eligible` independent of level; match key; Explanation
- [ ] 2.3 `resolve` status over all candidates, calibrated-only scored `resolved`, ranking, limit, size cap
- [ ] 2.4 `compare` with virtual records and `next_action`

## 3. Identifiers and linking
- [ ] 3.1 Read the ledger's holder rule: contested pair → `different`/`conflict`/`held`; no quarantine stub in `_resolve_blocked_hard`
- [ ] 3.2 Unheld or non-linkable values are not blocking keys and score `shared_identifier` with weight `0`; handles agree only when the ledger makes them comparable
- [ ] 3.3 `review.list_review_items` with held/contested items included by default, `min_level` opt-in
- [ ] 3.4 Bridge hold on every ingest path (with the ROADMAP item 0 rule); opaque stubs review-only
- [ ] 3.5 `observe`: locate via linkable keys, agent claims through `update_contact`, `held`, `if_unmatched`, duplicate guard, `unapplied`, receipts via the shared store

## 4. Explanations and tokens
- [ ] 4.1 `how` and `why`
- [ ] 4.2 Identity token binding over the `vault-security` token format; `stale_review` recompute under `BEGIN IMMEDIATE`; `reject_merge` token; `explain_match` `review_token`
- [ ] 4.3 `identity_api.SCHEMAS` (query and result JSON schema) for `agent-mcp-surface-v1`

## 5. Tests (synthetic only; 100% line and branch coverage of touched modules)
- [ ] 5.1 Each D4 row incl. veto over shared key, contested over agreement, binding with and without competitors, exact alias without binding is scored, calibrated band below 0.20 with `review_eligible` true, `probability` null when unvalidated
- [ ] 5.2 Retrieval: Bob from Acme (string and structured), mononym, family-first, native script, cross-script folded key bound, compound surname, 2-character CJK name, forgotten dropped
- [ ] 5.3 `resolve` statuses, runner-up beyond `limit`, uncalibrated `likely_same` → `ambiguous`, candidates on abstention, determinism and read-only
- [ ] 5.4 `compare` symmetry, virtual non-write, every `next_action`
- [ ] 5.5 `observe`: agent values never tenure, survive replay without authority, `held`, default no-mint, duplicate guard, forget/refusal indistinguishable, receipt replay and `idempotency_key_reused`
- [ ] 5.6 Contested/unheld/issuer scenarios against the ledger rule; no stub person created; bridge hold on ingest, activation and replay; opaque stub queued not merged; review listing includes held items below `possibly_same`
- [ ] 5.7 Tokens: stale after value/holder status/model change, no commit without delegation (format, TTL and error order tested in `vault-security`)
- [ ] 5.8 `how` basis and paging; `why` reasons

## 6. Docs
- [ ] 6.1 README: Identity API, retrieval, levels, authority of agent evidence, tokens
- [ ] 6.2 AGENTS.md: layout line; invariant 2 points to the ledger's holder rule and states agent authority
- [ ] 6.3 `openspec validate --all --strict`
