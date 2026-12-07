## ADDED Requirements

### Requirement: Only linkable keys can be hard identifiers
`normalization.is_linkable_key(identifier_type, normalized)` SHALL be the single ingest-boundary predicate for opening a tenure or locating a person by a hard key. Role mailboxes, placeholders, and truncated profile URLs SHALL NOT be linkable; such values MAY be stored as Claims with `params.linkable = false` and SHALL be evidence only.

#### Scenario: Truncated or non-person LinkedIn URLs
- **WHEN** a source carries `linkedin.com/in`, `linkedin.com/in/`, a `/pub/` URL, a `/groups/` URL, or `/profile/view?id=` as a `linkedin_url`
- **THEN** none opens a tenure, locates a person, or merges anyone

#### Scenario: Role mailbox
- **WHEN** two cards both carry `info@example.com`
- **THEN** the address is shown on both cards and does not link them

#### Scenario: Existing non-linkable rows are migrated
- **WHEN** the backfill meets an `identifiers` row whose key is not linkable
- **THEN** its Claim is stored with `linkable = false` and its tenure is closed

### Requirement: One issuer-qualified link key
`link_key` SHALL be the one eligibility rule that linking, lookup, blocking and scoring use. A tenant-scoped type SHALL be keyed `<issuer>/<normalized>`; a tenant-scoped value without an issuer SHALL fail closed as non-linkable evidence (`issuer_missing`), and a lookup of one without an issuer SHALL return `issuer_required`.

#### Scenario: Same handle in two workspaces
- **WHEN** two people carry the Slack ID `U0001` from workspaces `T1` and `T2`
- **THEN** they hold different keys, neither is contested, and a lookup with issuer `T1` finds only the first

#### Scenario: Missing issuer
- **WHEN** a source supplies a Slack ID with no workspace
- **THEN** the Claim is stored with `linkable = false`, it is no claimant, and no lookup, blocking or score uses it

### Requirement: One holder rule drives the linking index
For each link key and instant, `key_status` SHALL count claimants (live lineages whose governing statement is an owner or source `assert`) before any tenure exists and return `shared`, `held(P)`, `contested(A, B)` or `unheld`. `identifiers` SHALL hold only `held` runs, reconciled in the same transaction as every Claim transition, merge, undo, split and forget; replay SHALL reconcile before attachment.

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

#### Scenario: Overlapping holders are contested
- **WHEN** source Claims for two live people would hold the same number over overlapping instants
- **THEN** neither holds it for the overlap and the pair is queued for owner review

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

### Requirement: Agent Claims never link or merge
Agent and inferred Claims on hard fields SHALL NOT hold tenures until promoted. Agent paths MAY use an existing tenure to locate a person. A Claim whose value another live person holds SHALL return `conflict: identifier_held` and queue a scored review candidate; a value tombstoned by forget SHALL return `conflict: identifier_unavailable`, name no one, and queue nothing.

#### Scenario: Agent adds an email another person holds
- **WHEN** an agent adds `bob@example.org` to person A and person B holds it
- **THEN** the request returns `identifier_held` with B's `person_id`, A and B stay separate, and a review candidate is pending even though the request applied nothing

#### Scenario: An agent's guess cannot cause a later auto-merge
- **WHEN** an agent adds `+15550100123` to A and a later Apple Contacts card for a different person carries that number
- **THEN** the card does not attach to A

### Requirement: Ledger stores join the forget cascade
The `vault-security` forget cascade SHALL delete the forgotten lineage's Claims, their split allocations, and inbound `relationship` Claims that resolve into it (receipts are erased by the cascade's own receipt step), and SHALL tombstone the lineage's own Claim keys scoped by Claim interval. Claim writes SHALL refuse a forgotten lineage.

#### Scenario: Forgetting a previous holder of a transferred number
- **WHEN** a number moved from F to G in 2024 and F is forgotten
- **THEN** F's Claims are gone, G's Claims and tenure for the number are untouched, and G's card still shows it
