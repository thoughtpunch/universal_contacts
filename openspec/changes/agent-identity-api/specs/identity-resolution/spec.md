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

#### Scenario: Only an explicit binding binds
- **WHEN** the owner recorded `assert_fact(kind="reference_binding", value=<reference>)` for one person, the query equals that reference after normalization, and no other candidate matched on a name, alias or linkable key
- **THEN** the level is `same` with basis `owner`
- **AND** an owner alias equal to the query, without a binding assertion, is only retrieval evidence (`matched_fields` includes `alias`) and the pair is scored

#### Scenario: Levels come from the bands
- **WHEN** a pair is scored
- **THEN** its band value is the calibrated probability for a population validated by the evaluation and the raw posterior otherwise, and it is `likely_same` at a band value of at least `matching.LIKELY_SAME_THRESHOLD` (`0.95`, a new agent decision threshold), `possibly_same` at `0.20` or above or under the scorer's exact-full-name exception, `unlikely_same` when any evidence line has non-zero weight, and `insufficient_evidence` otherwise
- **AND** the response carries `raw_posterior`, `calibrated`, `band_source`, `review_eligible` and `model_version`, and `probability` is the calibrated value for a validated population and `null` otherwise

#### Scenario: Review eligibility is independent of the level
- **WHEN** a pair's raw posterior reaches review but its calibrated band value is below `0.20`
- **THEN** the level is `unlikely_same`, `review_eligible` is `true`, and the pair stays in the review queue

#### Scenario: Match key is compact and ordered
- **WHEN** a scored pair has positive name and domain evidence and a phone conflict
- **THEN** `match_key` is `+NAME+DOMAIN-PHONE`: positive families in the fixed order `NAME`, `EMAIL`, `DOMAIN`, `EMPLOYER`, `PHONE`, `ACCOUNT`, `CITY`, `TITLE`, then negative families in the same order; an identifier basis gives the key's token and an owner basis gives `+OWNER`

### Requirement: Retrieval for partial descriptions
The engine SHALL retrieve candidates for `resolve` and `compare` separately from judging them, from linkable keys, the derived name and attribute indexes, FTS over `persons_fts` and name variants, and the review queue's blocking keys, and SHALL record each candidate's `matched_fields`.

#### Scenario: Index contents
- **WHEN** the indexes are built
- **THEN** the name index holds native-script, written-order, reversed two-token, folded, mononym and alias keys made by the key functions of `name-folding-and-scorer-v3`, and the attribute index pairs name tokens with organisation, mail domain and the locality of the stated `location`

#### Scenario: Bob from Acme
- **WHEN** the query is `"Bob from Acme"` or `{names: ["Bob"], org: "Acme"}` and two people named Bob hold Acme as organisation or mail domain
- **THEN** both are returned with `matched_fields` containing `given_name` and `org` or `domain`, the status is `insufficient_evidence`, and `needed_to_disambiguate` lists `surname` first

#### Scenario: Family-first and native script
- **WHEN** a person's name is stored family-first or in a non-Latin script and the query writes it the same way
- **THEN** the person is retrieved by the `native` or `ordered` key, and two names with identical ordered native tokens score `exact_full_name` whatever given and family parts the name parser assigns

#### Scenario: Mononym retrieval without judgment
- **WHEN** the query is a single name token held exactly as a person's whole name
- **THEN** that person is returned as a candidate with `matched_fields` `mononym` and the status is `insufficient_evidence`

#### Scenario: Reversed and folded keys retrieve only
- **WHEN** a candidate is found only by the reversed two-token key or only by a folded key
- **THEN** its `matched_fields` contains `name_order_swapped` or `name_folded`, and the judgment is the scorer's, which never treats either match alone as an exact full name

#### Scenario: Forgotten people are never retrieved
- **WHEN** any retrieval path reaches a forgotten person
- **THEN** that person is dropped before scoring, and the response equals the response for a store without them

### Requirement: City retrieval reads stated locations
The attribute index SHALL build city keys only from the localities of surviving `location` claims (the stated location of `location-enrichment`). A `phone_location` locality SHALL join retrieval only when the caller passes `include_phone_location: true`, and then as the separate matched field `phone_location`, never as an indexed city key and never as a `CITY` token in `match_key`.

#### Scenario: Stated city finds Bob
- **WHEN** the query is `{names: ["Bob"], city: "Denver"}` and one Bob has a surviving `location` claim whose locality is Denver
- **THEN** that Bob is a candidate with `matched_fields` containing `given_name` and `city`

#### Scenario: Area code alone does not find Bob
- **WHEN** the query is `{names: ["Bob"], city: "Denver"}` and the only Bob linked to Denver has it only as a `phone_location`
- **THEN** that Bob does not match the city: he is not among the people matching every supplied field, and his `matched_fields` never contain `city`
- **AND** with `include_phone_location: true` he matches every supplied field through matched field `phone_location`, and his `match_key` carries no `CITY` token

#### Scenario: No city claims exist
- **WHEN** the index is built
- **THEN** it reads no field named `city`; its only city inputs are `location` claims and, at query time and on opt-in, `phone_location` values

### Requirement: Derived retrieval index is rebuildable and forgettable
The name and attribute index tables (`identity_name_keys`, `identity_attribute_keys`) SHALL be derived state: rebuilt with the projection, updated in the same transaction as every claim, merge, undo, split and forget that changes their inputs, holding no value absent from a claim or name variant, and purged by a purger registered in the purger registry of `vault-forget-erasure`.

#### Scenario: Rebuild equals incremental
- **WHEN** the projection is rebuilt from source records after a sequence of claims, merges, an undo and a split
- **THEN** both index tables are row-for-row equal to their incrementally maintained state

#### Scenario: Forget purges the index
- **WHEN** a person is forgotten
- **THEN** the registered purger deletes every index row of the lineage in the forget transaction, and no retrieval path returns them

### Requirement: Resolve a reference or an attribute set
The engine SHALL provide `identity_api.resolve(engine, query, *, limit=5, include_phone_location=False)` returning `resolved`, `ambiguous`, `not_found` or `insufficient_evidence`, decided over all scored candidates before `limit`, with ranked candidates on every status.

#### Scenario: When resolved is claimed
- **WHEN** exactly one candidate is `same` and no candidate is `different` by a contested key, or the top candidate is `likely_same` with `calibrated: true` and no other candidate is `review_eligible` or has a band value of `0.20` or above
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
- **THEN** they are ordered by level, band value, number of matched fields and `person_id`; `limit` defaults to 5 and is capped at 20; the response stays under 12,000 characters, trimming reasons before candidates and setting `truncated: true`

#### Scenario: Read-only and deterministic
- **WHEN** `resolve` runs twice on an unchanged store with the same query
- **THEN** the responses are identical and the store's change counter is unchanged

#### Scenario: Invalid query
- **WHEN** the query is empty, names an unknown handle type, or carries more than 20 values
- **THEN** `InvalidQueryError` is raised with a `user_action`

### Requirement: Compare two references or virtual records
The engine SHALL provide `identity_api.compare(engine, a, b, *, include_phone_location=False)` where each side is a reference or an attribute set scored as a virtual record that is never stored, returning the judgment, Explanation, `matched_fields` and a `next_action` from `already_same`, `vetoed`, `held`, `propose_merge`, `observe`, `none`.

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
- **THEN** it still has no linking authority until the owner promotes it through the CLI promotion of `contact-facts-core`

#### Scenario: Bridges are held
- **WHEN** an observation's linkable keys reach two or more distinct live people
- **THEN** the status is `held`, nothing is written to either person, and one review item is queued with producer `observe_bridge`

#### Scenario: Unmatched evidence is not minted by default
- **WHEN** no linkable key locates a person and `if_unmatched` is `"return"`
- **THEN** nothing is written and the status is `ambiguous`, `not_found` or `insufficient_evidence` with candidates
- **AND** with `"create"`, a person carrying only agent claims is created and scored candidates are queued, unless a candidate already carries exactly these values as agent claims, which returns `ambiguous` and writes nothing

#### Scenario: Forget and refusals look alike
- **WHEN** a value is held by a forgotten person or refused by the claims ledger
- **THEN** it is listed in `unapplied` with the single reason `not_applied`, and no person is created or re-activated for it

#### Scenario: Retry-safe receipts
- **WHEN** an `idempotency_key` is replayed
- **THEN** the committed receipt in the `operation_receipts` of `vault-authorization-and-receipts` for the same vault, principal, operation and key is returned when the request digest matches, `idempotency_key_reused` is raised when it does not, and forgetting the person erases the receipt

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

### Requirement: Judgments consume the holder rule
The engine SHALL read contest, linkability and issuer scope from the holder rule of `linkable-keys-and-holder-rule` (`is_linkable_key`, `link_key`, `key_status`) and SHALL define only how judgments and location react to it; scoring reads it through `name-folding-and-scorer-v3`.

#### Scenario: Contested pair
- **WHEN** `key_status` marks a hard value `contested` between two live people
- **THEN** their pair reads `different` with basis `conflict` and `next_action` `held`, and no quarantine stub person is created

#### Scenario: Only held keys locate
- **WHEN** `resolve`, `compare` or `observe` looks up a key whose `key_status` at the instant is `shared`, `contested` or `unheld`, or a value that is not linkable
- **THEN** the key locates no person, and the candidate, if retrieved another way, is judged without it

#### Scenario: Issuer scope
- **WHEN** two handles have the same type and value but their issuer-scoped link keys are not comparable
- **THEN** they neither locate nor link each other

### Requirement: Review listing includes held cases
The engine SHALL provide `review.list_review_items(engine, *, min_level=None, cursor=None, limit=20)` whose default result contains every open review item whatever its level.

#### Scenario: Held cases are never filtered out by default
- **WHEN** the listing is called without `min_level`
- **THEN** it returns `review_eligible` candidates, contested pairs, bridge holds, opaque-stub pairs and `observe_bridge` pairs, held and contested items first, then by band value
- **AND** `min_level` filters only when the caller passes it

### Requirement: Review tokens are previews bound to evidence
The engine SHALL bind every identity decision token to the action, the candidate or canonical pair, both lineage revisions, the recomputed scorer evidence and model version, the `key_status` of both people's keys, the merge state and the forget epoch, and SHALL register `identity_api.verify_binding` as the verifier `ucontacts decide` calls for identity actions.

#### Scenario: Token mechanics belong to row 2b
- **WHEN** a token is issued, stored or committed
- **THEN** its format, TTL, `pending_decisions` row, the owner command `ucontacts decide <token>`, the check order, the error table and the receipts are those of `vault-authorization-and-receipts`, and this change adds only the identity binding

#### Scenario: Evidence changed since shown
- **WHEN** either person gains a value, a key's holder status changes, or the model version changes after the token was issued
- **THEN** `verify_binding`, recomputed under `BEGIN IMMEDIATE`, raises the `StaleDecisionError` of `vault-authorization-and-receipts` and nothing is merged or vetoed

#### Scenario: A token is not an approval
- **WHEN** an MCP client holds a valid token without a delegation flag for that family
- **THEN** it cannot commit; the owner commits through `ucontacts decide <token>`, owned by `vault-authorization-and-receipts`

#### Scenario: Reject and explain
- **WHEN** `explain_match` returns a candidate or `reject_merge` is called
- **THEN** `explain_match` includes `review_token` (with `confirmation_token` carrying the same value) and `reject_merge` requires one

## MODIFIED Requirements

### Requirement: Hard-identifier auto-merge and ambiguity fail-closed
The engine SHALL auto-merge records only on exact matches of hard-tier identifiers defined in `MERGE_TIER` that carry linking authority, SHALL treat email-family types as equivalent for matching, and SHALL fail closed on ambiguous, contested, bridging or vetoed hard links.

#### Scenario: Hard-key match absorbs or merges oldest-first
- **WHEN** `process_signal()` matches exactly one canonical person on a hard identifier with linking authority (`email`, `phone_e164`, `slack_uid`, `slack_email`, `github_handle`, `apple_contact_id`, `whatsapp_phone`, `whatsapp_user_jid`, `whatsapp_jid`, `imessage_id`, `teams_uid`, `notion_uid`, `zoom_email`, `calendar_email`, `linkedin_url`, `facebook_url`, `twitter_handle`, `instagram_handle`)
- **THEN** the signal's identifiers are added to that canonical and any matching pending merge candidates are confirmed as `'merged'`
- **AND** when two or more distinct live canonicals match, nothing is merged: the record is held as one owner review item per card (the bridge hold of `0b close-out`, reviewed through `owner-bridge-review`)

#### Scenario: Email-family equivalence and read ambiguity fail-closed
- **WHEN** an identifier of type `email`, `calendar_email`, `zoom_email`, or `slack_email` is looked up via `lookup_identifier()` at `as_of`
- **THEN** it matches stored rows across all four email-family types without retyping stored provenance
- **AND** if multiple distinct canonicals hold that normalized email at `as_of`, `lookup_identifier()` fails closed by returning `None` rather than picking an arbitrary winner

#### Scenario: Card-ambiguous hard link quarantine
- **WHEN** two distinct contact cards whose names contradict each other (`matching.names_contradict`: incompatible full names, the same surname with different given names, or a kinship or generational title on one side) claim the same hard identifier over overlapping instants (such as a household email or reassigned address)
- **THEN** `_resolve_blocked_hard()` performs no merge and creates no stub person; under the holder rule of `linkable-keys-and-holder-rule` neither card holds the identifier for the overlap, and a review candidate with `source = "ambiguous_hard_link"` is queued whatever its score
- **AND** a phonetic resemblance between the two names does not lift the block

#### Scenario: Time-sliced ownership restricts merge authority
- **WHEN** a hard identifier has closed historical intervals (`value_has_sliced_ownership()` is true)
- **THEN** `process_signal()` resolves the identifier at `as_of = signal.observed_at` for attribution only and does NOT exercise merge authority across prior and successor holders

#### Scenario: Opaque provider-handle stub collapse
- **WHEN** a hard identifier value matches `is_opaque_identity_name()` (such as a raw Slack `U0…` or AAD UUID handle) and an active non-owner stub person has that exact value as `preferred_name`
- **THEN** `process_signal()` does not add the stub to the hard-match set; `_queue_name_stub_candidates()` queues the pair for review with producer `opaque_name_stub` whatever its score, skips values with time-sliced ownership, and an owner veto still wins
