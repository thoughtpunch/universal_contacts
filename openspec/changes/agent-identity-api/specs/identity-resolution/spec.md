## ADDED Requirements

### Requirement: Match level and Explanation
The engine SHALL describe every identity judgment of `identity_api` and the review queue with one Match level, a `basis`, a `probability` and an Explanation (`match_key`, `reasons_for`, `reasons_against`, `basis`, evidence lines, `model_version`), applying the ROADMAP precedence: veto or contested identifier, then `same`, then the scored bands, then `insufficient_evidence`.

#### Scenario: Closed vocabularies
- **WHEN** any identity judgment is returned
- **THEN** its level is one of `same`, `likely_same`, `possibly_same`, `unlikely_same`, `different`, `insufficient_evidence` and its basis one of `identifier`, `owner`, `scored`, `conflict`, `insufficient`

#### Scenario: A veto beats hard agreement
- **WHEN** two persons share an unambiguous linkable key and the owner vetoed the pair
- **THEN** the level is `different` with basis `owner`
- **AND** a hard value contested between them gives `different` with basis `conflict`, also ahead of any agreement

#### Scenario: Alias binds only an exact reference
- **WHEN** the query equals an owner alias of one person and no other candidate matched on a name, alias or linkable key
- **THEN** the level is `same` with basis `owner`
- **AND** when another candidate also matched, the alias counts only as retrieval evidence (`matched_fields` includes `alias`) and the pair is scored

#### Scenario: Scored bands and the new agent threshold
- **WHEN** a pair is scored
- **THEN** it is `likely_same` at a published probability of at least `matching.LIKELY_SAME_THRESHOLD` (`0.95`, a new agent decision threshold), `possibly_same` at `0.20` or above or whenever `review_eligible` (the raw-posterior review rule including the exact-full-name exception) holds, `unlikely_same` when any evidence line has non-zero weight, and `insufficient_evidence` otherwise
- **AND** the response carries `raw_posterior`, `probability`, `calibrated`, `review_eligible` and `model_version`, with `probability` equal to `raw_posterior` and `calibrated: false` until the evaluation validates the population

#### Scenario: Match key is compact and ordered
- **WHEN** a scored pair has positive name and domain evidence and a phone conflict
- **THEN** `match_key` is `+NAME+DOMAIN-PHONE`: positive families in the fixed order `NAME`, `EMAIL`, `DOMAIN`, `EMPLOYER`, `PHONE`, `ACCOUNT`, `CITY`, `TITLE`, then negative families in the same order; an identifier basis gives the key's token and an owner basis gives `+OWNER`

### Requirement: Retrieval for partial descriptions
The engine SHALL retrieve candidates for `resolve` and `compare` separately from judging them, from linkable keys, a name index (native-script, written-order, folded, mononym and alias keys), an attribute index pairing name tokens with organisation, mail domain and city, FTS over `persons_fts` and name variants as a recall path, and the review queue's blocking keys, and SHALL record each candidate's `matched_fields`.

#### Scenario: Bob from Acme
- **WHEN** the query is `"Bob from Acme"` or `{names: ["Bob"], org: "Acme"}` and two people named Bob hold Acme as organisation or mail domain
- **THEN** both are returned with `matched_fields` containing `given_name` and `org` or `domain`, the status is `insufficient_evidence`, and `needed_to_disambiguate` lists `surname` first

#### Scenario: Family-first and native script
- **WHEN** a person's name is stored family-first or in a non-Latin script and the query writes it the same way
- **THEN** the person is retrieved by the `native` or `ordered` key, and two names with identical ordered native tokens score `exact_full_name` whatever given and family parts the name parser assigns

#### Scenario: Mononym retrieval without judgment
- **WHEN** the query is a single name token held exactly as a person's whole name
- **THEN** that person is returned as a candidate with `matched_fields` `mononym` and the status is `insufficient_evidence`

#### Scenario: Bounded cross-script aliasing
- **WHEN** a name is written in a non-Latin script
- **THEN** at most three folded keys from the one chosen transform are indexed, and a folded-only match never raises the name evidence above the scorer's spelling-variant level

#### Scenario: Forgotten people are never retrieved
- **WHEN** any retrieval path reaches a forgotten person
- **THEN** that person is dropped before scoring, and the response equals the response for a store without them

### Requirement: Resolve a reference or an attribute set
The engine SHALL provide `identity_api.resolve(engine, query, *, limit=5)` returning `resolved`, `ambiguous`, `not_found` or `insufficient_evidence`, decided over all scored candidates before `limit`, with ranked candidates on every status.

#### Scenario: When resolved is claimed
- **WHEN** exactly one candidate is `same` and no candidate is `different` by a contested key, or the top candidate is `likely_same` with `calibrated: true` and no other candidate is `review_eligible` or at `0.20` or above
- **THEN** the status is `resolved`
- **AND** a `likely_same` top with `calibrated: false` gives `ambiguous`

#### Scenario: A plausible runner-up beyond the limit still blocks
- **WHEN** `limit` is 1 and the second candidate is `review_eligible`
- **THEN** the status is `ambiguous`, and the response says more candidates exist

#### Scenario: Abstention still returns candidates
- **WHEN** the query has no linkable key and no full name
- **THEN** the status is `insufficient_evidence`, the people matching every supplied field are returned, and `needed_to_disambiguate` lists the missing fields that differ among them

#### Scenario: Ranking, limits and size
- **WHEN** candidates are returned
- **THEN** they are ordered by level, probability, number of matched fields and `person_id`; `limit` defaults to 5 and is capped at 20; the response stays under 12,000 characters, trimming reasons before candidates and setting `truncated: true`

#### Scenario: Read-only and deterministic
- **WHEN** `resolve` runs twice on an unchanged store with the same query
- **THEN** the responses are identical and the store's change counter is unchanged

#### Scenario: Invalid query
- **WHEN** the query is empty, names an unknown handle type, or carries more than 20 values
- **THEN** `InvalidQueryError` is raised with a `user_action`

### Requirement: Compare two references or virtual records
The engine SHALL provide `identity_api.compare(engine, a, b)` where each side is a reference or an attribute set scored as a virtual record that is never stored, returning the judgment, Explanation, `matched_fields` and a `next_action` from `already_same`, `vetoed`, `held`, `propose_merge`, `observe`, `none`.

#### Scenario: Next action follows the judgment
- **WHEN** both sides are stored persons
- **THEN** `next_action` is `already_same` for one person, `vetoed` for an owner veto, `held` for a contested key, `propose_merge` at `possibly_same` or better, and `none` otherwise
- **AND** with a virtual side, `possibly_same` or better gives `observe`

#### Scenario: Symmetric and read-only
- **WHEN** `compare(a, b)` and `compare(b, a)` run on an unchanged store
- **THEN** the judgments are identical and nothing is written, including for virtual records

#### Scenario: References name one person
- **WHEN** a reference matches no live person, a forgotten person, or several people
- **THEN** `PersonNotFoundError` or `AmbiguousReferenceError` is raised as `resolve_reference` raises, the forgotten case identical to the unknown one

### Requirement: Observe locates and stores agent claims
The engine SHALL provide `identity_api.observe(engine, source, identifiers, names, context=None, *, if_unmatched="return", idempotency_key=None)` that locates a person only through existing linkable keys and stores every value it brings as an `asserted_by="agent"` claim without linking authority.

#### Scenario: Locate by a linkable key
- **WHEN** an observation carries a key with linking authority held by exactly one live person
- **THEN** the status is `matched_existing`, and each new value is written through `update_contact` as an agent claim with source `observe:<source>` that opens no `identifiers` tenure

#### Scenario: Agent values never gain authority by themselves
- **WHEN** a value first stored by `observe` is later seen in another observation or replayed after a rebuild or migration
- **THEN** it still has no linking authority until the owner runs `promote_claim`

#### Scenario: Bridges are held
- **WHEN** an observation's linkable keys reach two or more distinct live people
- **THEN** the status is `held`, nothing is written to either person, and each pair not vetoed is queued for review with producer `observe_bridge`

#### Scenario: Unmatched evidence is not minted by default
- **WHEN** no linkable key locates a person and `if_unmatched` is `"return"`
- **THEN** nothing is written and the status is `ambiguous`, `not_found` or `insufficient_evidence` with candidates
- **AND** with `"create"`, a person carrying only agent claims is created and scored candidates are queued, unless a candidate already carries exactly these values as agent claims, which returns `ambiguous` and writes nothing

#### Scenario: Forget and refusals look alike
- **WHEN** a value is held by a forgotten person or refused by the claims ledger
- **THEN** it is listed in `unapplied` with the single reason `not_applied`, and no person is created or re-activated for it

#### Scenario: Retry-safe receipts
- **WHEN** an `idempotency_key` is replayed
- **THEN** the committed receipt for the same vault, principal, operation and key is returned when the request digest matches, `idempotency_key_reused` is raised when it does not, and forgetting the person erases the receipt

### Requirement: How a person was assembled and why two are or are not one
The engine SHALL provide `identity_api.how(engine, person)` and `identity_api.why(engine, a, b)` that explain identity from stored provenance without writing.

#### Scenario: How replays merges
- **WHEN** `how` is called for a person formed by merges
- **THEN** it returns merge steps oldest first with survivor, absorbed, time, source, basis, match key and undone flag, and values grouped by source and authority, paged with `has_more`
- **AND** a step whose basis key is now shared is flagged `merged_on_shared_identifier`

#### Scenario: Why explains a non-merge
- **WHEN** `why` is called for two different stored persons
- **THEN** it returns the `compare` result plus `not_merged_because` from `vetoed`, `contested`, `pending_review`, `below_review` or `shared_identifier_only`

#### Scenario: Forgotten person
- **WHEN** `how` or `why` names a forgotten person
- **THEN** `PersonNotFoundError` is raised exactly as for an unknown reference

### Requirement: Contested, shared and issuer-scoped identifiers
The engine SHALL treat a hard value as contested as soon as a second claimant with a contradicting name appears while it is held, as shared (no linking authority, weight `0`) when it is a role mailbox, has three or more concurrent contradicting holders or the owner asserted it shared, and SHALL compare account handles only within the same type and issuer.

#### Scenario: A second contradicting claimant contests immediately
- **WHEN** a record carries a hard value held by a live person and the names contradict
- **THEN** the record is held, the pair is queued with producer `contested_identifier`, and the pair reads `different` with basis `conflict` until the owner decides

#### Scenario: Sequential ownership is not sharing
- **WHEN** a value's tenures do not overlap
- **THEN** it is attributed by `as_of` and is neither shared nor contested

#### Scenario: A family landline becomes neutral
- **WHEN** a phone number has three concurrent holders whose names contradict
- **THEN** it links nobody, is not a blocking key, and the scorer's phone line is `shared_identifier` with weight `0`
- **AND** `assert_fact(kind="identifier_personal")` restores it, and `identifier_shared` demotes a value the rules did not

#### Scenario: Issuer scope
- **WHEN** two handles have the same type and value but different issuers
- **THEN** they neither link nor agree in the scorer

### Requirement: Review tokens are previews bound to evidence
The engine SHALL issue signed review tokens that bind vault, principal, action, the candidate or canonical pair, both lineage revisions, the recomputed scorer evidence and model version, key status, merge state, forget epoch, policy version and an expiry, and SHALL check them at commit after authorization and receipt replay.

#### Scenario: Check order at commit
- **WHEN** a decision is committed with a token
- **THEN** the authorization matrix is checked first (including token revocation and expiry), then a matching committed receipt is returned for a retry, then the signature (`review_token_invalid`), then the expiry (`review_token_expired`), then the recomputed evidence under `BEGIN IMMEDIATE` (`stale_review`)

#### Scenario: Evidence changed since shown
- **WHEN** either person gains a value, a key becomes shared or contested, or the model version changes after the token was issued
- **THEN** the decision fails with `stale_review` and nothing is merged or vetoed

#### Scenario: A token is not an approval
- **WHEN** an MCP client holds a valid token without a delegation flag for that family
- **THEN** it cannot commit; the owner commits through `ucontacts decide <token>`

#### Scenario: Reject and explain
- **WHEN** `explain_match` returns a candidate or `reject_merge` is called
- **THEN** `explain_match` includes `review_token` (with `confirmation_token` carrying the same value) and `reject_merge` requires one

## MODIFIED Requirements

### Requirement: Hard-identifier auto-merge and ambiguity fail-closed
The engine SHALL auto-merge records only on exact matches of hard-tier identifiers defined in `MERGE_TIER` that carry linking authority, SHALL treat email-family types as equivalent for matching, and SHALL fail closed on ambiguous, contested, bridging or vetoed hard links.

#### Scenario: Hard-key match absorbs or merges oldest-first
- **WHEN** `process_signal()` matches exactly one canonical person on a hard identifier with linking authority (`email`, `phone_e164`, `slack_uid`, `slack_email`, `github_handle`, `apple_contact_id`, `whatsapp_phone`, `whatsapp_user_jid`, `whatsapp_jid`, `imessage_id`, `teams_uid`, `notion_uid`, `zoom_email`, `calendar_email`, `linkedin_url`, `facebook_url`, `twitter_handle`, `instagram_handle`)
- **THEN** the signal's identifiers are added to that canonical and any matching pending merge candidates are confirmed as `'merged'`
- **AND** when two or more distinct live canonicals match, nothing is merged: the record is held and each unvetoed pair is queued for owner review

#### Scenario: Email-family equivalence and read ambiguity fail-closed
- **WHEN** an identifier of type `email`, `calendar_email`, `zoom_email`, or `slack_email` is looked up via `lookup_identifier()` at `as_of`
- **THEN** it matches stored rows across all four email-family types without retyping stored provenance
- **AND** if multiple distinct canonicals hold that normalized email at `as_of`, `lookup_identifier()` fails closed by returning `None` rather than picking an arbitrary winner

#### Scenario: Card-ambiguous hard link quarantine
- **WHEN** two distinct contact cards whose names contradict each other (`matching.names_contradict`: incompatible full names, the same surname with different given names, or a kinship or generational title on one side) claim the same hard identifier (such as a household email or reassigned address)
- **THEN** `_resolve_blocked_hard()` performs no merge, quarantines the disputed identifier onto a neutral cardless stub person, inserts canonical veto pairs between the stub and every claimant, and queues a review candidate with `source = "ambiguous_hard_link"` whatever its score
- **AND** a phonetic resemblance between the two names does not lift the block

#### Scenario: Time-sliced ownership restricts merge authority
- **WHEN** a hard identifier has closed historical intervals (`value_has_sliced_ownership()` is true)
- **THEN** `process_signal()` resolves the identifier at `as_of = signal.observed_at` for attribution only and does NOT exercise merge authority across prior and successor holders

#### Scenario: Opaque provider-handle stub collapse
- **WHEN** a hard identifier value matches `is_opaque_identity_name()` (such as a raw Slack `U0…` or AAD UUID handle) and an active non-owner stub person has that exact value as `preferred_name`
- **THEN** `process_signal()` does not add the stub to the hard-match set; `_queue_name_stub_candidates()` queues the pair for review with producer `opaque_name_stub` whatever its score, skips values with time-sliced ownership, and an owner veto still wins
