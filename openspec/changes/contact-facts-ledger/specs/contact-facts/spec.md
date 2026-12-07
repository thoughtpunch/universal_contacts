## ADDED Requirements

### Requirement: Contact facts are sourced, bitemporal Claims
The engine SHALL store every contact fact as a Claim with a `kind` (`assert` or `deny`), a source, an `asserted_by` of `owner`, `source`, `agent`, or `inferred`, a valid-time interval, and a recorded time. A Claim SHALL never be overwritten; a change is a new Claim. The engine MUST NOT store notes, interactions, tasks, deals, cadence, or scores as Claims.

#### Scenario: Closed field set
- **WHEN** a writer asserts a field named `notes`
- **THEN** the engine raises `ClaimValueError` whose `user_action` says Universal Contacts stores contact data only, and nothing is written

#### Scenario: A value that fails its normalizer is refused
- **WHEN** a writer asserts `birthday = 2024-13-40`
- **THEN** the engine raises `ClaimValueError` and writes nothing

#### Scenario: Colleagues share an employer
- **WHEN** a source asserts `organization = "Example Corp"` for two people
- **THEN** both cards show it

#### Scenario: Same-instant add and retire
- **WHEN** a value is added and retired at the same injected `now`
- **THEN** both Claims are stored with the empty interval `[now, now)` and the value is never current

### Requirement: Authority is stamped at the ingestion boundary
`asserted_by` SHALL be set by the path a value enters through: owner CLI → `owner`; Apple Contacts, file import, vdir snapshot → `source`; `observe`, agent JSONL, msgvault, MCP `update` → `agent`; rules → `inferred`. It SHALL be kept through replay and migration. Only the owner SHALL promote an agent Claim, through the CLI (`admin` family).

#### Scenario: Agent Claims stay agent Claims
- **WHEN** an MCP client confirms an `update_contact` request
- **THEN** its Claims carry `asserted_by = agent` and `source = agent:<client>`

#### Scenario: Promotion
- **WHEN** the owner runs `promote` on an agent `title` Claim
- **THEN** an owner Claim with the same value is appended and the agent Claim remains in `field_history`

### Requirement: Point-in-time survivorship
The card at `(as_of, known_at)` SHALL be computed in this order: statements visible at `known_at`; the merge lineage and split allocations as of `known_at`; statements whose interval contains `as_of`; supersession among those applicable statements only; then per value the best tier, then trust rank, then latest record. A governing `deny` SHALL make the value not current. The result SHALL be deterministic.

#### Scenario: Disjoint tenures of one value
- **WHEN** a number is asserted for 2015–2018 and, recorded later, again from 2023
- **THEN** `get_card(as_of=2016-06-01)` shows the number and `get_card(as_of=2020-06-01)` does not

#### Scenario: A superseding statement with a disjoint interval hides nothing
- **WHEN** a 2015–2018 assertion of a number is superseded by a later statement valid only from 2023
- **THEN** `get_card(as_of=2016-06-01)` still shows the 2015–2018 assertion, and `get_card(as_of=2024-01-01)` shows only the superseding one

#### Scenario: What did we believe last week
- **WHEN** a Claim was recorded yesterday, or a merge happened yesterday
- **THEN** `get_card(known_at=<a week ago>)` shows neither

#### Scenario: Owner beats source
- **WHEN** a source asserts `birthday = 1980-04-02` and the owner asserts `1980-04-03`
- **THEN** the card shows `1980-04-03` with `basis = owner` and lists the other under `alternatives`

#### Scenario: Retirement masks lower tiers from its date only
- **WHEN** the owner retires `alice@example.com` at 2025-06-01 and Apple Contacts still asserts it
- **THEN** the address is current for `as_of` before 2025-06-01, not current after, and `list_conflicts` reports the masked source Claim

#### Scenario: Authority before source preference
- **WHEN** the owner marks one phone preferred and a source marks another `PREF=1`
- **THEN** the card's `preferred` phone is the owner's

#### Scenario: Deterministic card
- **WHEN** the card is built twice from the same Claims
- **THEN** the serialized cards are byte-identical

### Requirement: Denial is explicit and retraction is the writer's own
A `deny` Claim SHALL state that a value is not true over its interval and SHALL mask every lower-tier assertion of it. `retract` SHALL withdraw only the writer's own Claims. Masked Claims SHALL stay visible in `field_history` and `list_conflicts`; no Claim SHALL be stored already retracted.

#### Scenario: Owner denies a source value
- **WHEN** the owner denies a phone that Apple Contacts asserts, and the next sync asserts it again
- **THEN** the number is not current, the source Claim is stored unretracted, and `list_conflicts` lists it

#### Scenario: Agent cannot retract another writer's Claim
- **WHEN** an agent retracts a value only the owner asserted
- **THEN** the op returns `outranked` and nothing changes

### Requirement: update_contact batch with CAS, idempotency, and dry run
The engine SHALL expose `update_contact(reference, changes, source_note, expected_revision, idempotency_key, dry_run)` with ops `add`, `replace`, `retire`, `retract`, applied atomically, returning per-op results, the registry's `contact_revision`, and the ETag `"<person_id>:<contact_revision>"`. Receipts SHALL be stored only in `vault-security`'s `operation_receipts` with `operation = "update_contact"`.

#### Scenario: Compare-and-swap
- **WHEN** a request with `replace`, `retire`, or `retract` carries a stale or missing `expected_revision`
- **THEN** the engine returns `revision_conflict` (or a missing-revision error) and applies nothing

#### Scenario: Retry returns the committed receipt first
- **WHEN** a committed request is retried by the same principal with the same key and digest after the revision has moved on
- **THEN** the stored response is returned without a revision check, and a different digest returns `idempotency_key_reused`

#### Scenario: Keys are scoped by principal
- **WHEN** two principals use the same `idempotency_key`
- **THEN** their requests do not collide, and both receipts are rows of `operation_receipts`, with no ledger-owned receipt table

#### Scenario: Dry run writes nothing
- **WHEN** `dry_run` is true
- **THEN** the response carries the card diff and `would_queue_review`, and no Claim, candidate, receipt, or revision bump is written

#### Scenario: Ambiguous outcome
- **WHEN** a commit was issued but its result was not observed
- **THEN** the error carries `operation_may_have_completed: true`

#### Scenario: Redirected and forgotten references
- **WHEN** `reference` is a merged-away `person_id`
- **THEN** the write applies to the survivor with `redirected_from`, and a forgotten reference returns `person_not_found` exactly as an unknown one

### Requirement: Reads and change events
The engine SHALL expose `get_card(reference, as_of, known_at)`, `field_history(reference, field)`, and `list_conflicts(reference)`, mark contact text with `content_warning`, and emit one `claim_changed` event per committed write with `person_id`, field names, and `contact_revision` but no values.

#### Scenario: Feed carries no values
- **WHEN** an agent adds an email
- **THEN** the event lists `fields: ["email"]` and the revision, and no address
