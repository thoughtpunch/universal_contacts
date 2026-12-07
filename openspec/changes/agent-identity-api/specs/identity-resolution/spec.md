## ADDED Requirements

### Requirement: Match level and Explanation
The engine SHALL describe every identity judgment of `identity_api` and the review queue with one Match level from a closed set, a `basis`, a `probability`, and an Explanation (`match_key`, `reasons_for`, `reasons_against`, `basis`, evidence lines, `model_version`).

#### Scenario: Closed vocabularies
- **WHEN** any identity judgment is returned
- **THEN** its level is one of `same`, `likely_same`, `possibly_same`, `unlikely_same`, `different`, `insufficient_evidence`
- **AND** its basis is one of `identifier`, `owner`, `scored`, `conflict`, `insufficient`

#### Scenario: Levels follow the scorer's bands
- **WHEN** a pair is judged and the first matching row of this order applies: an unambiguous non-shared hard identifier or an existing single person (`same`); an owner veto (`different`, basis `owner`); a system quarantine veto from `_resolve_blocked_hard` (`different`, basis `conflict`); a posterior at or above `matching.LIKELY_SAME_THRESHOLD` (`0.95`, `likely_same`); a posterior at or above `matching.REVIEW_THRESHOLD` (`0.20`) or an `exact_full_name_pair` flag (`possibly_same`); any evidence line with non-zero weight (`unlikely_same`); otherwise (`insufficient_evidence`)
- **THEN** the returned level is that row's level
- **AND** `probability` is the scorer posterior when the basis is `scored` and `null` otherwise
- **AND** every response carries `model_version` and `calibrated: false` until a calibration map is adopted

#### Scenario: Match key is compact and ordered
- **WHEN** a scored pair has positive name and domain evidence and a phone conflict
- **THEN** `match_key` is `+NAME+DOMAIN-PHONE`: positive families in the fixed order `NAME`, `EMAIL`, `DOMAIN`, `EMPLOYER`, `PHONE`, `ACCOUNT`, `CITY`, `TITLE`, then negative families in the same order
- **AND** an identifier basis gives the token of the identifier's type (`+EMAIL`, `+PHONE`, `+ACCOUNT`) and an owner basis gives `+OWNER`
- **AND** `reasons_for` and `reasons_against` are the owner-language sentences of `review.owner_explanation`, at most five each

### Requirement: Resolve a reference or an attribute set
The engine SHALL provide `identity_api.resolve(engine, query, *, limit=5)` where `query` is a reference string or an attribute set of `names`, `emails`, `phones`, `handles` (`{type, value}`), `org`, `email_domain`, `city` and `context_note`, and SHALL return a `status` of `resolved`, `ambiguous`, `not_found` or `insufficient_evidence` with ranked candidates, each carrying a person summary, Match level, probability and Explanation.

#### Scenario: Same scorer and blocking as the review queue
- **WHEN** `resolve` gathers candidates
- **THEN** it uses hard-identifier lookups at `now`, the review queue's blocking keys through `resolution.block_candidates` with the query as anchor, and at most five soft-key holders, and scores every candidate with `matching.score_pair` against one `FrequencyTables` snapshot
- **AND** any person the review queue would pair with a stored record carrying the same evidence is among the scored candidates

#### Scenario: Abstain on too little evidence
- **WHEN** the query carries no valid identifier, no parsed full name, and no given name with a mailbox or `email_domain` at a small non-public domain (for example only a first name, or only an organisation)
- **THEN** the status is `insufficient_evidence` and no candidates are returned

#### Scenario: When resolved is claimed
- **WHEN** exactly one candidate is `same`, or no candidate is `same`, the top candidate is `likely_same`, and every other candidate's probability is below `0.20`
- **THEN** the status is `resolved`
- **AND** two `same` candidates (different identifiers linking different people), or a `likely_same` top with another candidate at `0.20` or above, give `ambiguous`
- **AND** with no candidate at `possibly_same` or better the status is `not_found`, with any `unlikely_same` candidates still listed

#### Scenario: A unique exact name does not resolve on its own
- **WHEN** the query is a full name held exactly by one live person and nothing else agrees
- **THEN** the status is `ambiguous` with that person as `possibly_same`
- **AND** when the name is an owner alias of that person, the status is `resolved` with basis `owner`

#### Scenario: Ranking and limits
- **WHEN** candidates are returned
- **THEN** they are ordered by level (`same`, `likely_same`, `possibly_same`, `unlikely_same`), then probability descending, then basis (`identifier` before `owner`), then `person_id` ascending
- **AND** `different` and `insufficient_evidence` candidates are never listed, `limit` defaults to 5 and is capped at 20, and the response stays under 12,000 characters, trimming reasons before candidates and setting `truncated: true`

#### Scenario: Read-only and deterministic
- **WHEN** `resolve` runs twice on an unchanged store with the same query
- **THEN** the two responses are identical and the store's change counter is unchanged

#### Scenario: Forgotten people look unknown
- **WHEN** a query's email belongs to a forgotten person
- **THEN** the response is identical to the response for an email no one holds, and the forgotten person is never a candidate

#### Scenario: Invalid query
- **WHEN** the query is empty, names an unknown handle type, or carries more than 20 values
- **THEN** `InvalidQueryError` is raised with a `user_action`

### Requirement: Compare two references or virtual records
The engine SHALL provide `identity_api.compare(engine, a, b)` where each side is a reference string or an attribute set treated as a virtual record that is never stored, and SHALL return the Match level, probability, Explanation and a `next_action` from `already_same`, `propose_merge`, `vetoed`, `observe`, `none`.

#### Scenario: Next action follows the level
- **WHEN** both sides are stored persons
- **THEN** `next_action` is `already_same` when they are one person, `vetoed` when the level is `different`, `propose_merge` when the level is `likely_same` or `possibly_same`, and `none` otherwise
- **AND** when one side is virtual, a `same`, `likely_same` or `possibly_same` level gives `observe`, and anything else gives `none`

#### Scenario: Virtual records are never written
- **WHEN** `compare` receives an attribute set
- **THEN** it is scored as a record without being stored, queued or logged with its values, and the store's change counter is unchanged

#### Scenario: Compare is symmetric
- **WHEN** `compare(a, b)` and `compare(b, a)` run on an unchanged store
- **THEN** level, probability, `match_key`, reasons and basis are identical

#### Scenario: References must name one person
- **WHEN** a reference side matches no live person, matches a forgotten person, or matches several
- **THEN** `PersonNotFoundError` or `AmbiguousReferenceError` is raised as `resolve_reference` raises today, the forgotten case identical to the unknown one

### Requirement: Observe evidence without guessing a merge
The engine SHALL provide `identity_api.observe(engine, source, identifiers, names, context=None, *, if_exists="return", idempotency_key=None)` that links agent-seen evidence to a person only on a valid, unambiguous, non-shared hard identifier, and otherwise creates a person and queues scored candidates, returning `matched_existing`, `created`, `ambiguous` or `insufficient_evidence`.

#### Scenario: A hard identifier links
- **WHEN** an observation carries a valid hard identifier held by exactly one live, unforgotten person and the value is not shared
- **THEN** the identifiers and names are added to that person with source `observe:<source>` and the status is `matched_existing` with that `person_id`
- **AND** with `if_exists="error"`, `PersonExistsError` is raised naming the person and nothing is written

#### Scenario: Two hard-linked people are never bridged
- **WHEN** an observation's hard identifiers are held by two or more different people
- **THEN** nothing is merged, the status is `ambiguous` with those people as candidates, and each pair not vetoed is queued for review with producer `observe_bridge`

#### Scenario: Soft evidence creates and queues
- **WHEN** no hard identifier links and the evidence is sufficient
- **THEN** a new person is created, every candidate that `matching.reaches_review` is queued through `queue_scored_pair` with producer `observe`, and the status is `ambiguous` when a candidate is `possibly_same` or better, else `created`
- **AND** no existing person gains an identifier, a name or a merge

#### Scenario: Too little evidence writes nothing
- **WHEN** no hard identifier links and the evidence fails the resolve sufficiency rule
- **THEN** the status is `insufficient_evidence` and the store is unchanged

#### Scenario: Forget and refusals look alike
- **WHEN** an observed identifier is bound to a forgotten person, or attaching it would fail closed
- **THEN** it is listed in `unapplied` with the single reason `not_applied`, no person is created or re-activated for it, and the response does not distinguish the two cases

#### Scenario: Retry-safe and owner-safe
- **WHEN** the same `idempotency_key` is replayed with the same body
- **THEN** the stored response is returned and nothing is written; the same key with a different body raises `IdempotencyConflictError`
- **AND** an exact replay without a key (every identifier and name already on one person from this source) returns `matched_existing`
- **AND** `observe` never changes a person's `preferred_name`, keeps `context` only as an untrusted note of at most 280 characters on queued candidates, and rejects a `source` outside `^[a-z0-9][a-z0-9_.:-]{0,63}$`

### Requirement: How a person was assembled and why two are or are not one
The engine SHALL provide `identity_api.how(engine, person)` and `identity_api.why(engine, a, b)` that explain identity from stored provenance without writing.

#### Scenario: How replays merges
- **WHEN** `how` is called for a person formed by merges
- **THEN** it returns the merge steps oldest first, each with survivor, absorbed, time, source, basis (`owner` for an owner-confirmed merge, otherwise `identifier` with the identifier types both sides held in the pre-merge snapshot), match key and whether it was undone, plus identifiers grouped by source with their validity intervals
- **AND** a step whose basis identifier is now shared is flagged `merged_on_shared_identifier`, and a long history is paged with `has_more`

#### Scenario: Why explains a non-merge
- **WHEN** `why` is called for two different stored persons
- **THEN** it returns the `compare` result plus `not_merged_because` from `vetoed` (with the owner's veto reasons), `pending_review` (with the candidate id), `below_review`, `shared_identifier_only` or `ambiguous_hard_link`
- **AND** for one person it returns `same_person` with the `how` steps that joined the two references

#### Scenario: Forgotten person
- **WHEN** `how` or `why` names a forgotten person
- **THEN** `PersonNotFoundError` is raised exactly as for an unknown reference

### Requirement: Shared identifiers are demoted from hard to neutral evidence
The engine SHALL treat an email-family or phone value as shared — never a hard identifier, never a blocking key, and weight `0` in the scorer — when it is a role mailbox, when it is claimed by at least `MatchModel.shared_identifier_min_holders` (default 3) holders whose names contradict, or when the owner asserted it shared, unless the owner asserted it personal.

#### Scenario: A family landline stops linking
- **WHEN** a phone number appears on source records of three people whose names contradict (`matching.names_contradict`) and a new record carries that number
- **THEN** the record is not attached to any holder by the number, the number is not a blocking key, and the scorer's phone line is `shared_identifier` with weight `0`

#### Scenario: Role mailbox
- **WHEN** an address's local part is a role mailbox under `schemas.name_utils.is_role_address`
- **THEN** it is shared from its first observation, with no person name or domain written in source

#### Scenario: Owner overrides
- **WHEN** the owner records `assert_fact(kind="identifier_personal")` for a value
- **THEN** rules 1 and 2 no longer demote it; `assert_fact(kind="identifier_shared")` demotes a value the rules did not

#### Scenario: Past merges are flagged, not undone
- **WHEN** a value becomes shared after people were merged on it
- **THEN** no merge is undone, `how` flags the step `merged_on_shared_identifier`, and the people appear in `find_duplicate_groups` for the owner to split

#### Scenario: Model version
- **WHEN** shared values change any score
- **THEN** results carry `model_version` `fs-2026.12-3`, and a store whose values include no shared ones scores byte-identically to `fs-2026.12-2` apart from the version string

### Requirement: Review decisions bound to an evidence snapshot
The engine SHALL issue a `review_token` with each candidate explanation that binds the candidate's status, its recomputed scorer reasons and model version, the shared status of both people's identifiers, both people's views and merge state, and the forget epoch, and SHALL refuse an accept or reject whose token no longer matches with `StaleReviewError` (`stale_review`).

#### Scenario: Evidence changed since shown
- **WHEN** a candidate is explained, then either person gains an identifier or name, a value becomes shared, or the model version changes, and the owner accepts or rejects with the earlier token
- **THEN** `StaleReviewError` is raised, nothing is merged or vetoed, and the error's `user_action` says to explain the candidate again

#### Scenario: Token checked under the write lock
- **WHEN** an accept or reject runs
- **THEN** the token is recomputed and compared after `BEGIN IMMEDIATE` and before any read or write, so a change landing between check and write refuses the decision

#### Scenario: Reject needs a token too
- **WHEN** `reject_merge` is called
- **THEN** it requires `review_token`, and a wrong token and a stale one raise the same error

#### Scenario: Existing confirmation token
- **WHEN** `explain_match` returns a candidate
- **THEN** it includes `review_token`, and the existing `confirmation_token` key carries the same value
