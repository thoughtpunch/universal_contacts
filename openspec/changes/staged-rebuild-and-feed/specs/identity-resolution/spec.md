## ADDED Requirements

### Requirement: Staged atomic rebuild
`ucontacts rebuild` and `project_identities(reset=True)` SHALL replay the findings log into a staging schema attached to the store connection, applying membership and the forget block, SHALL validate the result, and SHALL publish it in one transaction, so that readers never see a partial rebuild and a failed rebuild changes nothing.

#### Scenario: Readers keep the old snapshot; failures change nothing
- **WHEN** a rebuild is running, fails validation with `RebuildValidationError`, or is interrupted
- **THEN** concurrent readers see the pre-rebuild projection until the publish transaction commits, and after a failure or interruption the derived tables, registry, membership and feed are byte-for-byte unchanged and the staging file is removed on the next open

#### Scenario: Staging opens like the store
- **WHEN** a rebuild attaches its staging schema
- **THEN** the staging file is opened through `connect_store`, so it is encrypted exactly when the store is

#### Scenario: A write during the rebuild
- **WHEN** another write appends a change event between the rebuild's read snapshot and its publish
- **THEN** the publish aborts and the rebuild restarts once from the new snapshot; a second conflict fails with a typed error and changes nothing

#### Scenario: Forgotten records stay suppressed
- **WHEN** the findings log holds findings of a forgotten lineage
- **THEN** the replay drops them through the forget block function, no forgotten `person_id` is staged, and validation fails if one would be

#### Scenario: Unchanged inputs append no events
- **WHEN** the store is rebuilt from the same findings
- **THEN** no change event is appended and every `person_id` keeps its records
