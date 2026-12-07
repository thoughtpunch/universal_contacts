# Proposal: Identity Evaluation and Calibration (`identity-eval-and-calibration`)

## Prior Art

### Reused
- **The engine itself, unchanged, as the system under test**: ingest through the
  `IdentitySink`, `identity_api.resolve` / `compare` (from `agent-identity-api`),
  `matching.score_pair` and `MODEL_VERSION`, review decisions in `merge_candidates`,
  `veto_pairs`, `merge_veto`, `corrections` and merge events.
- **Bundled data**: `data/firstnames.json`, `data/surnames.json` (frequency classes), the
  `nicknames` package (already a dependency) for nickname pairs, `unidecode` for
  transliteration variants.
- **Metrics as published formulas, reimplemented**: pairwise P/R/F1; B-cubed (Bagga and
  Baldwin 1998); entity-centric estimators from a cluster sample (Binette, Steorts et al.
  2024, arXiv 2404.05622); expected calibration error and reliability bins; Platt scaling
  and isotonic regression (pool-adjacent-violators). See
  [entity-resolution notes](../../../docs/research/2026-12-07-entity-resolution-and-standards.md) §0 item 9 and §4.
- **The gold-set recipe** in the same notes (§4.3): owner decisions plus a stratified random
  audit, vetoes as hard negatives, careful transitive labels, frozen snapshots.

### Considered, not adopted (verified with `gh api`, 2026-12-07)
- **OlivierBinette/er-evaluation** (40★, AGPL-3.0, last push 2023-12): the reference
  implementation of the 2024 estimators; AGPL and stale, and the formulas are short.
- **scikit-learn** (68.5k★, BSD-3-Clause, active): has `IsotonicRegression` and logistic
  calibration, but adds a large compiled dependency for two fits of a few dozen lines.
- **joke2k/faker** (19.5k★, MIT, active): realistic fake people risk resembling real ones
  and its locale data changes between releases, which breaks byte-identical seeds.
- **Febrl data in J535D165/recordlinkage** (1,067★, BSD-3-Clause, last push 2024-02) and
  Splink's synthetic people (moj-analytical-services/splink, 2,629★, MIT): no multi-handle
  records, nicknames, shared family phones or role mailboxes — the cases that matter here.

### Built, and why
The research found no benchmark that measures person-identity accuracy for agents
([agent-memory notes](../../../docs/research/2026-12-07-agent-memory-systems.md) §14, §16 item 9).
We build a seeded synthetic benchmark generator, an owner gold set that leaks no personal
data, the metric suite, a calibration fit with a minimum-label rule, and `ucontacts eval`.

## Why

ROADMAP question 2 asks "how confident?", and principle 2 says abstain out loud. Today the
scorer's posterior is a model output with no evidence that 0.9 means right nine times in
ten, and `REVIEW_THRESHOLD` is marked provisional. The librarian role must prove accuracy,
and the 1.0 release gate is stated in numbers no command measures. This change measures
them, names the scorer version and commit they were measured at, and turns
`calibrated: false` into `true` only when the data supports it.

## What Changes

- **Synthetic public benchmark**: a committed, seeded generator (no real data) of true
  people, perturbed source records, an ingest-and-review script, and resolve queries. It
  covers same-name-different-people, nicknames, transliteration and diacritics, shared
  family phones, role mailboxes, job changes, typos, merged and unmerged histories, and
  unanswerable queries, each tagged so results break down by family.
- **Owner gold set**: labels harvested from review decisions plus a stratified random audit
  of pairs and whole people, stored under `UNIVERSAL_CONTACTS_HOME/eval/`, keyed by opaque
  `person_id`, holding no names, identifiers or free text; forgotten people are purged.
- **Metrics**: pairwise P/R/F1 and B-cubed P/R/F1 (with entity-centric estimates on the owner
  sample), resolve top-1 accuracy, resolved precision, abstention rate on unanswerable
  queries, expected calibration error, Brier score and reliability bins, by family.
- **`ucontacts eval`**: `run`, `generate`, `labels build`, `audit sample`, `audit review`,
  `calibrate`. `run --gate` exits non-zero unless the 1.0 thresholds hold on the synthetic
  benchmark. Every report names `model_version`, generator version and seed, calibration
  map, package version and git commit.
- **Calibration**: report-only below 100 labels; Platt scaling at 100–499; isotonic at 500
  or more when cross-validation prefers it; adopted only when held-out ECE ≤ 0.05.
  `probability` becomes the calibrated value, the raw posterior stays visible, and the
  Match level bands (`0.95`, `0.20`) apply to the calibrated value.

## Capabilities

### New Capabilities
- `identity-evaluation`: benchmark, gold set, metrics, the eval command, reports, the gate.

### Modified Capabilities
- `identity-resolution`: calibrated probability and calibration-map adoption.

## Impact

- New `src/universal_contacts/evaluation/` (`benchmark.py`, `gold.py`, `metrics.py`,
  `calibration.py`, `report.py`); `cli.py` (`eval` group); `matching.py` (apply an active
  calibration map); `identity_api.py` (`calibrated`, `raw_posterior`, `calibration`).
- No change to `people.db` schema; the eval store is a separate file outside the repo.
- No new runtime dependency.
- Adopting a map can move pending candidates across the review threshold; adoption reports
  the count and `rescore-candidates --apply` applies it.

## Out of scope

Active learning or re-estimating m/u weights from labels (after 1.0); LLM adjudication;
public datasets beyond the synthetic benchmark; gating releases on the owner sample (it is
reported, per the ROADMAP).

## Open questions

1. Is a quarterly audit of about 50 pairs and 30 people an acceptable owner burden?
2. Should a map fitted on owner labels ever ship as the default for other users? Proposed:
   never; the shipped default is the synthetic-fitted map, labelled as such.
3. Are 100 / 500 labels the right Platt / isotonic cut points for a store of a few thousand
   people?
