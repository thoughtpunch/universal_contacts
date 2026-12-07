## ADDED Requirements

### Requirement: Stable opaque person ID
Every person SHALL be identified by one opaque `person_id` that is minted once by `ids.mint_person_id`, is never issued twice, and keeps meaning the same person across merge, undo, split, rebuild and forget as defined below.

#### Scenario: Minting a new person ID
- **WHEN** ingest of a record with no membership, a split, or an owner action creates a person
- **THEN** `ids.mint_person_id(now, rand)` returns an RFC 9562 UUID v7 string built from the injected clock and random source, a `live` registry row is inserted and the creating record is bound
- **AND** IDs minted by one process at the same injected millisecond are strictly increasing (§6.2 counter), and a value already in the registry is regenerated

#### Scenario: Existing IDs are kept as they are
- **WHEN** a store migrated from UUID v4 canonical IDs is used
- **THEN** those values are valid `person_id`s everywhere and no caller is required to parse the UUID version

### Requirement: Person ID survives merge and undo
A merge SHALL turn the absorbed `person_id` into a redirect to the survivor, and undoing that merge SHALL give the restored person its original `person_id` back.

#### Scenario: Merged-away ID redirects to the survivor
- **WHEN** `merge.execute_merge` absorbs person A into survivor B
- **THEN** in the same transaction A's registry row becomes `merged` with `redirect_to = B` and A's open `person_records` rows move to B
- **AND** `resolve_person_id(A)` returns `{person_id: B, status: "live", redirected_from: A}`

#### Scenario: Redirect chains collapse
- **WHEN** A was merged into B and B was later merged into C
- **THEN** `resolve_person_id(A)` returns `person_id = C` with `redirected_from = A`

#### Scenario: Undo restores the original ID
- **WHEN** `undo_merge` reverses the merge of A into B
- **THEN** the restored person is `A`, A's registry row returns to `live` with `redirect_to = NULL`, and the records the merge snapshot moved return to A

### Requirement: Split by source records
A split SHALL keep the original `person_id` on the part that stays and SHALL give the carved-off records a new `person_id`, unless the split exactly reverses a standing merge.

#### Scenario: Committing a split
- **WHEN** a split names a non-empty proper subset of a non-owner person's records
- **THEN** a new `person_id` N is minted, the named records are released from the person with `split` and bound to N, one `merge_log` row with `merge_type = 'split'` names the records, and both persons' `contact_revision` increase

#### Scenario: An exact reversal is an undo
- **WHEN** the moving records are exactly the records a standing merge `X → P` moved, according to its snapshot
- **THEN** the split raises `UseUndoError` naming that merge event, and `undo_merge` of that event restores X under its old `person_id`

### Requirement: Explicit-target record binding
`registry.bind_record(record_key, person_id)` SHALL bind a source record to a named person without running resolution, for owner operations that return a record to a known person, and the binding SHALL hold on every later projection of that record.

#### Scenario: A restored card returns to its person
- **WHEN** an owner operation binds the new record key of a recreated card to live person P
- **THEN** the key has an open binding to P, P's `contact_revision` increases, and a later projection of a finding with that key lands in P even if resolution alone would pick another person

#### Scenario: Retired targets
- **WHEN** the target is merged-away, dormant, forgotten or never issued
- **THEN** a merged-away target binds to the live end of its chain; a dormant target is bound and returns to `live`; a forgotten or never-issued target raises `PersonNotFoundError` exactly as for an unknown ID

#### Scenario: A record bound elsewhere
- **WHEN** the record key already has an open binding to a different person
- **THEN** `RecordBoundElsewhereError` is raised and nothing changes; binding a key already open on the target changes nothing

### Requirement: Rebuild keeps membership
`ucontacts rebuild` and `project_identities(reset=True)` SHALL project every bound record into the `person_id` it belongs to, so that a rebuild never changes, merges or splits a `person_id`.

#### Scenario: Unchanged inputs give unchanged IDs
- **WHEN** the store is rebuilt from the same findings
- **THEN** every `person_id` is live before and after with the same set of records, including people whose only records are name-only findings or owner actions

#### Scenario: Replay disagreements are held, not applied
- **WHEN** the replayed resolver would join records that belong to two different live `person_id`s, or would separate records of one `person_id`
- **THEN** membership is kept, a review candidate is queued for each disagreement, and the rebuild report counts `held_joins` and `held_splits`
- **AND** standing vetoes and owner corrections keyed on `person_id`s apply unchanged after the rebuild

#### Scenario: New records resolve normally
- **WHEN** a finding whose record key has no membership is replayed
- **THEN** it is resolved like a new ingest, and a person it creates gets a new `person_id`

### Requirement: Dormancy and reactivation by record identity
A `person_id` SHALL become `dormant` only when every one of its records is deleted at its source, and SHALL be reactivated only when one of its own records reappears or an owner binds a record to it explicitly; a shared or recycled email address or phone number SHALL never reactivate it.

#### Scenario: Source deletion
- **WHEN** whole-source deletion removes the last record of person D
- **THEN** D becomes `dormant`, its records are released with `source_deleted`, and `resolve_person_id(D)` returns `{person_id: null, status: "dormant", redirected_from: null}`

#### Scenario: Same record returns
- **WHEN** a later ingest carries a record with one of D's record keys
- **THEN** D returns to `live` and the record is rebound to D

#### Scenario: Recycled address does not revive
- **WHEN** a new record with a different record key carries an email address or phone number that D once held
- **THEN** it is resolved like any new record; D stays `dormant`

### Requirement: Forgotten person IDs are retired
Every lookup surface (`resolve_person_id`, person-reference arguments, the CLI and the MCP read tools) SHALL answer a forgotten `person_id` exactly like an ID that was never issued, and the ID SHALL never be reattached, reactivated or reissued.

#### Scenario: Forgetting a person
- **WHEN** the owner forgets person F
- **THEN** F's registry row becomes `forgotten`, F's records are released with `forget`, and IDs redirecting to F resolve as unknown
- **AND** `resolve_person_id(F)` raises the same `PersonNotFoundError` code, message and details as for a never-issued UUID

### Requirement: Resolve a person ID
The engine SHALL provide `resolve_person_id(person_id)`, and every API that accepts a person reference SHALL accept a merged-away `person_id` and act on its current person.

#### Scenario: Resolving IDs in each state
- **WHEN** a caller resolves a live, merged-away, dormant, forgotten or never-issued ID
- **THEN** a live ID returns itself with `redirected_from: null`; a merged-away ID returns the live end of its chain with `redirected_from` set to the asked ID; a dormant ID returns `person_id: null, status: "dormant"`; forgotten and never-issued IDs raise `PersonNotFoundError`

#### Scenario: References accept retired IDs
- **WHEN** a person reference given to the engine, CLI or MCP is a merged-away `person_id`
- **THEN** the operation acts on the current person and its structured output includes `redirected_from`
