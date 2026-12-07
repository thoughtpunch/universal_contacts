# Tasks

## 0. Preconditions
- [ ] 0.1 `location-enrichment` and `agent-identity-api` archived (and every row they depend on)

## 1. Benchmarks
- [ ] 1.1 `evaluation/benchmark.py`: world model with durable record keys, `GENERATOR_VERSION`, fingerprint, synthetic value sources incl. invented localities
- [ ] 1.2 One generator per family (D1 table, incl. `compound_surname`, `short_name`, Greek/Cyrillic/Arabic/CJK `cross_script`, stated-city `partial_description`, `phone_location_city`) with family tags; answerable, retrieval and unanswerable queries
- [ ] 1.3 Scripts exercise sync, import, activation, replay after a staged rebuild, and observe
- [ ] 1.4 `TRAIN_SEED`, `TEST_SEED`, `FIXTURE_10K_SEED` and `synthetic-10k`
- [ ] 1.5 `evaluation/febrl.py`: FEBRL 4 converter with pinned SHA-256 (suburb as stated `location`); `eval-febrl` extra; committed expected-metrics snapshot

## 2. Runner and metrics
- [ ] 2.1 Isolated runner with injected clock through public engine paths (owner decisions via engine review calls, no MCP)
- [ ] 2.2 Commit-time check of every non-owner merge and every non-owner attachment (record to person, agent claim to located person) against record truth, tagged by path
- [ ] 2.3 Wrongful-merge and wrongful-attachment counts and opportunities per family and path; Wilson intervals
- [ ] 2.4 Pairwise and B-cubed per family; resolved-correct, resolved precision, abstention per family
- [ ] 2.5 Recall@20, retrieval-query violations (incl. `phone_location` matched without opt-in) and p95 engine latency on `synthetic-10k`
- [ ] 2.6 Equal-mass and equal-width ECE, Brier, reliability for `resolve` and `compare`
- [ ] 2.7 `metrics.APPLICABILITY`: per-metric unit and minimum, `not_applicable`, `underpowered`, `null`; default-size generator meets every applicable minimum

## 3. Calibration
- [ ] 3.1 Population keys `(verb, stratum)`; person split before pair construction
- [ ] 3.2 Temperature scaling and target-smoothed Platt; grouped 5-fold selection
- [ ] 3.3 Validation rule (≥ 300 items, both ECEs ≤ 0.05); map file with validated populations; version check
- [ ] 3.4 Publish per population in `identity_api` (`probability` null elsewhere, `raw_posterior` always); queue eligibility unchanged

## 4. CLI and reports
- [ ] 4.1 `ucontacts eval run|generate`
- [ ] 4.2 `--gate` over `TEST_SEED`, FEBRL and `synthetic-10k` with the ROADMAP thresholds
- [ ] 4.3 Report stamp (model, generator, seeds, fingerprints, map, version, commit, dirty, CPU)

## 5. Tests (synthetic only; 100% line and branch coverage of new and changed modules)
- [ ] 5.1 Generator determinism and value-safety scan; every family present
- [ ] 5.2 Commit-time counters: a wrong merge later undone still counts; a wrong attachment with no merge event counts on each of sync, import, activation, replay and observe; a newly minted person is not an attachment; each zero-false family exercised
- [ ] 5.3 Metric formulas on hand-built clusters; a non-`resolved` top candidate earns no credit; retrieval-only family passes with no resolved answers; `not_applicable` vs `underpowered` vs `null`; 50-opportunity and 100-query minima
- [ ] 5.4 `phone_location_city`: match without `include_phone_location` is a violation; with it, the gold person is retrieved
- [ ] 5.5 Calibration: smoothing on separable data, selection, validation boundary, unvalidated population has `probability` null, version mismatch, queue unchanged
- [ ] 5.6 FEBRL checksum mismatch fails; snapshot regression rule
- [ ] 5.7 CLI `--gate` exit codes and failure naming
- [ ] 5.8 `run --gate --size small` in the default suite; default, FEBRL and 10k behind an opt-in marker

## 6. Docs
- [ ] 6.1 README "Evaluation" section and calibrated-probability note in Matching
- [ ] 6.2 AGENTS.md: `evaluation/` layout line; `ucontacts eval run --gate` in "Before you say done" for matching changes
- [ ] 6.3 `openspec validate --all --strict`
