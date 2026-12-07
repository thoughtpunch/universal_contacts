# Design: Agent Identity API

## Context (what the code does today, plus earlier rows)

- `PeopleEngine.find_person(reference)` handles an email (email, then calendar email), a
  canonical-ID prefix and a phone. `resolve_reference` falls back to an exact preferred name,
  observed name variant or owner alias, raising `PersonNotFoundError` or
  `AmbiguousReferenceError`. It never says how sure it is.
- `lookup_person` tries every identifier type, then names, up to five unexplained hits.
  `search` is an FTS5 prefix phrase over `persons_fts` extended with name variants.
- `matching.score_pair` is the only scorer; after `name-folding-and-scorer-v3` it is model
  `fs-2026.12-3`, folds with `anyascii`, and reads the holder rule. `REVIEW_THRESHOLD = 0.20`
  and the exact-full-name exception decide review. There is no 0.95 band today:
  `LIKELY_SAME_THRESHOLD` is a **new** agent decision threshold, validated by
  `identity-eval-and-calibration`.
- Opaque handle stubs are **review-only**: `_queue_name_stub_candidates` queues them with
  `force=True` and never merges. The canonical "stub collapse" scenario is wrong and is
  corrected here.
- There is **no `city` claim**. `location-enrichment` (row 5) stores the owner- or
  source-stated `location` claim and a derived `phone_location` guess ("area code suggests …")
  and exposes both through the engine read model; it builds no index.

`PeopleEngine.resolve(identifier)` is the `PersonResolver` protocol method and stays. The new
verbs live in `identity_api.py` as functions taking the engine (the `same_person.py` pattern).

## Decisions

### D1. Query shape

```
Query = str | AttributeQuery
AttributeQuery = { names, emails, phones, handles[{type, value, issuer?}], org,
                   email_domain, city, context_note }
resolve/compare options: include_phone_location: bool = False
```

A reference string is classified as `find_person` does (person ID via `person-id-registry`'s
`resolve_person_id`, email, phone). Otherwise one narrow pattern is split:
`<name> (from|at|@) <org-or-domain>` becomes `names` plus `org` (or `email_domain` when it has
a dot). Anything else is `names=[ref]` and also an FTS phrase. `city` is a query field matched
against stated locations (D2.3). Values use the storage normalizers. Empty queries, unknown
handle types or more than 20 values raise `InvalidQueryError`. `context_note` is never scored.

### D2. Retrieval (recall) is separate from judgment

Candidates are the union, deduplicated and capped at 200 before scoring, of:

1. **Linkable keys**: `storage.find_live_people_by_lookup_identifier` over the lookup-equivalent
   key family at `now`. Only `held` keys under `linkable-keys-and-holder-rule` count; agent
   claims never do.
2. **Name index** (`identity_name_keys`), built from preferred names, name variants and name
   claims with 7a's functions: `native`, `ordered`, `reversed` (two-token names,
   `matched_fields: name_order_swapped`), `folded` (≤ 3), `mononym` (exact single-token query
   only), `alias` (owner aliases, exact).
3. **Attribute index** (`identity_attribute_keys`): `given@org`, `surname@org` from org
   identifiers and org/title claims; `given@domain` from email domains of held mailboxes;
   `given@city`, `surname@city` from the **locality of each surviving `location` claim**
   (row 5's read model). When the caller passes `include_phone_location: true`, the
   locality of each `phone_location` value is also matched, at query time from the read model,
   as a separate key family whose matched field is `phone_location`; it never writes
   `given@city` rows and never adds `CITY` to a `match_key`. Without the flag a person linked
   to the city only by `phone_location` is not a candidate.
4. **FTS** over `persons_fts` and name variants as a recall fallback (prefix phrase, at most
   50 hits).
5. The review queue's blocking keys through a new `resolution.block_candidates(evidence,
   tables)` shared with activation, so `resolve` sees every pair the queue could.

Each candidate records `matched_fields` (`email`, `phone`, `handle`, `name_native`,
`name_ordered`, `name_order_swapped`, `name_folded`, `mononym`, `alias`, `given_name`,
`surname`, `org`, `domain`, `city`, `phone_location`, `fts`). Forgotten people are removed
before scoring and never named. Recall@20 and p95 latency are gated by
`identity-eval-and-calibration` on `synthetic-10k`; `FrequencyTables` and shared values are
cached per connection keyed on `PRAGMA data_version`.

### D2a. Derived index tables, rebuild and forget

`identity_name_keys(person_id, kind, key, source_claim_id)` and
`identity_attribute_keys(person_id, kind, key, source_claim_id)` are **derived**: categorized
as derived in `PeopleDB.TABLE_CATEGORIES`, rebuilt inside the projection rebuild (and the
staged rebuild of `staged-rebuild-and-feed`), updated in the same transaction as every claim,
merge, undo, split and forget that changes their inputs, and cleared by a projection reset.
They hold no value that is not already in a claim or name variant. A purger,
`identity_api.purge_forgotten_index`, is registered in `vault-forget-erasure`'s purger registry
and deletes every row of a forgotten lineage in the forget transaction. The tables and their
reset are a `universal-schema` delta.

### D3. Names

Name keys and scorer behaviour (native script, written order, reversed two-token key, compound
surnames, short non-Latin names, folded-only cap) are `name-folding-and-scorer-v3`'s. This
change only indexes and retrieves by them.

### D4. Judgment: Match level, first match wins (owned here)

| # | Condition | Level | Basis | probability |
|---|---|---|---|---|
| 1 | Standing owner veto between the two (`merge_veto`, `veto_pairs`, `not_same`) | `different` | `owner` | `null` |
| 2 | 3b's `key_status` marks a hard value between them `contested` | `different` | `conflict` | `null` |
| 3 | Already one person, or one `held` linkable key of one locates the other | `same` | `identifier` | `null` |
| 4 | An explicit owner reference binding (`assert_fact(kind="reference_binding", value=<reference>)`, CLI, owner only) matches the normalized query, and no other candidate matched on a name, alias or key | `same` | `owner` | `null` |
| 5 | band value ≥ `0.95` | `likely_same` | `scored` | see below |
| 6 | band value ≥ `0.20`, or the scorer's exact-full-name exception | `possibly_same` | `scored` | see below |
| 7 | any evidence line with non-zero weight | `unlikely_same` | `scored` | see below |
| 8 | otherwise | `insufficient_evidence` | `insufficient` | `null` |

An owner alias, however exact, is never a binding. The **band value** is the calibrated
probability when the pair's population is validated by `identity-eval-and-calibration`, and
the raw posterior otherwise (`band_source: calibrated | raw`). A scored answer always carries
`raw_posterior`, `calibrated`, `band_source`, `review_eligible` and `model_version`;
`probability` is the calibrated value for a validated population and **`null` otherwise**.
Until `identity-eval-and-calibration` ships its map, every population is unvalidated.

`review_eligible` is computed independently of the level, from the raw posterior
(`matching.reaches_review`), and is the only thing that decides queue eligibility.

### D5. `resolve` status

Status is decided over **all** scored candidates, before `limit` is applied.

| Status | Rule |
|---|---|
| `resolved` | exactly one `same` and no contested candidate for the same key; or the top is `likely_same` with `calibrated: true`, and no other candidate is `review_eligible` or has a band value ≥ 0.20 |
| `ambiguous` | otherwise, at least one candidate at `possibly_same` or better, or `review_eligible` |
| `insufficient_evidence` | the query alone cannot support a judgment (no linkable key, no full name; e.g. "Bob from Acme", "Bob in Denver", a mononym) |
| `not_found` | otherwise |

Candidates are **returned on every status**, ranked by level, then band value, then number of
matched fields, then `person_id`; `limit` 5 default, 20 max. `insufficient_evidence` lists the
people matching every supplied field. Each response carries `needed_to_disambiguate`: the
fields absent from the query that differ among the top candidates (`surname`, `email`, `phone`,
`org`, `city`), in that order. Responses stay under 12,000 characters, trimming reasons before
candidates (`truncated: true`).

### D6. Holder rule is 3b's; this change reads it

`linkable-keys-and-holder-rule` owns `is_linkable_key`, `link_key` and `key_status`
(`shared | held | contested | unheld`). Scoring reads it through 7a. Judgments here:

- a `contested` pair reads `different` / `conflict` and `next_action: held`;
- only `held` keys locate (D2.1, D8.1).

The bridge hold (a record whose keys touch two live people is held, one item per card) is
owned by `0b close-out` and `owner-bridge-review`; `observe` applies the same hold (D8.1). A
past merge on a value that later became `shared` is flagged `merged_on_shared_identifier` by
`how`; nothing is undone automatically.

### D6a. Review listing includes held cases

`review.list_review_items(engine, *, min_level=None, cursor=None, limit=20)` is the engine
listing that `agent-mcp-surface-v1` and `cli-json-parity` page through. By default it returns
every open item — `review_eligible` candidates, contested pairs, `owner-bridge-review` card
items, opaque-stub pairs and `observe_bridge` items — whatever their level, held and contested
first, then by band value. `min_level` filters only when the caller passes it.

### D7. `compare`

Each side is a reference (must name one person) or a virtual record never stored. Returns the
D4 judgment, Explanation, `matched_fields` and `next_action`: `already_same`, `vetoed`, `held`,
`propose_merge` (two stored persons at `possibly_same` or better), `observe` (virtual side at
`possibly_same` or better), `none`. Symmetric and read-only. `include_phone_location` applies
as in D2.3.

### D8. `observe` — locate, then store as agent claims

```
observe(source, identifiers, names, context=None, *, if_unmatched="return",
        idempotency_key=None)
→ {status: matched_existing | created | ambiguous | held | not_found | insufficient_evidence,
   person_id | null, candidates, applied_claims, unapplied}
```

1. Locate only through D2.1 `held` linkable keys. One person → `matched_existing`. Two or more
   → `held`: nothing written to either, one review item queued (`producer="observe_bridge"`).
2. Every value is written through `contact-facts-core`'s `update_contact` as an
   `asserted_by="agent"` claim with source `observe:<source>`. Agent claims never open an
   `identifiers` tenure; owner promotion (CLI, `contact-facts-core`) is the only way to give one
   linking authority. Authority is stamped here and kept through replay and migration.
3. Not located: `if_unmatched="return"` (default) writes nothing and returns `ambiguous`,
   `not_found` or `insufficient_evidence` with candidates. `"create"` mints a person whose
   values are all agent claims and queues scored candidates — unless a candidate already
   carries exactly these values as agent claims, in which case it returns `ambiguous` and
   writes nothing.
4. A value held by a forgotten person, or refused by the ledger, is `unapplied` with the single
   reason `not_applied`.
5. Receipts use row 2b's `operation_receipts` keyed by vault, principal, operation and key with
   a request digest; a reused key with a different body is 2b's `idempotency_key_reused`.
   Forget erases receipts with the lineage (row 2c).

### D9. `how` and `why`

`how(person)` replays merge events oldest first (survivor, absorbed, time, source, basis —
`owner` for owner or delegated decisions, `identifier` with the key types both pre-merge
snapshots held — match key, undone flag, `merged_on_shared_identifier`), plus values grouped by
source and authority. `why(a, b)` = `compare` plus `not_merged_because`: `vetoed`, `contested`,
`pending_review`, `below_review`, `shared_identifier_only`. Both treat a forgotten person as
unknown.

### D10. Identity decision tokens

A decision token is a preview, never an approval. Row 2b owns the token format, TTL,
`pending_decisions`, the owner command `ucontacts decide <token>`, the check order, the error
table (`decision_expired`, `StaleDecisionError`) and `operation_receipts`. This change defines
what an identity token binds: action (`accept`, `reject`, `merge`, …), candidate ID or canonical
pair, both lineage revisions (`person-id-registry`), a digest of the recomputed scorer reasons,
model version, 3b's `key_status` of both people's keys, `_merge_state` and the forget epoch.
Row 2b's `ucontacts decide` re-checks a token by calling the binding verifier registered for
the token's action; this change registers `identity_api.verify_binding` for identity actions, and
it recomputes the bound evidence under `BEGIN IMMEDIATE`. Any difference raises 2b's
`StaleDecisionError`. `explain_match` returns the token as
`review_token`; `confirmation_token` carries the same value until `agent-mcp-surface-v1`
retires it. `reject_merge` requires a token too.

## Review history (condensed)

| Finding | Response |
|---|---|
| Codex 1, agy 4 (observe gains merge authority) | D8 writes only agent claims; locate via held keys only. |
| Codex 2 (single record fuses two people) | D6 contested pairs, D8.1 `held`; the general bridge hold is `0b close-out` + `owner-bridge-review`. |
| Codex 3, 12; agy 13 (token contracts) | D10; format, TTL, errors and `decide` are row 2b's. |
| Codex 4 (receipts survive forget) | D8.5; erasure is row 2c's. |
| Codex 13 (MCP drops inputs) | `identity_api.SCHEMAS` exported for `agent-mcp-surface-v1`. |
| Codex 14, agy 1 ("Bob from Acme") | D1, D2, D5 candidates on abstention, `needed_to_disambiguate`. |
| Codex 15, agy 12 (multilingual, licence) | Moved to `name-folding-and-scorer-v3`. |
| Codex 16, agy 3 (precedence, alias) | D4 order; aliases never bind. |
| agy 11 (resolved on uncalibrated score) | D5 requires `calibrated: true`. |
| agy 15 (observe mints stubs) | D8.3 default `return` and duplicate guard. |
| agy 21 (latency) | D2 cache; gate in `identity-eval-and-calibration`. |
| Verify 9, 10, 12 (holder rule, TTL, hidden review cases) | D6, D10, D4/D6a. |
| Order review: city from nonexistent `city` claims (Codex 2, agy 5) | D2.3 reads row 5's `location`; `phone_location` only with `include_phone_location`. |
| Order review: unnamed derived tables (agy 13c) | D2a `universal-schema` delta and row 2c purger. |
| Order review: `decide` owned nowhere (agy 6) | D10: row 2b owns it. |
| agy 24 (drop 100% coverage) | Rejected: 100% line and branch coverage on new and changed modules. |

## Risks / Trade-offs

- Partial descriptions rarely resolve; they return candidates and what is missing (principle 2).
- Agent claims cannot link until promoted: recall traded for safety.
- Excluding `phone_location` by default misses people whose only city signal is an area code;
  the caller can opt in and the matched field says so.
