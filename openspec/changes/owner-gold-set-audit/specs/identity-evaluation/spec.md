## ADDED Requirements

### Requirement: Owner gold set is report-only and leaks nothing
The evaluation SHALL keep owner labels in a store under `UNIVERSAL_CONTACTS_HOME/eval/`, opened through the `connect_store` of `person-id-registry` so that it is encrypted exactly when the main store is, as immutable labels between hashed durable record or observation keys with frozen decision-time features, and SHALL only report on them.

#### Scenario: Labels from decisions
- **WHEN** `ucontacts eval labels build` runs
- **THEN** accepts and confirmed merges become `same`, rejections, `not_same` and owner vetoes become `different`, an undo creates no label unless the owner also said `different`, and running it again adds nothing

#### Scenario: Immutable record-pair labels
- **WHEN** the people in a label are later merged or split
- **THEN** the label is unchanged, because it joins hashed record keys and stores the model version, raw posterior, level and evidence-line codes as they were at decision time

#### Scenario: Person split before sampling
- **WHEN** `ucontacts eval audit sample` runs
- **THEN** people are drawn first with recorded inclusion probabilities and pairs are built afterwards, stratified over raw-posterior deciles

#### Scenario: No personal data
- **WHEN** the label store or an owner report is written
- **THEN** neither contains a name, identifier value, note, `why` text or reason sentence, and the report contains aggregates, candidate coverage and the label fingerprint only

#### Scenario: Never gating, never fitted
- **WHEN** `ucontacts eval run --benchmark owner` computes owner metrics
- **THEN** they are printed next to the thresholds, separately for audit and decision origins, never change the exit code, and are never used to fit a calibration map

### Requirement: Owner labels are a forget_jobs consumer
The label store SHALL register as a consumer of the `forget_jobs` protocol of `forget-erasure`, apply each job in one `labels.db` transaction, and apply pending jobs before any read.

#### Scenario: Forget reaches the gold set
- **WHEN** a person is forgotten and the `eval_labels` job for that forget epoch is applied
- **THEN** every label with a key among the lineage's record tombstones and every derived label that depended on one is deleted, the label fingerprint is recomputed and the applied epoch recorded in one transaction, and the job is acknowledged

#### Scenario: Interrupted purge recovers before any read
- **WHEN** the vault forget committed but the `eval_labels` job was not applied
- **THEN** the next open of `labels.db` applies it before any read, or fails with the `ForgetPendingError` of `forget-erasure` and its fix command, and applying an already applied job deletes nothing
