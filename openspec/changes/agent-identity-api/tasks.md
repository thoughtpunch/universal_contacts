# Tasks

## 1. Retrieval
- [ ] 1.1 Query parsing (`AttributeQuery`, reference classification, `<name> from|at <org>` split), `InvalidQueryError`
- [ ] 1.2 Derived name index (`native`, `ordered`, `folded`, `mononym`, `alias`) rebuilt with the projection
- [ ] 1.3 Attribute index (`given@org`, `given@domain`, `given@city`, `surname@org`) from identifiers and claims
- [ ] 1.4 FTS recall path over `persons_fts` and name variants; `resolution.block_candidates` shared with activation; 200-candidate cap
- [ ] 1.5 `matched_fields`, `needed_to_disambiguate`; `FrequencyTables`/shared-value cache keyed on `PRAGMA data_version`
- [ ] 1.6 Measure ICU `Any-Latin; Latin-ASCII`, `anyascii` and `unidecode` on Greek, Cyrillic, Arabic and unspaced CJK fixtures; pick by the D3 rule; record the result in the design

## 2. Judgment
- [ ] 2.1 `LIKELY_SAME_THRESHOLD`, ordered-token exact comparison, `fs-2026.12-3`
- [ ] 2.2 Level precedence (D4) incl. alias binding rule and `review_eligible` floor; match key; Explanation
- [ ] 2.3 `resolve` status over all candidates, calibrated-only scored `resolved`, ranking, limit, size cap
- [ ] 2.4 `compare` with virtual records and `next_action`

## 3. Identifiers and linking
- [ ] 3.1 Contested-on-second-claimant hold (`contested_identifier`), sequential vs concurrent, issuer scope
- [ ] 3.2 Shared values (role mailbox, three concurrent holders, owner assertions) with weight `0`
- [ ] 3.3 Bridge hold on every ingest path (with the ROADMAP item 0 rule); opaque stubs review-only
- [ ] 3.4 `observe`: locate via linkable keys, agent claims through `update_contact`, `held`, `if_unmatched`, duplicate guard, `unapplied`, receipts via the shared store

## 4. Explanations and tokens
- [ ] 4.1 `how` and `why`
- [ ] 4.2 Signed, expiring review tokens; commit check order; `reject_merge` token; `explain_match` `review_token`
- [ ] 4.3 `identity_api.SCHEMAS` (query and result JSON schema) for `agent-mcp-surface-v1`

## 5. Tests (synthetic only; 100% line and branch coverage of touched modules)
- [ ] 5.1 Each D4 row incl. veto over shared key, contested over agreement, alias with and without competitors
- [ ] 5.2 Retrieval: Bob from Acme (string and structured), mononym, family-first, native script, cross-script folded key bound, forgotten dropped
- [ ] 5.3 `resolve` statuses, runner-up beyond `limit`, uncalibrated `likely_same` → `ambiguous`, candidates on abstention, determinism and read-only
- [ ] 5.4 `compare` symmetry, virtual non-write, every `next_action`
- [ ] 5.5 `observe`: agent values never tenure, survive replay without authority, `held`, default no-mint, duplicate guard, forget/refusal indistinguishable, receipt replay and `idempotency_key_reused`
- [ ] 5.6 Contested/shared/issuer scenarios; bridge hold on ingest, activation and replay; opaque stub queued not merged
- [ ] 5.7 Tokens: each error in order, expiry with injected clock, stale after value/key status/model change, no commit without delegation
- [ ] 5.8 `how` basis and paging; `why` reasons

## 6. Docs
- [ ] 6.1 README: Identity API, retrieval, levels, authority of agent evidence, tokens
- [ ] 6.2 AGENTS.md: layout line; invariant 2 covers contested/shared keys and agent authority
- [ ] 6.3 `openspec validate --all --strict`
