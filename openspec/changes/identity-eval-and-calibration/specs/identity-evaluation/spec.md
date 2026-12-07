## ADDED Requirements

### Requirement: Seeded synthetic identity benchmark
The package SHALL include a committed generator, `evaluation.benchmark`, that builds a synthetic world of true people, source records with durable record keys, a script and queries from a seed, using no real personal data, with every record, pair, opportunity and query tagged by family.

#### Scenario: Same seed, same world
- **WHEN** the generator runs twice with the same seed, size and `GENERATOR_VERSION`
- **THEN** the two worlds are byte-identical and have the same SHA-256 fingerprint

#### Scenario: Synthetic values only
- **WHEN** a world is generated
- **THEN** every mail domain is `example.com`, `example.org` or ends in `.example`, every phone is in the `555-01xx` fictional range, every locality is an invented place name, and every name comes from the bundled frequency tables, the `nicknames` package or invented syllables

#### Scenario: Families cover the hard cases
- **WHEN** a default-size world is generated
- **THEN** it contains the families `homonym`, `nickname`, `typo`, `transliteration`, `family_first`, `cross_script` (Greek, Cyrillic, Arabic and unspaced CJK), `mononym`, `compound_surname`, `short_name`, `partial_description` (name plus org, domain or stated `location` city), `phone_location_city`, `shared_family_phone`, `role_mailbox`, `recycled_identifier`, `job_change`, `bridge`, `veto`, `merged_history`, `agent_observation` and `unanswerable`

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
- **THEN** wrongful automatic merges are zero overall and in each of `bridge`, `recycled_identifier`, `shared_family_phone`, `role_mailbox`, `veto` and `agent_observation`, and each of those families has at least 50 merge opportunities

### Requirement: Wrongful attachments are counted at commit
The evaluation SHALL check, at the moment it commits, every attachment not decided by the owner — a source record added to an existing person on the sync, import, activation or replay path, or an `agent` claim added to a located person through `observe` — against source-record truth, and SHALL count it wrongful if the attached record's gold person differs from the gold person of the records already on the target.

#### Scenario: A wrong link without a merge event
- **WHEN** an imported record is attached to an existing person whose records belong to a different gold person, and no merge event is written
- **THEN** the run reports one wrongful attachment on path `import`

#### Scenario: Every ingest path is checked
- **WHEN** the script contains sync, import, activation, replay and observe steps
- **THEN** each attachment is checked at its commit and counted under its path, and an attachment later undone or split off still counts

#### Scenario: Minting is not attaching
- **WHEN** a record creates a new person
- **THEN** no attachment is counted for it

#### Scenario: Zero-false-attachment families
- **WHEN** the gate runs
- **THEN** wrongful attachments are zero overall and in each of `bridge`, `recycled_identifier`, `shared_family_phone`, `role_mailbox`, `veto` and `agent_observation`, and each of those families has at least 50 attachment opportunities

### Requirement: Identity metrics per family
The evaluation SHALL compute from one implementation, per family and overall, each only where it applies to the family: pairwise and B-cubed precision, recall and F1; resolved-correct rate, resolved precision and abstention rate; recall@20 and p95 latency; equal-mass and equal-width ECE, Brier score and reliability bins for `resolve` and `compare` separately; each with its denominator.

#### Scenario: Resolve metrics are separate
- **WHEN** resolve answers are scored
- **THEN** resolved-correct rate is correct `resolved` answers over answerable queries, resolved precision is correct over all `resolved` answers, and abstention is non-`resolved` answers over unanswerable queries
- **AND** a candidate ranked first in an answer that is not `resolved` earns no credit

#### Scenario: Retrieval metrics
- **WHEN** retrieval is measured on `synthetic-10k`
- **THEN** recall@20 is the share of answerable and retrieval queries whose gold person is among the first 20 retrieved candidates, and p95 latency is reported for engine `resolve` and `compare` calls with the CPU model
- **AND** a `resolved` answer to a retrieval query is counted as a retrieval-query violation, and so is a `phone_location_city` person matching the queried city without `include_phone_location`

#### Scenario: Runs without the MCP surface
- **WHEN** the runner plays a script containing owner decisions
- **THEN** it commits them through the engine's review calls with an owner principal, and neither imports nor requires `agent-mcp-surface-v1`

#### Scenario: Pairwise and B-cubed definitions
- **WHEN** predicted clusters C and gold clusters G over the same records are compared
- **THEN** pairwise precision and recall are over same-cluster record pairs, and B-cubed precision and recall are |C(r) ∩ G(r)| / |C(r)| and |C(r) ∩ G(r)| / |G(r)| averaged over records

#### Scenario: Metric applicability
- **WHEN** a family generates no unit of a metric (answerable queries for resolved-correct and resolved precision, unanswerable queries for abstention, answerable or retrieval queries for recall@20 and retrieval-query violations, merge or attachment opportunities for the two counts)
- **THEN** that metric is `not_applicable` for the family and neither passes nor fails, so a retrieval-only family with no `resolved` answers is gated only on violations and recall@20

#### Scenario: Per-unit minima
- **WHEN** an applicable metric has fewer than its minimum units (100 queries of its class for query metrics, 50 opportunities for each of the merge and attachment counts, 300 items per population for ECE)
- **THEN** the family is `underpowered` for that metric and the gate fails, and the default-size world meets every applicable minimum

#### Scenario: Empty applicable denominator
- **WHEN** an applicable metric's denominator is zero
- **THEN** the metric is `null`, never `1.0`, and the gate fails

### Requirement: Evaluation command and release gate
The CLI SHALL provide `ucontacts eval` with `run` and `generate`, and `run --gate` SHALL enforce the ROADMAP 1.0 thresholds on `TEST_SEED`, FEBRL and `synthetic-10k`.

#### Scenario: Gate thresholds
- **WHEN** `ucontacts eval run --gate` runs
- **THEN** it exits 0 only when wrongful automatic merges and wrongful attachments are zero as specified, and per family resolved-correct rate ≥ 0.98, resolved precision ≥ 0.995, abstention ≥ 0.95, ECE of published probabilities ≤ 0.05 with at least 80% of scored items in validated populations, recall@20 ≥ 0.99, zero retrieval-query violations, and p95 latency ≤ 100 ms per engine call on `synthetic-10k`, for every applicable metric, with no applicable metric `underpowered`
- **AND** the MCP stdio round-trip budget is not part of this gate; `agent-packaging` measures it
- **AND** otherwise it exits 1 naming each failing metric, family, path, value and threshold

#### Scenario: Reports name what was measured
- **WHEN** any report is produced
- **THEN** it begins with `model_version`, `GENERATOR_VERSION`, seeds, world and FEBRL fingerprints, calibration map fingerprint, package version, git commit with a `dirty` flag, and CPU model
