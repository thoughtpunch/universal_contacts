## ADDED Requirements

### Requirement: Contact facts are sourced, bitemporal Claims
The engine SHALL store every contact fact as a Claim with a source, an `asserted_by` of `owner`, `source`, `agent`, or `inferred`, a valid-time interval, and a recorded time. A Claim SHALL never be overwritten: a change is a new Claim that supersedes, retires, or retracts an earlier one. The engine MUST NOT store notes, interactions, tasks, deals, cadence, or scores as Claims.

#### Scenario: Claim shape and closed field set
- **WHEN** any writer records a contact fact
- **THEN** it is stored as `{claim_id, person_id, field, value, value_normalized, params, source, source_record_id, asserted_by, valid_from, valid_to, recorded_at, retracted_at, supersedes}`
- **AND** `field` is one of `name`, `nickname`, `email`, `phone`, `handle`, `url`, `organization`, `title`, `department`, `address`, `birthday`, `anniversary`, `relationship`

#### Scenario: A value that fails its normalizer is refused
- **WHEN** a writer asserts `phone` with a value that `normalize_phone_e164` cannot parse in the store's region, or `birthday` with `2024-13-40`
- **THEN** the engine raises `ClaimValueError` with `details.step` and `details.user_action`, and no Claim is written

#### Scenario: Fields outside the registry are refused
- **WHEN** a writer asserts a field named `notes` or `deal_stage`
- **THEN** the engine refuses it with `ClaimValueError` and `user_action` explaining that Universal Contacts stores contact data only

#### Scenario: Two colleagues share an employer
- **WHEN** a source asserts `organization = "Example Corp"` for two different people
- **THEN** both people hold an active `organization` Claim for that value and both cards show it

### Requirement: Survivorship projects the person card from active Claims
The engine SHALL build the person card deterministically from the Claims of the person's merge lineage, ranking owner over source (by trust rank) over agent over inferred, then recency. Multi-valued fields SHALL be a union with one `preferred` value; single-valued fields (`name`, `birthday`, `anniversary`) SHALL show one value and list the rest as `alternatives`. Every card value SHALL carry its `basis` and sources. `persons.preferred_name` SHALL be written only from the card's `name`.

#### Scenario: Governing claim and current values
- **WHEN** several Claims assert the same `(field, value_normalized)`
- **THEN** the governing Claim is the best by `(tier, trust_rank, latest valid_from, latest recorded_at, claim_id)` with tiers owner 0, source 1, agent 2, inferred 3 and `trust_rank` from the adapter manifest unless the owner overrides it
- **AND** the value is current at `as_of` when its governing Claim is not a retracted owner Claim (a denial) and its validity interval contains `as_of`

#### Scenario: Owner beats source
- **WHEN** a source asserts `birthday = 1980-04-02` and the owner asserts `birthday = 1980-04-03`
- **THEN** the card shows `1980-04-03` with `basis = owner` and lists `1980-04-02` under `alternatives`

#### Scenario: Owner retirement is not undone by a re-import
- **WHEN** the owner retires `email alice@example.com` with `valid_to = 2025-06-01` and the next Apple Contacts sync still carries that address
- **THEN** the address is not current on the card, `field_history` shows the source Claim, and `list_conflicts` reports a non-owner Claim asserting a value the owner retired

#### Scenario: Multi-valued union with a preferred value
- **WHEN** two sources assert different phone numbers and one carries `params.pref = 1`
- **THEN** the card lists both numbers and marks the `pref = 1` number as `preferred`

#### Scenario: Deterministic projection
- **WHEN** the card is built twice from the same Claims
- **THEN** both cards are byte-identical when serialized with `model_dump(mode="json")`

### Requirement: Conflicts stay reviewable and are never dropped
The engine SHALL report as conflicts: two current values of a single-valued field whose governing Claims share a tier; a lower-tier retire, retract, or replace aimed at a value governed by a higher tier; and a non-owner Claim asserting a value the owner denied or retired. `list_conflicts(reference)` SHALL return them. The owner resolves a conflict only by writing a Claim.

#### Scenario: Same-tier disagreement
- **WHEN** two sources with equal trust rank assert different current `name` values
- **THEN** the card picks one by the deterministic order and `list_conflicts` returns both values with their sources

#### Scenario: Agent retirement of an owner value
- **WHEN** an agent retires a phone number whose governing Claim is an owner Claim
- **THEN** the agent Claim is stored, the op result is `outranked`, the number stays current, and a conflict is listed

### Requirement: Agents update contact data through update_contact
The engine SHALL expose `update_contact(reference, changes, source_note, expected_revision, idempotency_key, dry_run)` with ops `add`, `replace`, `retire`, `retract`. A request SHALL apply atomically and return one result per op plus the new `contact_revision` and ETag. Writes over MCP SHALL be `asserted_by = agent`; a writer MUST NOT retract or supersede another writer's Claim.

#### Scenario: Atomic request with per-op results
- **WHEN** a request carries changes `{op, field, value, replaces?, params?, valid_from?, valid_to?}` and one op is refused
- **THEN** nothing is applied, each op reports `applied`, `no_op`, `outranked`, or `conflict`, and the ETag is `"<person_id>:<contact_revision>"`

#### Scenario: MCP writer identity
- **WHEN** a request arrives over MCP from client `hermes`
- **THEN** its Claims carry `asserted_by = agent` and `source = agent:hermes`

#### Scenario: Compare-and-swap on revision
- **WHEN** a request containing `replace`, `retire`, or `retract` carries an `expected_revision` that differs from the person's `contact_revision`
- **THEN** the engine returns `revision_conflict` with the current revision and applies nothing

#### Scenario: Revision is required for destructive ops
- **WHEN** a request containing `retire` omits `expected_revision`
- **THEN** the engine refuses it with a typed error whose `user_action` says to read the card first

#### Scenario: Idempotent retry
- **WHEN** a request is retried with the same `idempotency_key` and the same request digest
- **THEN** the stored response is replayed and no Claim, revision bump, or `claim_changed` event is added
- **AND** the same key with a different digest returns `idempotency_key_reused`

#### Scenario: Dry run writes nothing
- **WHEN** `dry_run` is true
- **THEN** the response carries the card diff, per-op results, and `would_queue_review`, and no Claim, review candidate, idempotency record, or revision bump is written

#### Scenario: Ambiguous outcome is flagged
- **WHEN** a request fails while committing or after a commit whose result was not observed
- **THEN** the error carries `operation_may_have_completed: true`; a failure before the transaction begins carries `false`

#### Scenario: Redirected and forgotten references
- **WHEN** `reference` is a merged-away `person_id`
- **THEN** the write applies to the survivor and the response carries `redirected_from`
- **AND** when `reference` names a forgotten person the engine returns `person_not_found`, exactly as for an unknown reference

#### Scenario: Retract a mistaken agent value
- **WHEN** an agent retracts a value it asserted
- **THEN** its Claim gets `retracted_at`, the value leaves the card unless another writer asserts it, and `field_history` still shows the retracted Claim

### Requirement: Agent Claims stay agent Claims until the owner promotes them
An agent Claim SHALL keep `asserted_by = agent` regardless of client confirmation. `promote_claim(claim_id)` SHALL be owner-only (the `review` write family) and SHALL append an owner Claim for the same value, keeping the agent Claim as provenance.

#### Scenario: Promotion
- **WHEN** the owner promotes an agent `title` Claim
- **THEN** an owner Claim with the same value is appended, the card `basis` becomes `owner`, and the agent Claim remains in `field_history`

### Requirement: Point-in-time reads and field history
The engine SHALL answer `get_card(reference, as_of, known_at)` using valid time for `as_of` and recorded time for `known_at`, and `field_history(reference, field)` with every Claim of the lineage ordered by `valid_from` then `recorded_at`.

#### Scenario: What was her number in 2024
- **WHEN** a phone Claim is valid from 2019-01-01 to 2025-03-01 and a newer one from 2025-03-01
- **THEN** `get_card(as_of=2024-06-01)` shows the older number and `get_card()` shows the newer one

#### Scenario: What did we believe last week
- **WHEN** a Claim was recorded yesterday
- **THEN** `get_card(known_at=<a week ago>)` does not show it

### Requirement: Every committed Claim write emits claim_changed
Each committed `update_contact`, `promote_claim`, owner Claim write, or source Claim change SHALL emit one `claim_changed` change event (feed provided by `stable-person-ids`) carrying `person_id`, the changed field names, and the new `contact_revision`, and MUST NOT carry values.

#### Scenario: Feed carries no contact values
- **WHEN** an agent adds an email
- **THEN** the feed event lists `fields: ["email"]` and the revision, and contains no address
