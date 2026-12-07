## ADDED Requirements

### Requirement: Stable opaque person ID
Every person SHALL be identified by one opaque `person_id` string that is minted once by `ids.mint_person_id`, is never reused for another person, and keeps meaning the same person across merge, undo, split, rebuild and forget as defined below.

#### Scenario: Minting a new person ID
- **WHEN** ingest, a split or a rebuild creates a person that has no existing `person_id`
- **THEN** `ids.mint_person_id(now, rand)` returns an RFC 9562 UUID v7 string built from the injected clock and random source, inserts a `live` registry row, and appends a `person_created` event
- **AND** a generated value already present in `person_id_registry` is discarded and regenerated, so no `person_id` is ever issued twice

#### Scenario: Existing IDs are kept as they are
- **WHEN** a store migrated from canonical IDs minted as UUID v4 is used
- **THEN** those values are valid `person_id`s and every API accepts and returns them unchanged; no caller is required to parse the UUID version

### Requirement: Person ID survives merge and undo
A merge SHALL turn the absorbed `person_id` into a redirect to the survivor, and undoing that merge SHALL give the restored person its original `person_id` back.

#### Scenario: Merged-away ID redirects to the survivor
- **WHEN** `merge.execute_merge` absorbs person A into survivor B
- **THEN** A's registry row becomes `status = 'merged'`, `redirect_to = B` in the same transaction, A's open anchors move to B, and a `merged` event `{person_id: A, related_ids: [B]}` is appended
- **AND** `resolve_person_id(A)` returns `{person_id: B, status: "live", redirected_from: A}`

#### Scenario: Redirect chains collapse
- **WHEN** A was merged into B and B was later merged into C
- **THEN** `resolve_person_id(A)` and `resolve_person_id(B)` both return `person_id = C` with `redirected_from` set to the ID that was asked about

#### Scenario: Undo restores the original ID
- **WHEN** `undo_merge` reverses the merge of A into B
- **THEN** the restored person is `persons.id = A`, A's registry row returns to `live` with `redirect_to = NULL`, the anchors of the snapshot's moved identifiers move back to A, and an `unmerged` event `{person_id: A, related_ids: [B]}` is appended
- **AND** `resolve_person_id(A)` returns `{person_id: A, status: "live", redirected_from: null}`

### Requirement: Person ID survives split
A split SHALL keep the original `person_id` on the part that stays, and SHALL give the carved-off part back a merged-away `person_id` when that part is the person who was merged in, otherwise a new `person_id`.

#### Scenario: Carving off a person that was merged in
- **WHEN** person P is split, a standing merge `X → P` has a snapshot whose moved identifiers' anchors are `M(X)`, X's registry row is `merged` with `redirect_to = P`, and more than half of `M(X)` is among the carved identifiers' anchors
- **THEN** the carved part becomes `persons.id = X`, X's registry row returns to `live`, and a `split` event `{person_id: P, related_ids: [X]}` is appended with no `person_created` event
- **AND** when several merged-away IDs qualify, the one with the largest anchor overlap wins, then the one with the latest merge `seq`

#### Scenario: Carving off anything else
- **WHEN** person P is split and no merged-away ID qualifies
- **THEN** P keeps its `person_id`, the carved part gets a newly minted `person_id` N, and `person_created {person_id: N}` and `split {person_id: P, related_ids: [N]}` events are appended in that order

### Requirement: Person ID survives rebuild
After `project_identities(reset=True)` or a CLI `rebuild` followed by re-import, the engine SHALL re-attach each rebuilt person to the `person_id` its anchors were bound to before the reset, deterministically, before the rebuild commits.

#### Scenario: Unchanged inputs give unchanged IDs
- **WHEN** the store is rebuilt from the same findings with no source change
- **THEN** every live `person_id` before the rebuild is a live `person_id` after it, attached to the same identifier set, and no `change_events` row is appended

#### Scenario: Deterministic tie-break between candidate IDs
- **WHEN** a rebuilt person holds anchors bound to more than one pre-rebuild `person_id`
- **THEN** the candidates are ranked by, in order: number of shared anchors that the candidate's owner corrections or vetoes name, number of shared `card:` anchors, number of shared `key:` anchors, older `minted_at`, smaller `person_id` string; and candidate pairs across all rebuilt people are assigned greedily in that rank order, ties between rebuilt people broken by their smallest anchor string
- **AND** running the rebuild twice on the same inputs produces identical assignments

#### Scenario: Two rebuilt people claim one ID
- **WHEN** two rebuilt people both rank the same pre-rebuild `person_id` P first
- **THEN** the higher-ranked one gets P, the other gets its next untaken candidate, or else a new `person_id` N with `person_created {N}` and `split {person_id: P, related_ids: [N], cause: "rebuild"}` events

#### Scenario: One rebuilt person holds several IDs
- **WHEN** a rebuilt person's anchors cover all open anchors of two or more pre-rebuild `person_id`s
- **THEN** it keeps the top-ranked ID, each other ID becomes `merged` with `redirect_to` the winner, a `merge_log` row and a `merged` event with `cause = "rebuild"` are appended for each
- **AND** if a canonical or key veto stands between any of those IDs, the rebuild raises `RebuildVetoConflictError` naming the veto, rolls back, and leaves the pre-rebuild store unchanged

#### Scenario: An ID loses every anchor
- **WHEN** no rebuilt person holds any anchor of a pre-rebuild live `person_id` D
- **THEN** D becomes `status = 'dormant'`, is never reassigned to another person, and `resolve_person_id(D)` returns `{person_id: null, status: "dormant", redirected_from: null}`
- **AND** if a later ingest or rebuild produces a person holding one of D's anchors with no better-ranked candidate, D is reattached and returns to `live`

### Requirement: Forgotten person IDs are retired
A forgotten `person_id` SHALL resolve exactly like an ID that was never issued, SHALL never be reassigned or reattached, and SHALL be announced once on the change feed.

#### Scenario: Forgetting a person
- **WHEN** the owner forgets person F
- **THEN** F's registry row becomes `status = 'forgotten'`, all F's open anchors are released, a `forgotten {person_id: F}` event is appended, and any `merged` row redirecting to F resolves through F as unknown
- **AND** `resolve_person_id(F)` raises the same `PersonNotFoundError` code and message as for a random UUID never issued, with no field that distinguishes the two

#### Scenario: A forgotten ID is never reused
- **WHEN** a later ingest, split, undo or rebuild would otherwise reattach or reclaim F
- **THEN** F is skipped as a candidate and a new `person_id` is minted instead

### Requirement: Resolve a person ID
The engine SHALL provide `resolve_person_id(person_id)` returning the current `person_id`, its `status` and `redirected_from`, and every API that accepts a person reference SHALL accept a merged-away `person_id` and act on its current person.

#### Scenario: Resolving IDs in each state
- **WHEN** a caller resolves a live, merged-away, dormant, forgotten or never-issued ID
- **THEN** a live ID returns itself with `redirected_from: null`; a merged-away ID returns the end of its redirect chain with `redirected_from` set to the asked ID; a dormant ID returns `person_id: null`, `status: "dormant"`; forgotten and never-issued IDs raise `PersonNotFoundError`

#### Scenario: References accept retired IDs
- **WHEN** `get_person`, `history`, CLI commands or MCP tools receive a merged-away `person_id` as a reference
- **THEN** they act on the current person and include `redirected_from` in their structured output
