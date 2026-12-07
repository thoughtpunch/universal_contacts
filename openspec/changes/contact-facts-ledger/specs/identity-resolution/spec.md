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

### Requirement: One entitlement rule drives the linking index
A person SHALL hold a linkable hard value at instant t exactly when the value's governing statement at t is an owner or source `assert` for that person. `reconcile_tenure` SHALL recompute `identifiers` from this rule in the same transaction as every Claim transition, merge, undo, split, and forget, and replay SHALL reconcile before attachment.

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

### Requirement: Agent Claims never link or merge
Agent and inferred Claims on hard fields SHALL NOT hold tenures until promoted. Agent paths MAY use an existing tenure to locate a person. A Claim whose value another live person holds SHALL return `conflict: identifier_held` and queue a scored review candidate; a value tombstoned by forget SHALL return `conflict: identifier_unavailable`, name no one, and queue nothing.

#### Scenario: Agent adds an email another person holds
- **WHEN** an agent adds `bob@example.org` to person A and person B holds it
- **THEN** the request returns `identifier_held` with B's `person_id`, A and B stay separate, and a review candidate is pending even though the request applied nothing

#### Scenario: An agent's guess cannot cause a later auto-merge
- **WHEN** an agent adds `+15550100123` to A and a later Apple Contacts card for a different person carries that number
- **THEN** the card does not attach to A

### Requirement: Ledger stores join the forget cascade
The `vault-security` forget cascade SHALL delete the forgotten lineage's Claims, inbound `relationship` Claims that resolve into it, and its idempotency receipts, and SHALL tombstone the lineage's own Claim keys scoped by Claim interval. Claim writes SHALL refuse a forgotten lineage.

#### Scenario: Forgetting a previous holder of a transferred number
- **WHEN** a number moved from F to G in 2024 and F is forgotten
- **THEN** F's Claims are gone, G's Claims and tenure for the number are untouched, and G's card still shows it
