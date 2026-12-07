# Design: Agent Identity API

## Context

The engine already has every ingredient: one scorer (`matching.score_pair`, model
`fs-2026.12-2`), one candidate producer (`resolution.queue_scored_pair`), blocking keys
(`resolution._block_keys`), hard-identifier lookups that fail closed on ambiguity
(`storage.lookup_identifier`), vetoes (`storage.person_pair_blocked`), forget suppression
(`storage.get_forgotten_ids`) and owner-language explanations (`review.owner_explanation`).
What is missing is a verb that applies them to a question an agent asks, without writing.

`PeopleEngine.resolve(identifier)` is the `PersonResolver` protocol method and stays as it is.
The new verbs live in a module, `identity_api.py`, as functions taking the engine — the same
pattern as `same_person.py` — so the protocol surface does not change and the names do not
collide. `resolve_reference` stays the strict addressing helper the CLI uses ("the person I
mean"); `identity_api.resolve` is the judgment ("who is this, how sure").

## Goals / Non-Goals

**Goals:** one engine API for Q1, Q2 and the linker; the same scorer and blocking as the
review queue; deterministic, read-only reads; abstention as an answer; forget looks unknown;
demotion of shared identifiers; review tokens bound to evidence.

**Non-Goals:** MCP or CLI shapes; calibration; new tables; LLM calls.

## Decisions

### D1. Query shape

```
Query = str | AttributeQuery
AttributeQuery = {
  names: [str], emails: [str], phones: [str],
  handles: [{type: <IdentifierType value>, value: str}],
  org: str | null, email_domain: str | null, city: str | null,
  context_note: str | null      # never scored; observe keeps it as untrusted provenance
}
```

A reference string is classified the way `find_person` does today: a `person_id` (or prefix
of one full block, redirect-aware through `stable-person-ids`), an email, a phone (via
`normalize_phone_e164` with `default_phone_region`), otherwise a name, which becomes
`names=[ref]`. Values pass through `normalization.normalize` — the same function storage
uses. An unknown handle type, a query with no usable field, or more than 20 values in total
raises `InvalidQueryError` (typed, with `user_action`).

The query becomes a `matching.PersonEvidence` through the same rules as
`resolution._evidence_from_rows`, with `NameObservation(source="query")`. `email_domain`
needs one scorer addition: `PersonEvidence.domains`, compared only at the domain levels
(`same_small_domain` / `same_large_domain`), never `exact_mailbox`. An empty `domains`
leaves every existing score byte-identical (regression test).

### D2. Evidence sufficiency (abstain before scoring)

A query is sufficient when it carries at least one of: a valid identifier (email, phone,
handle); a parsed full name (given and family); or a given name plus an `email_domain` (or
mailbox) at a small non-public domain (`MatchModel.small_context_max`). Otherwise `resolve`
returns `insufficient_evidence` with no candidates, and `observe` writes nothing. This is
the scorer's own rule (a given name alone weighs `0` outside a small context) applied up
front.

### D3. Candidate generation

1. **Hard links.** For each identifier, `storage.find_live_people_by_lookup_identifier` at
   `now`. A value that is shared (D7), held by a forgotten person, or matches two people
   gives no hard link. A forgotten holder is dropped exactly as if the value were unknown.
2. **Blocked candidates.** The query's `_block_keys` are matched against live people
   through a new `resolution.block_candidates(evidence, tables)` that shares its key index
   and `_kept_members` cut with activation (the query is the anchor). So any pair the review
   queue could produce, `resolve` also sees, and vice versa.
3. **Soft-key holders** of the query's soft identifiers (`org`, `url`, …), at most five, as
   the soft-key ingest path does.

Forgotten people are removed before scoring. Every remaining candidate is scored with
`score_pair(query_evidence, person_evidence, tables)` against one `FrequencyTables` snapshot.

### D4. Match level mapping

| Condition (first that holds) | Level | Basis | probability |
|---|---|---|---|
| Unambiguous, non-shared hard identifier links the two | `same` | `identifier` | `null` |
| Already one person; or the query name is an owner alias of the person | `same` | `owner` if joined by an owner-confirmed merge or alias, else `identifier` | `null` |
| Owner veto between two stored persons (`merge_veto`, `veto_pairs` from reject, `not_same`, undo) | `different` | `owner` | `null` |
| System quarantine veto (`ambiguous_hard_link` stub) | `different` | `conflict` | `null` |
| posterior ≥ `0.95` | `likely_same` | `scored` | posterior |
| posterior ≥ `REVIEW_THRESHOLD` (`0.20`), or `exact_full_name_pair` flag | `possibly_same` | `scored` | posterior |
| any evidence line with non-zero weight | `unlikely_same` | `scored` | posterior |
| every evidence line weighs `0` | `insufficient_evidence` | `insufficient` | `null` |

`0.95` becomes `matching.LIKELY_SAME_THRESHOLD` next to `REVIEW_THRESHOLD`. Both are the
bands `identity-eval-and-calibration` tunes. The exact-full-name floor mirrors the owner
decision that every exact full-name pair reaches review. `probability` is the raw posterior
and every response carries `calibrated: false` and `model_version` until a calibration map
is adopted.

### D5. Status and ranking for `resolve`

Ranking key: level rank (`same` > `likely_same` > `possibly_same` > `unlikely_same`), then
probability descending (`null` sorts first inside `same`), then basis (`identifier` before
`owner`), then `person_id` ascending. `insufficient_evidence` and `different` candidates are
never listed. `limit` defaults to 5, maximum 20.

| Status | Rule |
|---|---|
| `insufficient_evidence` | D2 fails |
| `resolved` | exactly one `same` candidate; or no `same`, the top is `likely_same`, and every other candidate is below `0.20` |
| `ambiguous` | otherwise, at least one candidate at `possibly_same` or better (including two `same` via different identifiers) |
| `not_found` | otherwise (`unlikely_same` candidates may still be listed) |

The margin rule means `resolved` on a score needs ≥ 0.95 for the top and nothing else the
queue would show the owner — two plausible people is always `ambiguous`.

### D6. Explanation

```
{ match_key, reasons_for: [str], reasons_against: [str], basis,
  evidence: [{family, level, weight, suppressed}], model_version }
```

`match_key` is built from the evidence lines: tokens `NAME`, `EMAIL` (mailbox), `DOMAIN`
(domain levels), `EMPLOYER`, `PHONE`, `ACCOUNT`, `CITY`, `TITLE`; positive-weight families in
that order prefixed `+`, then negative ones prefixed `-` (e.g. `+NAME+DOMAIN-PHONE`). An
identifier basis gives `+EMAIL`, `+PHONE` or `+ACCOUNT` from the identifier's type; an owner
basis gives `+OWNER`. Reasons come from `review.owner_explanation`, at most five each.
Responses stay under 12,000 characters: reasons trimmed first, then candidates, with
`truncated: true`.

### D7. Shared-identifier demotion

A normalized email-family or phone value is **shared** when any holds:

1. its local part is a role mailbox (`schemas.name_utils.is_role_address` — a list of
   function words such as `info`, `office`, never person names);
2. it is claimed by at least `MatchModel.shared_identifier_min_holders` (default 3) distinct
   holders, where holders are the source records that assert it (`directory_identifiers`,
   `identifiers` across all intervals) grouped so that records whose names do not
   `names_contradict` count once;
3. the owner asserted it shared (`assert_fact(kind="identifier_shared")`).

`assert_fact(kind="identifier_personal")` overrides 1 and 2. The count is computed from the
store at decision time, so it is deterministic for a given store. Two contradicting holders
stay handled by today's quarantine in `_resolve_blocked_hard`.

A shared value: is not a hard identifier for ingest, `observe`, `resolve` or `compare`; is not
a blocking key; and scores as a neutral line (`email.shared_identifier` /
`phone.shared_identifier`, weight `0`, why "held by N people"). The scorer receives the set
through `FrequencyTables.shared_values`, and `MODEL_VERSION` becomes `fs-2026.12-3`; pending
candidates are re-scored by the existing `rescore-candidates`. A past merge whose basis was
a now-shared value is flagged `merged_on_shared_identifier` in `how` and listed by
`find_duplicate_groups`; splitting stays an owner action.

### D8. `observe`

```
observe(source, identifiers, names, context=None, *, if_exists="return", idempotency_key=None)
→ {status: matched_existing | created | ambiguous | insufficient_evidence,
   person_id | null, candidates: [...], unapplied: [{type, value, reason: "not_applied"}]}
```

`source` matches `^[a-z0-9][a-z0-9_.:-]{0,63}$` and is stored as `observe:<source>`. Order:

1. Normalize; drop invalid values into `unapplied`. A value held by a forgotten person or
   attachable only by failing closed is also `unapplied` with the same single reason, so the
   response never tells a forgotten person from any other refusal.
2. Exactly one person hard-linked (D3.1) → add the identifiers and names through the
   engine's `IdentitySink` path with the observe source → `matched_existing`.
   `if_exists="error"` raises `PersonExistsError` naming the person instead.
3. Two or more people hard-linked → **no merge**. Return `ambiguous` with them as
   candidates and queue them with `queue_scored_pair(..., producer="observe_bridge",
   force=True)` (vetoes still win). This is stricter than ingest, deliberately: an agent's
   observation never bridges two people (cf. ROADMAP open decision 4).
4. No hard link, D2 fails → `insufficient_evidence`, nothing written.
5. No hard link → create a person with the evidence and queue every candidate that
   `reaches_review` through `queue_scored_pair(producer="observe")`. Status `ambiguous`
   when any candidate is `possibly_same` or better, else `created`. An exact replay (every
   identifier and name already on one person from this source) is `matched_existing`.

`idempotency_key` reuses `correction_idempotency_keys` with `endpoint="observe"`: a replay
returns the stored response; the same key with a different body raises
`IdempotencyConflictError`. `context` (≤ 280 chars, marked untrusted) is kept on queued
candidates' reasons as `observe_context`, never scored or shown as a fact. Names never
change `preferred_name`. Where `contact-facts-ledger` is present, each applied value is an
`asserted_by="agent"` claim through its write path.

### D9. `how` and `why`

`how(person)` → `{person_id, redirected_from?, steps: [...], identifiers_by_source: {...},
flags, has_more}`. Steps replay the merge events oldest first: survivor, absorbed, when,
`source` (ingest, cli, mcp, owner_fold), basis (`owner` when an owner confirmation or
`confirm_merge` recorded it; otherwise `identifier`, with the identifier types both sides
held in the event's pre-merge snapshot), match key, undone flag, and
`merged_on_shared_identifier`. Read at query time; no schema change.

`why(a, b)` = `compare(a, b)` for two stored persons plus `context`: `same_person` path (the
`how` steps joining them) or `not_merged_because`: `vetoed` (with `pair_veto_reasons`),
`pending_review` (candidate id), `below_review`, `shared_identifier_only`,
`ambiguous_hard_link`. Both raise `PersonNotFoundError` for a forgotten person exactly as for
an unknown one.

### D10. Review tokens bound to evidence

`review_token(candidate_id)` = first 16 hex of SHA-256 over canonical JSON of: candidate id
and status; the recomputed `MatchResult.as_reasons()` (model version included); the
shared-status of both people's identifiers; the `_merge_state` and both person views that
`preview_merge` already binds; and `forget_epoch()`. `explain_match` returns it as
`review_token` (the existing `confirmation_token` key carries the same value until
`agent-mcp-surface-v1` retires it). `accept_candidate` / `confirm_candidate_merge` and
`reject_merge(candidate_id, *, review_token)` recompute it under `BEGIN IMMEDIATE` and raise
`StaleReviewError` (code `stale_review`, a `MergeConfirmationError`) when it differs. There
is no time expiry: the token is invalid exactly when what the owner saw has changed. A
wrong token and a stale one get the same error, as today.

## Risks / Trade-offs

- **Name-only queries rarely resolve.** A unique exact full name is `ambiguous` with one
  candidate. This is principle 1; an owner alias is the way to make a name resolve.
- **Demotion changes ingest.** A family phone that used to merge three people stops
  linking new records. Existing merges are flagged, not undone.
- **Raw posteriors are over-confident** (conditional independence is violated); hence
  `calibrated: false` until change 5.
- **Blocking recall bounds `resolve` recall.** A person no block reaches is invisible; the
  evaluation change measures it.

## Migration

No DDL. After upgrading, run `rescore-candidates --apply` once for the model version bump.
Old `confirmation_token` values for candidates stop matching (they did not cover evidence);
the owner re-opens the candidate.
