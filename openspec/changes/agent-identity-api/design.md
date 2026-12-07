# Design: Agent Identity API

## Context (what the code does today)

- `PeopleEngine.find_person(reference)` already handles an email (email, then calendar
  email), a canonical-ID prefix (`storage.find_live_person_id`) and a phone.
- `PeopleEngine.resolve_reference` calls `find_person`, then falls back to an exact,
  case-insensitive preferred name, observed name variant or owner alias
  (`storage.find_live_ids_by_exact_name`), raising `PersonNotFoundError` or
  `AmbiguousReferenceError`. It never says how sure it is.
- `lookup_person` tries every identifier type, then names, up to five unexplained hits.
  `search` is an FTS5 prefix phrase over `persons_fts` (preferred name and identifier values)
  extended with name variants, with a `LIKE` fallback.
- `matching.score_pair` (model `fs-2026.12-2`) is the only scorer; `REVIEW_THRESHOLD = 0.20`
  and the exact-full-name exception (`EXACT_FULL_NAME_FLAG`) decide review. There is no 0.95
  band today: `LIKELY_SAME_THRESHOLD` is a **new** agent decision threshold, validated by
  `identity-eval-and-calibration`.
- Opaque handle stubs are **review-only**: `_queue_name_stub_candidates` queues them with
  `force=True` and never merges. The canonical spec's "stub collapse" scenario is wrong and is
  corrected here.
- `parse_name` transliterates with `unidecode` before `nameparser`, so family-first and
  non-Latin names can lose their order and script; there is no native-script key.

`PeopleEngine.resolve(identifier)` is the `PersonResolver` protocol method and stays. The new
verbs live in `identity_api.py` as functions taking the engine (the `same_person.py` pattern).

## Decisions

### D1. Query shape

```
Query = str | AttributeQuery
AttributeQuery = { names, emails, phones, handles[{type, value, issuer?}], org,
                   email_domain, city, context_note }
```

A reference string is classified as `find_person` does (person ID via
`stable-person-ids`' `resolve_person_id`, email, phone). Otherwise one narrow pattern is
split: `<name> (from|at|@) <org-or-domain>` becomes `names` plus `org` (or `email_domain` when
it has a dot). Anything else is `names=[ref]` and also an FTS phrase. Values use the storage
normalizers. Empty queries, unknown handle types or more than 20 values raise
`InvalidQueryError`. `context_note` is never scored.

### D2. Retrieval (recall) is separate from judgment

Candidates are the union, deduplicated and capped at 200 before scoring, of:

1. **Linkable keys**: `storage.find_live_people_by_lookup_identifier` over the lookup-equivalent
   key family (all email-family types together) at `now`. Only values with linking authority
   (owner or trusted-source claims, per `contact-facts-ledger`) count; agent claims do not.
2. **Name index**, built from preferred names, name variants and name claims:
   - `native`: the name as written, NFKC + casefold, script preserved;
   - `ordered`: tokens in written order without given/family reinterpretation, so a
     family-first name matches itself;
   - `folded`: the chosen transliteration (D3) plus diacritic folding;
   - `mononym`: single-token names, retrievable only by an exact single-token query;
   - `alias`: owner aliases, matched exactly.
3. **Attribute index**: `org` from org identifiers and org/title claims, email domains of
   held mailboxes, `city` claims — each paired with a given name or surname token (`given@org`,
   `given@domain`, `given@city`, `surname@org`).
4. **FTS** over `persons_fts` and name variants as a recall fallback (prefix phrase, at most
   50 hits).
5. The review queue's own blocking keys through a new `resolution.block_candidates(evidence,
   tables)` shared with activation, so `resolve` sees every pair the queue could.

Each candidate records `matched_fields` (`email`, `phone`, `handle`, `name_native`,
`name_ordered`, `name_folded`, `mononym`, `alias`, `given_name`, `surname`, `org`, `domain`,
`city`, `fts`). Forgotten people are removed before scoring and never named. Recall@20 and
p95 latency are gated by `identity-eval-and-calibration` on its 10,000-person fixture;
`FrequencyTables` and shared values are cached per connection keyed on `PRAGMA data_version`.

### D3. Names: script, order, compound surnames, short names

- **Transliteration decision: `anyascii` replaces `unidecode`** everywhere the package folds
  text (`parse_name`, `normalize_name_for_scoring`, the `folded` key). `unidecode`
  (avian2/unidecode, 609★) is **GPL-2.0**, incompatible with the proprietary licence;
  `anyascii` (anyascii/anyascii, 429★, ISC, pushed 2026-06) is a drop-in, table-based, no system
  library. ICU transforms (unicode-org/icu, 3,657★, Unicode licence) are not adopted for 1.0:
  the Python binding needs a system ICU. Task 1.6 records `anyascii` vs `unidecode` retrieval
  recall on Greek, Cyrillic, Arabic and unspaced CJK fixtures as a regression check (a drop of
  more than 0.02 blocks the change). `nameparser` (LGPL-2.1, imported unmodified) stays; the
  licence audit belongs to `agent-packaging`.
- **Native script and order**: `native` and `ordered` keys keep NFKC-casefolded tokens as
  written. Two names with identical ordered native tokens score `exact_full_name` whatever
  `nameparser` assigns. A two-token name also gets a reversed `ordered` key for retrieval
  only (`matched_fields: name_order_swapped`).
- **Compound surnames**: the surname is every token after the given name that is not a title
  or generational suffix (so `María García López` keeps `García López`); each surname token is
  also a retrieval key. One surname being a leading token subset of the other (`García` vs
  `García López`) is a new name level `compound_surname_partial`, weighted as
  `typo_one_component`.
- **Short names**: `clean_display_name` keeps a one- or two-character name when it contains a
  non-Latin letter (CJK, Hangul, Kana and similar); the `≤ 2` rejection stays for Latin text.
- A name in a non-Latin script gets at most three `folded` keys; a folded-only match is
  retrieval evidence and never makes a name line stronger than the spelling-variant level.
  These scorer changes ship as model `fs-2026.12-3`.

### D4. Judgment: Match level, first match wins (owned here)

| # | Condition | Level | Basis | probability |
|---|---|---|---|---|
| 1 | Standing owner veto between the two (`merge_veto`, `veto_pairs`, `not_same`) | `different` | `owner` | `null` |
| 2 | The ledger's holder rule marks a hard value between them as contested | `different` | `conflict` | `null` |
| 3 | Already one person, or one linkable key held by exactly one of them locates the other | `same` | `identifier` | `null` |
| 4 | An explicit owner reference binding (`assert_fact(kind="reference_binding", value=<reference>)`, CLI, owner only) matches the normalized query, and no other candidate matched on a name, alias or key | `same` | `owner` | `null` |
| 5 | band value ≥ `0.95` | `likely_same` | `scored` | see below |
| 6 | band value ≥ `0.20`, or the scorer's exact-full-name exception | `possibly_same` | `scored` | see below |
| 7 | any evidence line with non-zero weight | `unlikely_same` | `scored` | see below |
| 8 | otherwise | `insufficient_evidence` | `insufficient` | `null` |

An owner alias, however exact, is never a binding: it is retrieval evidence
(`matched_fields: alias`) and the pair is scored. The **band value** is the calibrated
probability when the pair's population is validated by `identity-eval-and-calibration`, and
the raw posterior otherwise (`band_source: calibrated | raw`). A scored answer always carries
`raw_posterior`, `calibrated`, `band_source`, `review_eligible` and `model_version`;
`probability` is the calibrated value for a validated population and **`null` otherwise**.

`review_eligible` is computed independently of the level, from the raw posterior
(`matching.reaches_review`, including the exact-full-name exception), and is the only thing
that decides queue eligibility. A pair can be `unlikely_same` and still `review_eligible`.

### D5. `resolve` status

Status is decided over **all** scored candidates, before `limit` is applied.

| Status | Rule |
|---|---|
| `resolved` | exactly one `same` and no contested candidate for the same key; or the top is `likely_same` with `calibrated: true`, and no other candidate is `review_eligible` or has a band value ≥ 0.20 |
| `ambiguous` | otherwise, at least one candidate at `possibly_same` or better, or `review_eligible` |
| `insufficient_evidence` | the query alone cannot support a judgment (no linkable key, no full name; e.g. "Bob from Acme", a mononym, a first name) |
| `not_found` | otherwise |

Candidates are **returned on every status**, ranked by level, then band value, then number of
matched fields, then `person_id`; `limit` 5 default, 20 max. `insufficient_evidence` lists
the people matching every supplied field (e.g. every Bob at Acme). Each response carries
`needed_to_disambiguate`: the fields absent from the query that differ among the top
candidates (`surname`, `email`, `phone`, `org`, `city`), in that order. Responses stay under
12,000 characters, trimming reasons before candidates (`truncated: true`).

### D6. Holder rule is the ledger's; this change consumes it

`contact-facts-ledger` owns the tenure and holder rule: `is_linkable_key` (role mailboxes and
placeholders are never linkable), contested overlaps (neither holds the value for the overlap;
the pair is queued), and issuer scoping (a tenant-scoped key without an issuer fails closed).
This change defines only how judgments read it:

- a contested pair reads `different` / `conflict` and `next_action: held`;
- a non-linkable value, or one the ledger gives no holder, is not a blocking key and scores a
  neutral `shared_identifier` line with weight `0`;
- handles agree in the scorer only when the ledger's rule makes them comparable (same type and
  issuer).

No quarantine stub is created: the canonical "card-ambiguous" scenario is rewritten to the
ledger's rule (MODIFIED requirement). The bridge hold (ROADMAP item 0) applies to every ingest
path. A past merge on a value that later became non-linkable is flagged
`merged_on_shared_identifier` by `how`; nothing is undone automatically.

### D6a. Review listing includes held cases

`review.list_review_items(engine, *, min_level=None, cursor=None, limit=20)` is the engine
listing that `agent-mcp-surface-v1` and the CLI page through. By default it returns every open
item — `review_eligible` candidates, contested pairs, bridge holds, opaque-stub pairs and
`observe_bridge` pairs — whatever their level, ordered held/contested first, then by band
value. `min_level` filters only when the caller passes it.

### D7. `compare`

Each side is a reference (must name one person, as `resolve_reference` raises) or a virtual
record never stored. Returns the D4 judgment, Explanation, `matched_fields` and `next_action`:
`already_same`, `vetoed`, `held` (contested), `propose_merge` (two stored persons at
`possibly_same` or better), `observe` (virtual side at `possibly_same` or better), `none`.
Symmetric and read-only.

### D8. `observe` — locate, then store as agent claims

```
observe(source, identifiers, names, context=None, *, if_unmatched="return",
        idempotency_key=None)
→ {status: matched_existing | created | ambiguous | held | not_found | insufficient_evidence,
   person_id | null, candidates, applied_claims, unapplied}
```

1. Locate only through D2.1 linkable keys. One person → `matched_existing`. Two or more →
   `held`: nothing written to either, pair queued (`producer="observe_bridge"`).
2. Every value the observation brings, on any path, is written through
   `contact-facts-ledger`'s `update_contact` as an `asserted_by="agent"` claim with source
   `observe:<source>`. Agent claims never open an `identifiers` tenure; `promote_claim`
   (owner, CLI) is the only way to give one linking authority. Authority is stamped here and
   kept through replay and migration.
3. Not located: `if_unmatched="return"` (default) writes nothing and returns `ambiguous`,
   `not_found` or `insufficient_evidence` with candidates. `"create"` mints a person whose
   values are all agent claims and queues scored candidates — unless a candidate already
   carries exactly these values as agent claims, in which case it returns `ambiguous` and
   writes nothing, so repeated sessions do not mint duplicates.
4. A value held by a forgotten person, or refused by the ledger, is `unapplied` with the single
   reason `not_applied`.
5. Receipts use the shared idempotency store keyed by vault, principal, operation and key with a
   request digest (`vault-security`); a reused key with a different body is
   `idempotency_key_reused`. Forget erases receipts with the lineage.

### D9. `how` and `why`

`how(person)` replays merge events oldest first (survivor, absorbed, time, source, basis —
`owner` for owner or delegated decisions, `identifier` with the key types both pre-merge
snapshots held — match key, undone flag, `merged_on_shared_identifier`), plus values grouped by
source and authority. `why(a, b)` = `compare` plus `not_merged_because`: `vetoed`, `contested`,
`pending_review`, `below_review`, `shared_identifier_only`. Both treat a forgotten person as
unknown.

### D10. Review tokens

A review token is a preview, never an approval. Under the ROADMAP's "Owner decisions over MCP"
rule, the owner commits through `ucontacts decide <token>` unless the server runs with a
per-family delegation flag (`decided_by: agent_delegated`). `vault-security` owns the token
format, TTL, error mapping and the one receipt table; this change defines what the token binds
for identity decisions: action (`accept`, `reject`, `merge`, …), candidate ID or canonical
pair, both lineage revisions (`stable-person-ids`), a digest of the recomputed scorer reasons,
model version, the ledger holder status of both people's keys, `_merge_state` and forget
epoch. Any difference at commit, recomputed under `BEGIN IMMEDIATE`, is `stale_review`; the
order of the other checks is the vault's. `explain_match` returns `review_token`;
`confirmation_token` carries the same value until `agent-mcp-surface-v1` retires it.
`reject_merge` requires a token too.

## Review responses

| Finding | Response |
|---|---|
| Codex 1, agy 4 (observe gains merge authority) | Fixed: D8 writes only agent claims; locate via linkable keys only. |
| Codex 2 (single record fuses two people) | Fixed for this change: D6 contested-on-second-claimant, sequential vs concurrent, issuer scoping, `held` in `observe`; the general bridge hold is ROADMAP item 0 and is restated in the MODIFIED hard-identifier requirement. |
| Codex 3, 12; agy 13 (token contracts) | Fixed: D10 token is a preview with expiry, signature, three distinct errors, authority checked first. |
| Codex 4 (receipts survive forget) | Fixed: D8.5; the erasure requirement itself is `vault-security`'s. |
| Codex 13 (MCP drops inputs) | Engine part fixed: one typed query and result schema exported as `identity_api.SCHEMAS` for `agent-mcp-surface-v1` to use verbatim. |
| Codex 14, agy 1 ("Bob from Acme") | Fixed: D1 pattern, D2 retrieval, D5 candidates on abstention, `matched_fields`, `needed_to_disambiguate`. |
| Codex 15 (multilingual) | Fixed: D2 native/ordered/mononym keys, D3 bounded transform chosen by measurement. |
| Codex 16, agy 3 (precedence, alias) | Fixed: D4 order and alias binding rule; `review_eligible` exposed. |
| agy 11 (resolved on uncalibrated score) | Fixed: D5 requires `calibrated: true` for a scored `resolved`. |
| agy 15 (observe mints stubs) | Fixed: D8.3 `if_unmatched="return"` default and duplicate guard. |
| agy 21 (latency) | Fixed: D2 cache on `data_version`; gate in the eval change. |
| Codex 25 (baseline claims) | Fixed: Context; opaque-stub scenario corrected in the MODIFIED requirement. |
| Verify 9 (incompatible holder rules) | Fixed: D6 defers to the ledger's holder rule; no quarantine stub; no three-holder sharing. |
| Verify 10 (TTL and receipt ownership) | Fixed: D10 binds identity evidence only; TTL, errors and receipts are `vault-security`'s. |
| Verify 12 (bands hide review cases) | Fixed: D4 levels from bands only; `review_eligible` independent; D6a listing includes held cases. |
| Verify Codex 16, agy 3 (alias as binding) | Fixed: D4 row 4 needs an explicit `reference_binding` assertion; aliases are never bindings. |
| Verify Codex 18 (unvalidated probability) | Fixed: D4 `probability` is `null` unless validated; `raw_posterior` always present. |
| Verify agy 12 (licence, multilingual) | Fixed: D3 `anyascii` replaces GPL `unidecode`; compound surnames, reversed order, short non-Latin names. |
| agy 24 (drop 100% coverage) | Rejected: the ROADMAP gate keeps 100% line and branch coverage and wins over the review. |

## Risks / Trade-offs

- Partial descriptions rarely resolve; they return candidates and what is missing. That is
  principle 2.
- Agent claims cannot link until promoted: recall traded for safety (as in
  `contact-facts-ledger`).
- The ledger's contest rule holds more records for review than today's two-card quarantine.
