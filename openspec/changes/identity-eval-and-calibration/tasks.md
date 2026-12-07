# Tasks

## 1. Benchmark generator (`evaluation/benchmark.py`)
- [ ] 1.1 World model (people, households, employer history, records, script, queries), `GENERATOR_VERSION`, canonical JSONL and fingerprint
- [ ] 1.2 Synthetic value sources: frequency-class names from bundled tables, invented syllable surnames, `.example` domains, `+1 NPA 555-01xx` phones
- [ ] 1.3 One generator per family with default minimum counts; family tags on every record, pair and query
- [ ] 1.4 Answerable and unanswerable query generators; calibration pair set (blocked plus seeded random unblocked)
- [ ] 1.5 `TRAIN_SEED` / `TEST_SEED`; `--size small|default`

## 2. Runner and metrics
- [ ] 2.1 Isolated runner: fresh store, injected clock, script replay through ingest, `review_token` accept/reject, undo, forget, re-ingest
- [ ] 2.2 `evaluation/metrics.py`: pairwise and B-cubed P/R/F1, auto-merge vs final, Wilson intervals
- [ ] 2.3 Resolve metrics: top-1, resolved precision and coverage, abstention rate
- [ ] 2.4 Calibration metrics: ECE (10 bins), Brier, reliability bins, raw and calibrated, per family
- [ ] 2.5 Entity-centric estimators (Binette et al. 2024) with seeded bootstrap

## 3. Owner gold set (`evaluation/gold.py`)
- [ ] 3.1 `labels.db` under `UNIVERSAL_CONTACTS_HOME/eval/`; schema limited to opaque ids, labels, origins, scores, levels and evidence-line codes
- [ ] 3.2 Harvest from candidates, confirmed merges, `not_same`, vetoes and undo; stable-ID redirects; idempotent
- [ ] 3.3 Transitive derivation and contradiction exclusion
- [ ] 3.4 Stratified audit sampling with inclusion probabilities; interactive `audit review`
- [ ] 3.5 Forget purge; label fingerprint

## 4. Calibration (`evaluation/calibration.py`)
- [ ] 4.1 Platt (Newton, a > 0) and isotonic (PAV) on log-odds; person-grouped 5-fold CV
- [ ] 4.2 Minimum-label rule and adoption test (held-out ECE ≤ 0.05 and better than raw)
- [ ] 4.3 Map file format, version check, precedence; shipped `data/calibration/<model_version>.synthetic.json` fitted on `TRAIN_SEED`
- [ ] 4.4 Apply the map in `matching` / `identity_api`: `probability`, `raw_posterior`, `calibrated`, `calibration`; bands and review threshold on the calibrated value
- [ ] 4.5 `calibrate --apply` with the rescore dry-run count

## 5. CLI and reports
- [ ] 5.1 `ucontacts eval` group: `run`, `generate`, `labels build`, `audit sample`, `audit review`, `calibrate`
- [ ] 5.2 Report stamp (model, generator, seed, fingerprints, map, version, commit, dirty)
- [ ] 5.3 `--gate` with the four ROADMAP thresholds; owner metrics reported, never gating; owner store opened `mode=ro`

## 6. Tests (synthetic only; 100% line and branch coverage of `evaluation/` and every touched module)
- [ ] 6.1 Generator determinism (fingerprint pinned per `GENERATOR_VERSION`), family minimums, value-safety scan (no domain outside the example set, no phone outside `555-01xx`)
- [ ] 6.2 Metric formulas on hand-built clusters with known answers, including empty denominators → `null`
- [ ] 6.3 Entity-centric estimator vs exact value on a synthetic world (within interval)
- [ ] 6.4 Calibration: each branch of the minimum-label rule, Platt and PAV on known data, monotonicity, adoption refusal, version mismatch ignored, precedence order
- [ ] 6.5 Gold set: harvest, idempotency, transitive and contradictory components, forget purge, a scan proving no name or identifier value is stored
- [ ] 6.6 Runner never opens the owner store (guarded `UNIVERSAL_CONTACTS_HOME`), owner run opens read-only
- [ ] 6.7 CLI: `--gate` exit codes on passing and failing fixtures, report stamp fields, `--json` shape
- [ ] 6.8 `run --gate --size small` in the default test suite; full default size behind an opt-in marker

## 7. Docs
- [ ] 7.1 README: "Evaluation" section (what is measured, the gate, how to run, privacy of the gold set) and calibrated probability in the Matching section
- [ ] 7.2 AGENTS.md: layout line for `evaluation/`; "Before you say done" adds `ucontacts eval run --gate` for matching changes; owner gold set lives outside the repo
- [ ] 7.3 ROADMAP: link the gate to `ucontacts eval run --gate`
- [ ] 7.4 `openspec validate identity-eval-and-calibration --strict` and `openspec validate --all --strict` pass
