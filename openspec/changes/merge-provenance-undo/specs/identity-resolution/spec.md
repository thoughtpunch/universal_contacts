## MODIFIED Requirements

### Requirement: Reversible merge and split provenance
The engine SHALL record full audit provenance on every merge and split through one soft-delete merge primitive, SHALL let the owner undo a recorded merge exactly, SHALL prevent invalid splits, and SHALL keep projection replay state consistent across mutations.

#### Scenario: Accepting a candidate or executing an owner merge
- **WHEN** `accept_merge()` or `PeopleEngine.merge_persons()` merges two active canonicals
- **THEN** identifiers and `identity_projection_state` rows repoint to the survivor, `merge_log` appends a row with `merge_type`, `confidence`, `source_identifiers_snapshot`, `source`, and a pre-merge snapshot, superseded candidates for the absorbed person are retired, the absorbed person is soft-deleted (never hard-deleted), and `merges_since(min_seq)` exposes the event in ascending `seq` order

#### Scenario: Splitting identifiers into a new canonical person
- **WHEN** `split_person()` or `merge_persons_split_person()` splits a non-empty proper subset of identifiers off a live person
- **THEN** it creates a new canonical person (seeded with a non-stolen opaque identifier value on `merge_persons_split_person` rather than copying the original person's name), repoints the specified identifiers, invalidates projection replay cache for the original canonical, records provenance (`merge_log` with `merge_type = 'split'` and post-split `merge_veto` rows, or `corrections` with `correction_type = 'split'`), and rejects empty or total splits with `InvalidSplitError` or `moved_count == 0`

#### Scenario: All merge paths record unified soft-delete provenance and snapshot
- **WHEN** a merge happens through an owner merge, a confirmed same-person merge, candidate acceptance, an automatic hard-identifier merge, or an owner fold
- **THEN** it runs through one transactional merge primitive that checks vetoes, soft-deletes the absorbed person, and appends exactly one `merge_log` event with source, reason, confirmation token if any, and a complete pre-merge snapshot

#### Scenario: Previewing and undoing a merge restores exact pre-merge state and vetoes re-merge
- **WHEN** the owner previews an undo of a recorded merge and confirms it with the returned token
- **THEN** the absorbed person is restored with exactly the identifier rows (same `seq` and tenure) and names that came from it, the survivor keeps its later additions, superseded candidates reopen when still valid, an undo event is appended to `merge_log` and `corrections`, and a veto prevents the pair from being merged again automatically
- **AND** the check, token comparison, and write run in one transaction
- **AND** a veto the owner asserted on the survivor after the merge, and a carried veto that another standing merge into the survivor also brought, stay on the survivor
- **AND** a merge triggered by an import records on its event the display name that import carried and the identifiers it brought that neither record held; if that import renamed the survivor and the survivor still carries exactly that name, not asserted by the owner, the undo gives the survivor its pre-merge name back; the identifiers the import brought stay with the survivor and the preview lists them (`import_added_identifiers_staying`, `survivor_name_after_undo`)

#### Scenario: Undo fails closed on drifted identifiers and chain merges
- **WHEN** the merge was already undone, has no snapshot, its survivor was merged away later, or a moved identifier was since removed, reassigned, or had its tenure changed
- **THEN** preview reports the conflict without a token and undo raises `UndoConflictError` naming the blocking event or identifier; nothing is written
- **AND** a moved identifier row whose type or value no longer matches the snapshot blocks the undo with `identifier_changed`; a row whose normalized key alone was re-keyed for the same value still returns, and the preview counts it (`identifiers_rekeyed`)

#### Scenario: Explicit owner override allows re-merging a previously undone pair
- **WHEN** the owner previews a merge of a pair blocked by an undo veto with an explicit override
- **THEN** the preview shows the earlier undo reason, the override is bound into the confirmation token, a `veto_override` correction is appended, and the merge is recorded as a new undoable event
