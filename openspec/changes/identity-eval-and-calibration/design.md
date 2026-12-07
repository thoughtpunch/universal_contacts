# Design: Identity Evaluation and Calibration

## Context

`matching.score_pair` returns a Fellegi–Sunter posterior under a conditional-independence
assumption that contact data violates (a name parsed from a mailbox, an employer read off a
domain), so raw posteriors run over-confident. `agent-identity-api` exposes that posterior as
`probability` with `calibrated: false` and fixes the Match level bands at `0.95` and `0.20`.
The ROADMAP 1.0 gate requires, on a synthetic benchmark: auto-merge pairwise precision
≥ 0.999; resolve top-1 ≥ 0.98 on answerable queries; abstention ≥ 0.95 on unanswerable
queries; ECE ≤ 0.05; and the same metrics reported, aggregates only, on the owner's audited
sample. Nothing measures any of these today.

## Goals / Non-Goals

**Goals:** a reproducible public benchmark; an owner gold set that cannot leak personal
data; one metric implementation used for both; a calibration fit that refuses to claim more
than its labels support; one command; results stamped with what was measured.

**Non-Goals:** learning m/u weights; changing blocking; a UI beyond the CLI review prompt.

## Decisions

### D1. Synthetic benchmark generator (`evaluation/benchmark.py`)

Pure standard library: `random.Random(seed)` plus the bundled name tables, `nicknames` and
`unidecode`. `GENERATOR_VERSION` is a constant; the same seed and version produce
byte-identical output (fingerprint = SHA-256 of the canonical JSONL). Values are synthetic by
construction: given names and surnames are drawn by frequency class from the bundled public
frequency tables, rare surnames are invented from syllables, mail domains end in
`.example` or are `example.com` / `example.org`, phones are `+1 NPA 555-01xx` across many
area codes (the reserved fictional range; `normalize_phone_e164` accepts them).

The output is a **world**:

- `people`: true people (default 1,500; `--size small` = 200 for tests), each with a gold
  id, a household and an employer history;
- `records`: source records (default about 4,000) emitted from people through perturbations,
  each tagged with one or more **families**;
- `script`: an ordered ingest of records into a fresh store, with interleaved owner actions
  (accept with token, reject, undo, forget, re-ingest);
- `queries`: answerable queries with a gold person, and unanswerable queries with gold
  answer `abstain`.

Families and their minimum counts at default size:

| Family | What it generates | Min |
|---|---|---:|
| `homonym` | different people sharing an exact full name, some common, some rare | 80 pairs |
| `nickname` | the same person as a formal and a nickname given name | 80 people |
| `transliteration` | diacritics and transliteration variants (`unidecode`-equivalent and not) | 60 people |
| `shared_family_phone` | households of 2–5 contradicting names sharing a landline | 40 households |
| `role_mailbox` | colleagues sharing `info@`/`office@`-style addresses | 30 domains |
| `job_change` | a work address retired (`valid_until`), a new one, the same personal phone; recycled numbers | 80 people |
| `typo` | one-edit given-name or surname typos | 80 people |
| `merged_history` | duplicates joined by a hard identifier or an owner accept | 150 people |
| `unmerged_history` | look-alike pairs the owner rejected, re-ingested later; an undone merge | 60 pairs |
| `unanswerable` | absent people, first-name-only, common name with several holders, forgotten people | 200 queries |

Answerable queries (default 600) are drawn from records with their own perturbation (a
nickname, a different mailbox, a typo, an attribute set with org and city). Sizes are chosen
so the auto-merge pair count is at least 3,000, enough to resolve 0.999 precision (Wilson
95% interval reported). Calibration pairs are every pair the review queue's blocking
generates over the final store, plus a seeded random sample of 2,000 unblocked pairs, each
labelled from gold ids.

Two seeds are fixed in source: `TRAIN_SEED` (fits the shipped synthetic calibration map)
and `TEST_SEED` (the gate). The gate never fits on the data it scores.

### D2. Running a benchmark

`run` builds an engine on an in-memory (or temp-dir) store with an injected clock, plays the
script, then measures. It never opens the owner's store. Outputs: predicted clusters (live
persons and their records), every `resolve` answer, every `compare` probability on the
calibration pairs.

### D3. Metrics (`evaluation/metrics.py`)

With records as the elements, gold clusters G and predicted clusters C:

- **Pairwise**: P = |pairs(C) ∩ pairs(G)| / |pairs(C)|, R = … / |pairs(G)|, F1 harmonic mean.
  Reported twice: **auto-merge** (clusters after the script with owner accepts removed, i.e.
  what the engine merged on its own) — the 0.999 gate — and **final** (with owner actions).
- **B-cubed** (Bagga and Baldwin 1998): per record r, P_r = |C(r) ∩ G(r)| / |C(r)|,
  R_r = |C(r) ∩ G(r)| / |G(r)|, averaged over records; F1 of the averages.
- **Entity-centric** (Binette et al. 2024): for a sample of gold clusters drawn with
  inclusion probability π_i, ratio estimators of pairwise and B-cubed precision and recall
  weighted by 1/π_i, with a 95% bootstrap interval (1,000 resamples, seeded). Used on the
  owner's audited people; on synthetic data the exact values are also computed, and a test
  checks the estimator against them.
- **Resolve**: top-1 accuracy = share of answerable queries whose first candidate is the gold
  person; resolved precision = share of `resolved` answers that are right; resolved coverage;
  abstention rate = share of unanswerable queries whose status is not `resolved`.
- **Calibration**: over pairs with a non-null probability, 10 equal-width bins on [0, 1];
  ECE = Σ_b (n_b / N) · |accuracy_b − mean_probability_b|; Brier score; per-bin counts.
  Reported for raw and calibrated probabilities, overall and per family.
- Every metric reports its denominator; a metric with denominator 0 is `null`, never 1.0.

### D4. Owner gold set (`evaluation/gold.py`)

Stored in `UNIVERSAL_CONTACTS_HOME/eval/labels.db` (SQLite, outside the repo; `.gitignore`
already blocks `*.db`). A label row holds: `label_id`, `a_person_id`, `b_person_id`
(opaque, ordered), `label` (`same` / `different`), `origin` (`accept`, `confirm_merge`,
`reject`, `not_same`, `undo`, `audit_pair`, `audit_person`, `derived`), `decided_at`,
`model_version`, raw posterior, Match level, the evidence lines' `family`, `level`, `weight`
and `suppressed` only, and the audit stratum with its inclusion probability. It never holds
names, identifier values, `why` text, notes or reasons sentences.

- **Harvest** (`labels build`, idempotent): accepted candidates and confirmed merges →
  `same`; rejections, `not_same` assertions, owner vetoes and undone merges → `different`.
  Ids pass through the `stable-person-ids` redirect. The scorer result at decision time is
  taken from the candidate's stored reasons; when absent it is recomputed and marked so.
- **Transitive labels**: A=B ∧ B=C ⇒ A=C; A=B ∧ B≠C ⇒ A≠C, marked `derived`. Contradictory
  components are excluded and counted, never resolved by guessing.
- **Audit** (`audit sample`): about 50 pairs stratified over raw-posterior deciles of blocked
  pairs plus unblocked random pairs, and about 30 live people with two or more source
  records, sampled with recorded inclusion probabilities. `audit review` shows each pair or
  person card on the owner's terminal and records the answer (`same`, `different`, `skip`;
  for a person: one person, or which records do not belong).
- **Forget**: labels touching a forgotten person are deleted at every `labels build` and
  ignored by every run.
- **Fingerprint**: SHA-256 over sorted `label_id`s, reported so two runs can be compared
  without revealing anything.

Selection bias is reported, not hidden: queue decisions come from the uncertain band, so
calibration and metrics are reported separately for `audit` and `decision` origins, and the
calibration fit uses only audited pairs plus decisions weighted by their stratum.

### D5. Calibration (`evaluation/calibration.py`)

Input: raw posterior → log-odds L, label y, grouped by person (folds never split a person).

| Labels with a probability (n), per class | Method |
|---|---|
| n < 100 or fewer than 20 of either class | **report-only**: reliability of the raw posterior; no map |
| 100 ≤ n < 500, ≥ 20 per class | **Platt**: p = σ(a·L + b), fitted by Newton's method, a > 0 enforced |
| n ≥ 500, ≥ 50 per class | **isotonic** (pool-adjacent-violators on L) if its 5-fold grouped log-loss beats Platt's; else Platt |

A fitted map is **adopted** only when its 5-fold grouped held-out ECE is ≤ 0.05 and lower
than the raw posterior's. Maps are monotone non-decreasing, so rankings never change.
A map is a small JSON file: `{method, params or steps, model_version, source, label_count,
label_fingerprint, heldout_ece, fitted_at, generator_version?, seed?}`. A map whose
`model_version` differs from `matching.MODEL_VERSION` is ignored.

Map precedence: an adopted owner map in `UNIVERSAL_CONTACTS_HOME/eval/` (written only by
`calibrate --apply`); else the shipped synthetic map `data/calibration/<model_version>.synthetic.json`
fitted on `TRAIN_SEED`; else none. Responses then carry `probability` (calibrated),
`raw_posterior`, `calibrated: true` and `calibration: {source, method, label_count}`; with no
map, `probability` equals the raw posterior and `calibrated: false`.

The Match level bands (`0.95`, `0.20`) apply to `probability`. The review producer's
threshold is applied to the calibrated value too, so the queue and the levels never
disagree. `calibrate --apply` first runs the `rescore-candidates` dry run and reports how
many pending candidates would enter or leave the queue; the owner then runs
`rescore-candidates --apply`.

### D6. `ucontacts eval`

```
ucontacts eval run [--benchmark synthetic|owner|all] [--seed N] [--size small|default]
                   [--json] [--gate]
ucontacts eval generate --seed N [--size …] --out DIR
ucontacts eval labels build
ucontacts eval audit sample [--pairs 50] [--people 30]
ucontacts eval audit review
ucontacts eval calibrate [--apply]
```

`run --benchmark owner` opens `people.db` read-only (`mode=ro` URI) and prints aggregates
only. `--gate` evaluates the four synthetic thresholds and exits 1 with the failing metrics
named; owner metrics are printed next to the same thresholds but never fail the gate.

### D7. Report stamp

Every report (text and `--json`) starts with: `model_version`, `generator_version`, seed,
world fingerprint, calibration map (source, method, fingerprint or `none`), package
`__version__`, git commit (`git rev-parse --short HEAD` when run from a checkout, with
`dirty: true` if the tree has changes; `unknown` otherwise), and the label fingerprint for
owner runs. A report without a commit cannot be quoted as release evidence.

## Risks / Trade-offs

- **Synthetic success can flatter.** The generator encodes our own beliefs about contacts;
  the owner sample exists to contradict it, and per-family breakdowns show where.
- **Few owner labels.** The minimum-label rule keeps `calibrated: false` honest rather than
  fitting noise.
- **Bands move with calibration.** A new map can change the queue; adoption is an explicit
  owner step with a dry-run count.
- **Byte-identical seeds pin the standard library's `random`.** A Python change to
  `random.Random` would change worlds; the fingerprint test catches it and bumps
  `GENERATOR_VERSION`.
