## ADDED Requirements

### Requirement: A Claim never merges people
Writing a Claim on a hard field (`email`, `phone`, or a `handle` that is `hard` in `MERGE_TIER`) SHALL NEVER merge two people. A value held by another live person SHALL return `conflict: identifier_held` and queue a scored review candidate with producer `contact_claim`. A value held by a forgotten person SHALL return `conflict: identifier_unavailable`, name no one, and queue nothing.

#### Scenario: Agent adds an email another person holds
- **WHEN** an agent adds `bob@example.org` to person A and person B holds it
- **THEN** the request returns `conflict: identifier_held` with B's `person_id`, no Claim is written on A, A and B stay separate, and a review candidate for (A, B) is pending

#### Scenario: Review candidate survives an atomic refusal
- **WHEN** that conflict makes the whole request refuse
- **THEN** the review candidate is still committed, and a dry run reports `would_queue_review` instead of writing it

### Requirement: Only owner and source Claims enter the linking index
Owner and source Claims on hard fields SHALL open a tenure in `identifiers` through `insert_identifier` when the value is free. Agent and inferred Claims on hard fields SHALL be stored only in `claims` and MUST NOT enter `identifiers` until the owner promotes them.

#### Scenario: An agent's guess cannot cause a later auto-merge
- **WHEN** an agent adds `+15550100123` to person A and a later Apple Contacts card for a different person carries that number
- **THEN** the card is not attached to A by hard-identifier match, because the number never entered `identifiers`

#### Scenario: Owner retirement closes tenure
- **WHEN** the owner retires a phone number with `valid_to = 2025-03-01`
- **THEN** `record_identifier_release` closes the `identifiers` interval at that instant, so the number can later belong to someone else

### Requirement: Forget purges Claims
`forget_person` SHALL delete every Claim of the forgotten person's lineage in the same transaction as the tombstone, every Claim write SHALL refuse a forgotten lineage, and `unforget_person` SHALL NOT restore purged Claims.

#### Scenario: Forget then re-import
- **WHEN** a person is forgotten and the next sync re-reads their card
- **THEN** no Claim exists for them, no new Claim is written, and their identifiers stay bound to the tombstone
