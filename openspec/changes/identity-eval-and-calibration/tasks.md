# Tasks

## 1. Benchmarks
- [ ] 1.1 `evaluation/benchmark.py`: world model with durable record keys, `GENERATOR_VERSION`, fingerprint, synthetic value sources
- [ ] 1.2 One generator per family (D1 table, incl. `compound_surname`, `short_name`, Greek/Cyrillic/Arabic/CJK `cross_script`) with family tags; answerable, retrieval and unanswerable queries
- [ ] 1.3 `TRAIN_SEED`, `TEST_SEED`, `FIXTURE_10K_SEED` and `synthetic-10k`
- [ ] 1.4 `evaluation/febrl.py`: FEBRL 4 converter with pinned SHA-256; `eval-febrl` extra; committed expected-metrics snapshot

## 2. Runner and metrics
- [ ] 2.1 Isolated runner with injected clock through public engine paths (owner decisions via engine review calls, no MCP); commit-time check of every non-owner merge against record truth
- [ ] 2.2 Wrongful-merge counts and opportunities per family; auto-merge precision with Wilson interval
- [ ] 2.3 Pairwise and B-cubed per family; resolved-correct, resolved precision, abstention per family
- [ ] 2.4 Recall@20, retrieval-query violations and p95 engine latency on `synthetic-10k` (MCP latency is the joint gate's)
- [ ] 2.5 Equal-mass and equal-width ECE, Brier, reliability for `resolve` and `compare`
- [ ] 2.6 `metrics.APPLICABILITY`: per-metric unit and minimum, `not_applicable`, `underpowered`, `null`; default-size generator meets every applicable minimum

## 3. Calibration
- [ ] 3.1 Population keys `(verb, stratum)`; person split before pair construction
- [ ] 3.2 Temperature scaling and target-smoothed Platt; grouped 5-fold selection
- [ ] 3.3 Validation rule (≥ 300 items, both ECEs ≤ 0.05); map file with validated populations; version check
- [ ] 3.4 Publish per population in `identity_api` (`probability` null elsewhere, `raw_posterior` always); queue eligibility unchanged

## 4. Owner gold set
- [ ] 4.1 Encrypted `labels.db` via `connect_user_store`; keys as the vault's record-key HMAC; frozen features
- [ ] 4.2 Harvest (undo unlabelled unless `different`); transitive derivation and contradiction exclusion
- [ ] 4.3 Person-first audit sampling; `audit review`
- [ ] 4.4 Report-only metrics by origin, candidate coverage, entity-centric estimates; `gold.purge_forgotten` in `FORGET_PURGERS`, `label_purges` receipts, fingerprint update, replay-on-open, `LabelPurgePendingError`, `ucontacts eval labels purge`

## 5. CLI and reports
- [ ] 5.1 `ucontacts eval run|generate|labels build|labels purge|audit sample|audit review`
- [ ] 5.2 `--gate` over `TEST_SEED`, FEBRL and `synthetic-10k` with the ROADMAP thresholds
- [ ] 5.3 Report stamp (model, generator, seeds, fingerprints, map, version, commit, dirty, CPU)

## 6. Tests (synthetic only; 100% line and branch coverage of `evaluation/` and touched modules)
- [ ] 6.1 Generator determinism and value-safety scan; every family present
- [ ] 6.2 Commit-time counter: a wrong merge later undone still counts; each zero-false-merge family exercised
- [ ] 6.3 Metric formulas on hand-built clusters; a non-`resolved` top candidate earns no credit; retrieval-only family passes with no resolved answers; `not_applicable` vs `underpowered` vs `null`; 50-opportunity and 100-query minima
- [ ] 6.4 Calibration: smoothing on separable data, selection, validation boundary, unvalidated population has `probability` null, version mismatch, queue unchanged
- [ ] 6.5 Gold set: immutable labels across merge and split, undo unlabelled, person-first sampling, no-PII scan, purge deletes direct and derived labels, crash between vault cascade and label purge recovered on open, replay idempotent
- [ ] 6.6 FEBRL checksum mismatch fails; snapshot regression rule
- [ ] 6.7 CLI `--gate` exit codes and failure naming; owner run read-only and never gating
- [ ] 6.8 `run --gate --size small` in the default suite; default, FEBRL and 10k behind an opt-in marker

## 7. Docs
- [ ] 7.1 README "Evaluation" section and calibrated-probability note in Matching
- [ ] 7.2 AGENTS.md: `evaluation/` layout line; `ucontacts eval run --gate` in "Before you say done" for matching changes
- [ ] 7.3 `openspec validate --all --strict`
