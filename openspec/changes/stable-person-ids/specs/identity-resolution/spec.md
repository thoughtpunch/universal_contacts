## ADDED Requirements

### Requirement: Stable opaque person ID
Every person SHALL be identified by one opaque `person_id` that is minted once by `ids.mint_person_id`, is never issued twice, and keeps meaning the same person across merge, undo, split, rebuild and forget as defined below.

#### Scenario: Minting a new person ID
- **WHEN** ingest of a record with no membership, a split, or an owner action creates a person
- **THEN** `ids.mint_person_id(now, rand)` returns an RFC 9562 UUID v7 string built from the injected clock and random source, inserts a `live` registry row, binds the creating record, and appends a `person_created` event
- **AND** IDs minted by one process at the same injected millisecond are strictly increasing (§6.2 counter), and a value already in the registry is regenerated

#### Scenario: Existing IDs are kept as they are
- **WHEN** a store migrated from UUID v4 canonical IDs is used
- **THEN** those values are valid `person_id`s everywhere and no caller is required to parse the UUID version

### Requirement: Person ID survives merge and undo
A merge SHALL turn the absorbed `person_id` into a redirect to the survivor, and undoing that merge SHALL give the restored person its original `person_id` back.

#### Scenario: Merged-away ID redirects to the survivor
- **WHEN** `merge.execute_merge` absorbs person A into survivor B
- **THEN** in the same transaction A's registry row becomes `merged` with `redirect_to = B`, A's open `person_records` rows move to B, and a `merged` event `{person_id: A, related_ids: [B]}` is appended
- **AND** `resolve_person_id(A)` returns `{person_id: B, status: "live", redirected_from: A}`

#### Scenario: Redirect chains collapse
- **WHEN** A was merged into B and B was later merged into C
- **THEN** `resolve_person_id(A)` returns `person_id = C` with `redirected_from = A`

#### Scenario: Undo restores the original ID
- **WHEN** `undo_merge` reverses the merge of A into B
- **THEN** the restored person is `A`, A's registry row returns to `live` with `redirect_to = NULL`, the records the merge snapshot moved return to A, and an `unmerged` event `{person_id: A, related_ids: [B]}` is appended

### Requirement: Partial split by explicit allocation
A split SHALL keep the original `person_id` on the part that stays, SHALL give the carved-off part a new `person_id`, and SHALL require the caller to allocate every ambiguous claim explicitly.

#### Scenario: Previewing a split
- **WHEN** `preview_split(person_id, record_keys)` is called for a non-empty proper subset of the person's records
- **THEN** it lists the moving records, the claims tied to them by `source_record_id` (which move with them), and the ambiguous claims: claims with no source record whose value also appears on a moving record, or that were recorded after the merge that brought any moving record

#### Scenario: Committing a split
- **WHEN** the split is committed naming every ambiguous claim in `move_claims` or `keep_claims`
- **THEN** a new `person_id` N is minted, the moving records are released from the person with `split` and bound to N, one timestamped `claim_allocations` row is appended per moved claim, one `merge_log` row with `merge_type = 'split'` names the records and allocation IDs, both persons' registry `contact_revision` increase, and `person_created` then `split` events are appended
- **AND** no `claims` row is updated, and `claim_holder(claim, T)` returns the original person for T before the split and N after it

#### Scenario: An exact reversal is an undo
- **WHEN** the moving records are exactly the records a standing merge `X → P` moved, according to its snapshot
- **THEN** the split raises `UseUndoError` naming that merge event, and `undo_merge` of that event restores X under its old `person_id`

### Requirement: Staged rebuild keeps membership
`ucontacts rebuild` and `project_identities(reset=True)` SHALL replay the findings log into staging tables, keep every record in the `person_id` it belongs to, validate the result, and publish it in one transaction, so that a rebuild never changes, merges or splits a `person_id`.

#### Scenario: Unchanged inputs give unchanged IDs
- **WHEN** the store is rebuilt from the same findings
- **THEN** every `person_id` is live before and after with the same set of records, including people whose only records are name-only findings, owner actions or agent claims, and no change event is appended

#### Scenario: Replay disagreements are held, not applied
- **WHEN** the replayed resolver would join records that belong to two different live `person_id`s, or would separate records of one `person_id`
- **THEN** membership is kept, a review candidate is queued for each disagreement, and the rebuild report counts `held_joins` and `held_splits`
- **AND** standing vetoes, owner bindings and owner corrections keyed on `person_id`s apply unchanged after the rebuild

#### Scenario: New records resolve normally
- **WHEN** a finding whose record key has no membership is replayed
- **THEN** it is resolved against the staged projection like a new ingest, and a person it creates gets a new `person_id` and a `person_created` event at publish

#### Scenario: Readers keep the old snapshot; failures change nothing
- **WHEN** a rebuild is running, fails validation with `RebuildValidationError`, or is interrupted
- **THEN** concurrent readers see the pre-rebuild projection until the publish transaction commits, and after a failure or interruption the derived tables, registry, membership and feed are byte-for-byte unchanged and the staging tables are dropped on the next open

#### Scenario: A write during the rebuild
- **WHEN** another write appends a change event between the rebuild's read snapshot and its publish
- **THEN** the publish aborts and the rebuild restarts once from the new snapshot; a second conflict fails with a typed error and changes nothing

### Requirement: Dormancy and reactivation by record identity
A `person_id` SHALL become `dormant` only when every one of its records is deleted at its source, and SHALL be reactivated only when one of its own records reappears; a shared or recycled email address or phone number SHALL never reactivate it.

#### Scenario: Source deletion
- **WHEN** whole-source deletion removes the last record of person D
- **THEN** D becomes `dormant`, its records are released with `source_deleted`, a `dormant {person_id: D}` event is appended, and `resolve_person_id(D)` returns `{person_id: null, status: "dormant", redirected_from: null}`

#### Scenario: Same record returns
- **WHEN** a later ingest carries a record with one of D's record keys
- **THEN** D returns to `live`, the record is rebound to D, and a `reactivated {person_id: D}` event is appended

#### Scenario: Recycled address does not revive
- **WHEN** a new record with a different record key carries an email address or phone number that D once held
- **THEN** it is resolved like any new record; D stays `dormant`

### Requirement: Forgotten person IDs are retired
Every lookup surface (`resolve_person_id`, person-reference arguments, the CLI and the MCP read tools) SHALL answer a forgotten `person_id` exactly like an ID that was never issued, and the ID SHALL never be reattached, reactivated or reissued. The feed and the baseline MAY carry the opaque retired ID and nothing else about the person.

#### Scenario: Forgetting a person
- **WHEN** the owner forgets person F
- **THEN** F's registry row becomes `forgotten`, F's records are released with `forget`, a `forgotten {person_id: F}` event is appended, and IDs redirecting to F resolve as unknown
- **AND** `resolve_person_id(F)` raises the same `PersonNotFoundError` code, message and details as for a never-issued UUID

#### Scenario: The feed and baseline carry only the opaque ID
- **WHEN** a consumer reads the feed or takes a baseline after F was forgotten
- **THEN** the feed has the `forgotten {person_id: F}` event and the baseline has F with `status: "forgotten"`, and neither carries a name, identifier value, revision history or reason for F

### Requirement: Resolve a person ID
The engine SHALL provide `resolve_person_id(person_id)`, and every API that accepts a person reference SHALL accept a merged-away `person_id` and act on its current person.

#### Scenario: Resolving IDs in each state
- **WHEN** a caller resolves a live, merged-away, dormant, forgotten or never-issued ID
- **THEN** a live ID returns itself with `redirected_from: null`; a merged-away ID returns the live end of its chain with `redirected_from` set to the asked ID; a dormant ID returns `person_id: null, status: "dormant"`; forgotten and never-issued IDs raise `PersonNotFoundError`

#### Scenario: References accept retired IDs
- **WHEN** a person reference given to the engine, CLI or MCP is a merged-away `person_id`
- **THEN** the operation acts on the current person and its structured output includes `redirected_from`
