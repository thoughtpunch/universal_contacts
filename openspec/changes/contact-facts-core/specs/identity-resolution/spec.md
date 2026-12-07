## ADDED Requirements

### Requirement: Agent Claims never link or merge
Agent and inferred Claims on hard fields SHALL NOT hold tenures until the owner promotes them. Agent paths MAY use an existing tenure to locate a person. A Claim whose value another live person holds SHALL return `conflict: identifier_held` and queue a scored review candidate; a value tombstoned by forget SHALL return `conflict: identifier_unavailable`, name no one, and queue nothing.

#### Scenario: Agent adds an email another person holds
- **WHEN** an agent adds `bob@example.org` to person A and person B holds it
- **THEN** the request returns `identifier_held` with B's `person_id`, A and B stay separate, and a review candidate is pending even though the request applied nothing

#### Scenario: An agent's guess cannot cause a later auto-merge
- **WHEN** an agent adds `+15550100123` to A and a later Apple Contacts card for a different person carries that number
- **THEN** the card does not attach to A

### Requirement: Ledger stores join the forget registry
`claims` and `claim_allocations` SHALL be registered in `vault-forget-erasure`'s `FORGET_PURGERS`. A forget SHALL delete the forgotten lineage's Claims, their allocations, and inbound `relationship` Claims that resolve into it, and SHALL pass the lineage's own Claim keys to the tombstone step scoped by Claim interval. Claim writes SHALL refuse a forgotten lineage.

#### Scenario: Forgetting a previous holder of a transferred number
- **WHEN** a number moved from F to G in 2024 and F is forgotten
- **THEN** F's Claims and their allocations are gone, G's Claims and tenure for the number are untouched, and G's card still shows it

#### Scenario: Purger coverage
- **WHEN** the forget coverage test inspects every table with a person column
- **THEN** `claims` and `claim_allocations` are each covered by a registered purger

## MODIFIED Requirements

### Requirement: Name variant promotion and candidate-only LLM name inference
The engine SHALL derive `persons.preferred_name` only from the person's surviving `name` Claim under Claim survivorship, SHALL record observed display names as name variants and inferred name Claims without letting them outrank owner or source names, and SHALL keep LLM-inferred names strictly candidate-only.

#### Scenario: Name variant promotion hierarchy
- **WHEN** `_record_name_variant()` processes a valid non-geo display name on a signal
- **THEN** it ignores `llm-name-inference` sources completely and upserts the variant into `name_variants`
- **AND** `persons.preferred_name` is written only from the card's surviving `name` value, in the same transaction as the Claim, merge, undo or split that changed it: an owner `name` Claim governs, a trusted-source `name` beats agent and inferred names, and the count rule (`observed_count >= 3` and strictly above the incumbent) yields only an `inferred` `name` Claim that governs when no higher tier names the person
- **AND** opaque handle names (`is_opaque_identity_name()`) and derived placeholders (`email_local_part`) are never `name` Claims, stay in `name_variants`, and are replaced as soon as any `name` Claim exists

#### Scenario: A source rename never overrides the owner
- **WHEN** the owner has a `name` Claim and Apple Contacts later changes the card's name
- **THEN** the source `name` Claim is recorded, listed under `alternatives`, and `preferred_name` keeps the owner's value

#### Scenario: Batch LLM name inference stays candidate-only
- **WHEN** `infer_name_candidates()` processes name-poor email-backed non-owner persons
- **THEN** it fails closed when no `LLMProvider` is available, stores proposals with `confidence >= 0.5` as `'pending'` in `name_candidates` without writing a Claim or `persons.preferred_name`, and promotes a candidate only when `accept_name_candidate()` writes an owner `name` Claim
