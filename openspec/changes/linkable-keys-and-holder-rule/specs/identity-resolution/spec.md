## ADDED Requirements

### Requirement: Only linkable keys can be hard identifiers
`normalization.is_linkable_key(identifier_type, normalized)` SHALL be the single ingest-boundary predicate for opening a tenure or locating a person by a hard key. Role mailboxes, placeholders, and truncated or non-person profile URLs SHALL NOT be linkable; such values MAY be stored as Claims with `params.linkable = false` and SHALL be evidence only.

#### Scenario: Truncated or non-person LinkedIn URLs
- **WHEN** a source carries `linkedin.com/in`, `linkedin.com/in/`, a `/pub/` URL, a `/groups/` URL, or `/profile/view?id=` as a `linkedin_url`
- **THEN** none opens a tenure, locates a person, or merges anyone

#### Scenario: Role mailbox is evidence only
- **WHEN** two cards both carry `info@example.com`
- **THEN** the address is shown on both cards and does not link them

#### Scenario: Existing non-linkable rows are migrated
- **WHEN** the cutover meets an `identifiers` row whose key is not linkable
- **THEN** its Claim carries `linkable = false` and its tenure is closed

### Requirement: One issuer-qualified link key
`link_key` SHALL be the one eligibility rule that linking, lookup, blocking and scoring use. A tenant-scoped type SHALL be keyed `<issuer>/<normalized>`; a tenant-scoped value without an issuer SHALL fail closed as non-linkable evidence (`issuer_missing`), and a lookup of one without an issuer SHALL return `issuer_required`.

#### Scenario: Same handle in two workspaces
- **WHEN** two people carry the Slack ID `U0001` from workspaces `T1` and `T2`
- **THEN** they hold different keys, neither is contested, and a lookup with issuer `T1` finds only the first

#### Scenario: Missing issuer
- **WHEN** a source supplies a Slack ID with no workspace
- **THEN** the Claim is stored with `linkable = false`, it is no claimant, and no lookup, blocking or score uses it

### Requirement: One holder rule drives the linking index
For each link key and instant, `key_status` SHALL count claimants (live lineages whose governing statement is an owner or source `assert`) before any tenure exists and return `shared`, `held(P)`, `contested(A, B)` or `unheld`. `reconcile_tenure` SHALL be the only writer of `identifiers`, which SHALL hold only `held` runs, reconciled in the same transaction as every Claim transition, merge, undo, split and forget; replay SHALL reconcile before attachment.

#### Scenario: Status order
- **WHEN** a key has an owner `identifier_shared` statement or three or more claimants, one claimant (or one owner claimant over source claimants), two claimants at the best tier, or none
- **THEN** `key_status` is `shared`, `held`, `contested` or `unheld` respectively, in that precedence

#### Scenario: Card, lookup, and replay agree
- **WHEN** a number is corrected, transferred to another person, split off, and the store is replayed
- **THEN** at every instant `get_card`, `lookup_identifier`, and the replayed store name the same holder

#### Scenario: Stale re-import of a denied value
- **WHEN** the owner denied a number and a re-import asserts it
- **THEN** no tenure opens and no signal attaches by it

#### Scenario: Future-dated Claim
- **WHEN** the owner asserts a number valid from next month
- **THEN** `lookup_identifier` finds the person only for instants from that date

#### Scenario: Second claimant is counted before a tenure exists
- **WHEN** two source cards for different people carrying the same number are ingested in one batch
- **THEN** `key_status` is `contested` from the first instant, no `identifiers` row is ever written for it, and exactly one review item exists

#### Scenario: Third claimant makes the value shared
- **WHEN** a third live person's source card asserts a contested number
- **THEN** `key_status` is `shared`, the review item is closed as shared, the number shows on all three cards, locates no one, and scores weight 0

#### Scenario: Shared and single-holder history coexist
- **WHEN** a number was held by F until 2024 and has been shared by three people since
- **THEN** a lookup `as_of` 2023 returns F, a lookup `as_of` now returns `shared` with no holder, and the one-open-holder index is never violated

#### Scenario: Owner decides a contest
- **WHEN** the owner asserts the contested number for A
- **THEN** `key_status` is `held(A)`, the source claim on B stays visible as outranked, and the review item closes

#### Scenario: Agent writes to a contested value
- **WHEN** an agent adds a contested number to a person through `update_contact`
- **THEN** the value is stored as an `agent` Claim, the op reports `conflict: identifier_contested` without naming a holder, and the claimant set is unchanged

## MODIFIED Requirements

### Requirement: Hard-identifier auto-merge and ambiguity fail-closed
The engine SHALL attach a record to a person only on an exact match of a linkable hard-tier identifier from `MERGE_TIER` that the person holds under the holder rule, SHALL treat email-family types as equivalent for matching, and SHALL fail closed on contested, shared, bridging or vetoed hard links without creating any stub person.

#### Scenario: Hard-key match absorbs or merges oldest-first
- **WHEN** `process_signal()` matches exactly one canonical person on a linkable hard identifier that person holds (`email`, `phone_e164`, `slack_uid`, `slack_email`, `github_handle`, `apple_contact_id`, `whatsapp_phone`, `whatsapp_user_jid`, `whatsapp_jid`, `imessage_id`, `teams_uid`, `notion_uid`, `zoom_email`, `calendar_email`, `linkedin_url`, `facebook_url`, `twitter_handle`, `instagram_handle`)
- **THEN** the signal's identifiers are recorded as Claims on that person and any matching pending merge candidates are confirmed as `'merged'`
- **AND** when its keys reach two or more distinct live people, nothing is merged and the record is held for owner review as one bridge item per card

#### Scenario: Email-family equivalence and read ambiguity fail-closed
- **WHEN** an identifier of type `email`, `calendar_email`, `zoom_email`, or `slack_email` is looked up via `lookup_identifier()` at `as_of`
- **THEN** it matches across all four email-family types without retyping stored provenance
- **AND** a key that is `contested` or `shared` at `as_of` returns that status and no holder rather than picking an arbitrary winner

#### Scenario: Card-ambiguous hard link quarantine
- **WHEN** two distinct contact cards whose names contradict each other (`matching.names_contradict`) claim the same hard identifier over overlapping instants (such as a household email or reassigned address)
- **THEN** `_resolve_blocked_hard()` performs no merge, creates no stub person and no stub veto pairs, `key_status` is `contested` so neither card holds the identifier for the overlap, and a review candidate with `source = "ambiguous_hard_link"` is queued whatever its score
- **AND** a phonetic resemblance between the two names does not lift the block

#### Scenario: Existing quarantine stubs are retired
- **WHEN** the cutover meets a cardless stub person that holds a quarantined identifier
- **THEN** the identifier's tenure is re-derived from Claims, the stub holds nothing, and its veto pairs are kept as history without blocking any pair

#### Scenario: Time-sliced ownership restricts merge authority
- **WHEN** a hard identifier has consecutive `held` runs for different people
- **THEN** `process_signal()` resolves the identifier at `as_of = signal.observed_at` for attribution only and does NOT exercise merge authority across prior and successor holders

#### Scenario: Opaque provider-handle stub collapse
- **WHEN** a hard identifier value matches `is_opaque_identity_name()` (such as a raw Slack `U0…` or AAD UUID handle) and an active non-owner stub person has that exact value as `preferred_name`
- **THEN** `process_signal()` includes that stub in the hard-match set so the resolved real person absorbs it
