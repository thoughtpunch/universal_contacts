## ADDED Requirements

### Requirement: Seeded synthetic identity benchmark
The package SHALL include a committed generator, `evaluation.benchmark`, that builds a synthetic world of true people, source records, an ingest-and-review script and resolve queries from a seed, using no real personal data.

#### Scenario: Same seed, same world
- **WHEN** the generator runs twice with the same seed, size and `GENERATOR_VERSION`
- **THEN** the two worlds are byte-identical and have the same SHA-256 fingerprint

#### Scenario: Synthetic values only
- **WHEN** a world is generated
- **THEN** every mail domain is `example.com`, `example.org` or ends in `.example`, every phone is in the `555-01xx` fictional range, and every name comes from the bundled frequency tables, the `nicknames` package or syllables invented by the generator

#### Scenario: Every hard case is covered
- **WHEN** a default-size world is generated
- **THEN** it contains at least the minimum count of each family: `homonym`, `nickname`, `transliteration`, `shared_family_phone`, `role_mailbox`, `job_change`, `typo`, `merged_history`, `unmerged_history` and `unanswerable`
- **AND** every record, pair and query carries its family tags so every metric can be broken down by family

#### Scenario: Unanswerable queries
- **WHEN** queries are generated
- **THEN** unanswerable queries cover people absent from the store, first-name-only queries, common full names held by several people with nothing to tell them apart, and forgotten people, each with gold answer `abstain`

#### Scenario: Train and test seeds are separate
- **WHEN** the shipped synthetic calibration map is fitted
- **THEN** it is fitted on `TRAIN_SEED`, and the release gate is measured on `TEST_SEED`

### Requirement: Benchmark runs in isolation
`ucontacts eval run --benchmark synthetic` SHALL play the world's script into a fresh store with an injected clock, through the engine's public ingest, review and `identity_api` paths, and SHALL never open the owner's store.

#### Scenario: Owner store untouched
- **WHEN** a synthetic run completes
- **THEN** no file under the owner's `UNIVERSAL_CONTACTS_HOME/db` was opened or modified

#### Scenario: Owner actions are replayed through tokens
- **WHEN** the script accepts or rejects a candidate
- **THEN** it explains the candidate and uses the returned `review_token`, so the run exercises the same path the owner uses

### Requirement: Identity metrics
The evaluation SHALL compute, from one implementation for synthetic and owner data, pairwise precision, recall and F1, B-cubed precision, recall and F1, resolve top-1 accuracy, resolved precision and coverage, abstention rate on unanswerable queries, expected calibration error, Brier score and reliability bins, each with its denominator.

#### Scenario: Pairwise and B-cubed definitions
- **WHEN** predicted clusters C and gold clusters G over the same records are compared
- **THEN** pairwise precision is the share of predicted same-cluster record pairs that are gold pairs and recall the share of gold pairs predicted, and B-cubed precision and recall are the per-record shares |C(r) ∩ G(r)| / |C(r)| and |C(r) ∩ G(r)| / |G(r)| averaged over records, with F1 the harmonic mean of each pair

#### Scenario: Auto-merge precision is measured separately
- **WHEN** a synthetic run reports pairwise precision
- **THEN** it reports `auto_merge` (clusters the engine formed without owner accepts) and `final` (after owner actions) separately, with a Wilson 95% interval for each

#### Scenario: Resolve metrics
- **WHEN** resolve answers are scored
- **THEN** top-1 accuracy is the share of answerable queries whose first candidate is the gold person, resolved precision is the share of `resolved` answers that are right, and abstention rate is the share of unanswerable queries whose status is not `resolved`

#### Scenario: Calibration metrics
- **WHEN** calibration is measured over pairs with a non-null probability
- **THEN** ECE is Σ (n_b / N) · |accuracy_b − mean probability_b| over 10 equal-width bins on [0, 1], reported for raw and calibrated probabilities with per-bin counts and the Brier score

#### Scenario: Entity-centric estimates from a cluster sample
- **WHEN** precision and recall are estimated from a sample of audited people drawn with known inclusion probabilities
- **THEN** the Binette et al. (2024) ratio estimators weighted by inverse inclusion probability are reported with a seeded 1,000-resample bootstrap 95% interval
- **AND** on a synthetic world the estimate from a sample is tested against the exact value

#### Scenario: Empty denominators
- **WHEN** a metric's denominator is zero
- **THEN** the metric is `null`, never `1.0` or `0.0`

### Requirement: Owner gold set without personal data
The evaluation SHALL build the owner's gold labels in `UNIVERSAL_CONTACTS_HOME/eval/labels.db`, outside the repository, from review decisions and a stratified random audit, storing only opaque `person_id`s, labels, origins, times, model version, scores, Match levels and evidence-line family, level, weight and suppressed flags.

#### Scenario: Labels from decisions
- **WHEN** `ucontacts eval labels build` runs
- **THEN** accepted candidates and confirmed merges become `same`, rejections, `not_same` assertions, owner vetoes and undone merges become `different`, ids are redirected through stable person IDs, and running it again adds nothing

#### Scenario: Careful transitive labels
- **WHEN** labels imply A=B and B=C, or A=B and B≠C
- **THEN** A=C or A≠C is added with origin `derived`, and a component whose labels contradict is excluded and counted

#### Scenario: Stratified audit
- **WHEN** `ucontacts eval audit sample` runs
- **THEN** it draws about 50 pairs stratified over raw-posterior deciles of blocked pairs plus unblocked random pairs, and about 30 people with two or more source records, recording each item's stratum and inclusion probability
- **AND** `ucontacts eval audit review` records the owner's answer for each item on the owner's own terminal

#### Scenario: No personal data in labels or reports
- **WHEN** the label store or any owner report is written
- **THEN** it contains no name, identifier value, note, `why` text or reason sentence, and owner reports contain aggregates and the label fingerprint only

#### Scenario: Forget reaches the gold set
- **WHEN** a person is forgotten
- **THEN** the next `labels build` deletes every label touching them and every run ignores such labels

#### Scenario: Selection bias is visible
- **WHEN** owner metrics are reported
- **THEN** they are reported separately for audit-origin and decision-origin labels

### Requirement: Evaluation command and release gate
The CLI SHALL provide `ucontacts eval` with `run`, `generate`, `labels build`, `audit sample`, `audit review` and `calibrate`, and `run --gate` SHALL enforce the ROADMAP 1.0 thresholds on the synthetic benchmark.

#### Scenario: Gate thresholds
- **WHEN** `ucontacts eval run --benchmark synthetic --gate` runs on `TEST_SEED`
- **THEN** it exits 0 only when auto-merge pairwise precision ≥ 0.999, resolve top-1 accuracy on answerable queries ≥ 0.98, abstention rate on unanswerable queries ≥ 0.95, and ECE of `probability` ≤ 0.05
- **AND** otherwise it exits 1 naming each failing metric, its value and its threshold

#### Scenario: Owner sample is reported, not gated
- **WHEN** `run --benchmark owner` or `all` runs
- **THEN** the owner's store is opened read-only, the same metrics are printed next to the same thresholds as aggregates, and they never change the exit code

#### Scenario: Reports name what was measured
- **WHEN** any report is produced
- **THEN** it begins with `model_version`, `generator_version`, seed, world fingerprint, calibration map source and fingerprint (or `none`), package version, and git commit with a `dirty` flag (or `unknown` outside a checkout), plus the label fingerprint for owner runs
