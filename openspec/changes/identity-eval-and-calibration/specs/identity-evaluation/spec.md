## ADDED Requirements

### Requirement: Seeded synthetic identity benchmark
The package SHALL include a committed generator, `evaluation.benchmark`, that builds a synthetic world of true people, source records with durable record keys, a script and queries from a seed, using no real personal data, with every record, pair, opportunity and query tagged by family.

#### Scenario: Same seed, same world
- **WHEN** the generator runs twice with the same seed, size and `GENERATOR_VERSION`
- **THEN** the two worlds are byte-identical and have the same SHA-256 fingerprint

#### Scenario: Synthetic values only
- **WHEN** a world is generated
- **THEN** every mail domain is `example.com`, `example.org` or ends in `.example`, every phone is in the `555-01xx` fictional range, and every name comes from the bundled frequency tables, the `nicknames` package or invented syllables

#### Scenario: Families cover the hard cases
- **WHEN** a default-size world is generated
- **THEN** it contains the families `homonym`, `nickname`, `typo`, `transliteration`, `family_first`, `cross_script` (Greek, Cyrillic, Arabic and unspaced CJK), `mononym`, `compound_surname`, `short_name`, `partial_description`, `shared_family_phone`, `role_mailbox`, `recycled_identifier`, `job_change`, `bridge`, `veto`, `merged_history`, `agent_observation` and `unanswerable`

#### Scenario: Query classes
- **WHEN** queries are generated
- **THEN** each is answerable (one gold person and a key with linking authority or two independent agreeing evidence families), retrieval (a gold set; the expected status is not `resolved`) or unanswerable (gold `abstain`)

#### Scenario: Named seeds and fixture
- **WHEN** calibration is fitted, the gate is run, or recall and latency are measured
- **THEN** they use `TRAIN_SEED`, `TEST_SEED` and the 10,000-person `synthetic-10k` fixture from `FIXTURE_10K_SEED` respectively

### Requirement: Frozen public FEBRL regression
The evaluation SHALL convert FEBRL 4 into records with a pinned output checksum, without making `recordlinkage` a runtime dependency, and SHALL compare its metrics with a committed snapshot.

#### Scenario: Frozen input
- **WHEN** the FEBRL converter runs
- **THEN** its output SHA-256 equals the pinned value or the run fails, and `soc_sec_id` is not used as a key

#### Scenario: Regression
- **WHEN** `ucontacts eval run --benchmark febrl` runs
- **THEN** no metric is more than 0.005 below the committed snapshot, and the ROADMAP thresholds apply to each family FEBRL contains

### Requirement: Wrongful automatic merges are counted at commit
The evaluation SHALL check every merge not decided by the owner at the moment it commits, against source-record truth, and SHALL count it wrongful if any record pair across its two sides belongs to different gold people.

#### Scenario: An undone wrong merge still counts
- **WHEN** an automatic merge joins two gold people and the script later undoes it
- **THEN** the run reports one wrongful automatic merge

#### Scenario: Zero-false-merge families
- **WHEN** the gate runs
- **THEN** wrongful automatic merges are zero overall and in each of `bridge`, `recycled_identifier`, `shared_family_phone`, `role_mailbox`, `veto` and `agent_observation`, and each of those families has at least 50 wrongful-merge opportunities

### Requirement: Identity metrics per family
The evaluation SHALL compute from one implementation, per family and overall, each only where it applies to the family: pairwise and B-cubed precision, recall and F1; resolved-correct rate, resolved precision and abstention rate; recall@20 and p95 latency; equal-mass and equal-width ECE, Brier score and reliability bins for `resolve` and `compare` separately; each with its denominator.

#### Scenario: Resolve metrics are separate
- **WHEN** resolve answers are scored
- **THEN** resolved-correct rate is correct `resolved` answers over answerable queries, resolved precision is correct over all `resolved` answers, and abstention is non-`resolved` answers over unanswerable queries
- **AND** a candidate ranked first in an answer that is not `resolved` earns no credit

#### Scenario: Retrieval metrics
- **WHEN** retrieval is measured on `synthetic-10k`
- **THEN** recall@20 is the share of answerable and retrieval queries whose gold person is among the first 20 retrieved candidates, and p95 latency is reported for engine `resolve` and `compare` calls with the CPU model
- **AND** a `resolved` answer to a retrieval query is counted as a retrieval-query violation

#### Scenario: Runs without the MCP surface
- **WHEN** the runner plays a script containing owner decisions
- **THEN** it commits them through the engine's review calls with an owner principal, and neither imports nor requires `agent-mcp-surface-v1`

#### Scenario: Pairwise and B-cubed definitions
- **WHEN** predicted clusters C and gold clusters G over the same records are compared
- **THEN** pairwise precision and recall are over same-cluster record pairs, and B-cubed precision and recall are |C(r) ∩ G(r)| / |C(r)| and |C(r) ∩ G(r)| / |G(r)| averaged over records

#### Scenario: Metric applicability
- **WHEN** a family generates no unit of a metric (answerable queries for resolved-correct and resolved precision, unanswerable queries for abstention, answerable or retrieval queries for recall@20 and retrieval-query violations, wrongful-merge opportunities for the merge count)
- **THEN** that metric is `not_applicable` for the family and neither passes nor fails, so a retrieval-only family with no `resolved` answers is gated only on violations and recall@20

#### Scenario: Per-unit minima
- **WHEN** an applicable metric has fewer than its minimum units (100 queries of its class for query metrics, 50 wrongful-merge opportunities for the merge count, 300 items per population for ECE)
- **THEN** the family is `underpowered` for that metric and the gate fails, and the default-size world meets every applicable minimum

#### Scenario: Empty applicable denominator
- **WHEN** an applicable metric's denominator is zero
- **THEN** the metric is `null`, never `1.0`, and the gate fails

### Requirement: Owner gold set is report-only and leaks nothing
The evaluation SHALL keep owner labels in an encrypted store under `UNIVERSAL_CONTACTS_HOME/eval/`, opened through `connect_user_store`, as immutable labels between durable record or observation keys with frozen decision-time features, and SHALL only report on them.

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
- **WHEN** owner metrics are computed
- **THEN** they are printed next to the thresholds, separately for audit and decision origins, never change the exit code, and are never used to fit a calibration map

#### Scenario: Forget reaches the gold set
- **WHEN** a person is forgotten
- **THEN** `gold.purge_forgotten`, registered in the `vault-security` cascade, deletes every label with a key among the lineage's record tombstones and every derived label that depended on one, recomputes the label fingerprint, writes a count-only `label_purges` receipt and records the applied forget epoch, in one `labels.db` transaction

#### Scenario: Interrupted purge recovers before any read
- **WHEN** the vault cascade committed but the label purge did not
- **THEN** the next open of `labels.db` replays the pending purge from the vault's tombstones before any read, or fails with `LabelPurgePendingError` naming `ucontacts eval labels purge`, and replaying an applied epoch deletes nothing

### Requirement: Evaluation command and release gate
The CLI SHALL provide `ucontacts eval` with `run`, `generate`, `labels build`, `audit sample` and `audit review`, and `run --gate` SHALL enforce the ROADMAP 1.0 thresholds on `TEST_SEED`, FEBRL and `synthetic-10k`.

#### Scenario: Gate thresholds
- **WHEN** `ucontacts eval run --gate` runs
- **THEN** it exits 0 only when wrongful automatic merges are zero as specified, and per family resolved-correct rate ≥ 0.98, resolved precision ≥ 0.995, abstention ≥ 0.95, ECE of published probabilities ≤ 0.05 with at least 80% of scored items in validated populations, recall@20 ≥ 0.99, zero retrieval-query violations, and p95 latency ≤ 100 ms per engine call on `synthetic-10k`, for every applicable metric, with no applicable metric `underpowered`
- **AND** the MCP round-trip budget is not part of this gate; it is measured by the ROADMAP's joint latency and acceptance gate
- **AND** otherwise it exits 1 naming each failing metric, family, value and threshold

#### Scenario: Reports name what was measured
- **WHEN** any report is produced
- **THEN** it begins with `model_version`, `GENERATOR_VERSION`, seeds, world and FEBRL fingerprints, calibration map fingerprint, package version, git commit with a `dirty` flag, CPU model, and the label fingerprint for owner runs
