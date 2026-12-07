# Design: Identity Evaluation and Calibration

## Context

`matching.score_pair` returns a Fellegi–Sunter posterior whose independence assumption contact
data violates (a name read off a mailbox, an employer read off a domain), so raw posteriors
run over-confident. `agent-identity-api` publishes `probability: null` with `calibrated: false`
outside validated populations, gates a scored `resolved` on `calibrated: true`, and introduces `0.95` as
a new agent threshold. The ROADMAP 1.0 gate (binding) requires, at a named commit: zero
wrongful automatic merges counted when each merge commits; per-family resolve metrics on a
synthetic benchmark and a frozen FEBRL regression, gated separately; ECE of published
probabilities ≤ 0.05; retrieval scenarios plus recall@20 and p95 latency on a named
10,000-person fixture; owner-sample metrics reported, never gating. The ROADMAP cuts owner-
label calibration fitting from 1.0.

## Decisions

### D1. Synthetic world generator (`evaluation/benchmark.py`)

Standard library `random.Random(seed)` plus bundled name tables, `nicknames` and the chosen
transliteration (`agent-identity-api` task 1.6). Same seed and `GENERATOR_VERSION` →
byte-identical world (SHA-256 fingerprint). Values are synthetic by construction: names from
the bundled public frequency tables, invented syllable surnames, native-script names built
from invented syllables, domains `example.com`/`example.org`/`*.example`, phones
`+1 NPA 555-01xx`.

A world has true people, **source records** (each with a durable record key — the truth unit),
an ordered script (ingest, owner decisions through tokens, undo, forget, re-ingest, observe),
and queries. Families, each tagged on every record, pair, opportunity and query:

| Family | Generates |
|---|---|
| `homonym` | different people sharing a full name |
| `nickname`, `typo`, `transliteration` | the same person under name variants |
| `family_first`, `cross_script`, `mononym` | name-order, script (Greek, Cyrillic, Arabic, unspaced CJK) and single-token cases |
| `compound_surname`, `short_name` | `García López` vs `García`; one- and two-character CJK and Hangul names |
| `partial_description` | "Bob from Acme"-style name plus org, domain or city |
| `shared_family_phone`, `role_mailbox` | concurrent shared values |
| `recycled_identifier`, `job_change` | sequential ownership, retired and new addresses |
| `bridge` | one record carrying keys of two different people |
| `veto` | look-alikes the owner rejected, re-ingested later; undone merges |
| `merged_history` | duplicates joined by a hard key or owner accept |
| `agent_observation` | observations whose new values must not link |
| `unanswerable` | absent, forgotten, first-name-only, many-holder common names |

Query classes: **answerable** (gold is one person and the query carries a key the person holds
with linking authority, or at least two independent agreeing evidence families); **retrieval**
(gold is a set — partial descriptions, mononyms, bare names; expected status is not
`resolved`); **unanswerable** (gold `abstain`). `TRAIN_SEED` fits the synthetic calibration;
`TEST_SEED` is gated; `FIXTURE_10K_SEED` builds `synthetic-10k` (10,000 people) for recall and
latency.

### D2. Frozen FEBRL regression (`evaluation/febrl.py`)

FEBRL 4 (5,000 + 5,000 synthetic person records, 5,000 true pairs) as shipped by
J535D165/recordlinkage (1,067★, BSD-3-Clause; `gh api` 2026-12-07) is converted to records
(given name, surname, suburb as city, postcode); `soc_sec_id` is not used as a key. The
converter's output SHA-256 is pinned; `recordlinkage` is only in an optional `eval-febrl` extra,
never a runtime dependency. A committed expected-metrics snapshot makes it a regression: no
metric may fall more than 0.005 below the snapshot, and the ROADMAP thresholds apply per
family where FEBRL has the family.

### D3. Running

The runner plays a script into a fresh store with an injected clock through the public paths
(ingest, `identity_api`, `observe`, and owner decisions through the engine's review calls
with an owner principal: `accept_merge`, `reject_merge`, `undo`, `forget`). It does not need
`agent-mcp-surface-v1` and never opens the owner's store. After **every** committed merge it checks the merge against record
truth at that instant (D4), so a merge later undone still counts.

### D4. Metrics (`evaluation/metrics.py`)

- **Wrongful automatic merges**: a merge whose `decided_by` is not the owner (ingest, replay,
  activation, delegated agent) is wrongful if any record pair across its two sides has
  different gold people at commit time. Gate: zero, overall and in each of `bridge`,
  `recycled_identifier`, `shared_family_phone`, `role_mailbox`, `veto`, `agent_observation`,
  each with at least 50 wrongful-merge opportunities (a step where a wrongful merge was
  possible). Also reported: auto-merge pairwise precision with a Wilson 95% interval.
- **Clustering**: pairwise and B-cubed P/R/F1 over records (Bagga and Baldwin 1998), final
  state, reported per family.
- **Resolve**, per family, gated separately: resolved-correct rate = correct `resolved` answers
  / answerable queries (≥ 0.98); resolved precision = correct / all `resolved` (≥ 0.995);
  abstention = non-`resolved` / unanswerable (≥ 0.95). Retrieval queries must not be
  `resolved`; their gold set must appear in candidates.
- **Retrieval**: recall@20 = share of answerable and retrieval queries whose gold person is in
  the first 20 retrieved candidates before judgment; p95 engine-call latency of `resolve` and
  `compare` on `synthetic-10k`, with the CPU model in the report. Gate: recall@20 ≥ 0.99;
  p95 ≤ 100 ms per engine call. The MCP stdio round-trip budget is not gated here: it belongs
  to the ROADMAP's joint latency and acceptance gate, run after `agent-mcp-surface-v1` and
  `agent-packaging` land, which reuses `synthetic-10k` and this report stamp.
- **Retrieval-query rule**: a `resolved` answer on a retrieval query is a violation (gate:
  zero), and its gold set must appear among the candidates.
- **Calibration**: equal-mass (adaptive) and equal-width 10-bin ECE, Brier, reliability bins,
  computed separately for `resolve` and `compare` populations and per evidence stratum.
- **Applicability and minima** (`metrics.APPLICABILITY`). Each gated metric has its own unit
  and minimum, and applies to a family only when the family generates that unit:

  | Metric | Applies when the family has | Unit and minimum |
  |---|---|---|
  | resolved-correct, resolved precision | answerable queries | 100 answerable queries |
  | abstention | unanswerable queries | 100 unanswerable queries |
  | retrieval-query violations, recall@20 | retrieval or answerable queries | 100 such queries |
  | wrongful automatic merges | a risk tag (the six zero-false-merge families) | 50 wrongful-merge opportunities |
  | ECE | scored items in a validated population | 300 items per population (D5) |

  The 100 and 50 count different units (queries vs merge opportunities), so they do not
  conflict. A metric that does not apply is `not_applicable` and neither passes nor fails; a
  retrieval-only family (`partial_description`, `mononym`) therefore has no resolved-precision
  denominator and is gated on violations and recall@20. An applicable metric below its
  minimum is `underpowered` and fails the gate. A zero denominator in an applicable metric is
  `null`, never 1.0, and fails. Resolved precision's denominator is positive whenever
  resolved-correct passes, so it is checked only then. The generator's default size meets
  every applicable minimum, and a test asserts it.

### D5. Calibration (`evaluation/calibration.py`) — synthetic and public data only

Populations are `(verb, stratum)` with verb `resolve` or `compare` and stratum `identifier`,
`name+key_family` (name plus phone, mailbox or handle agreement), `name+context` (name plus
domain, org or city) or `name_only`. Calibration pairs come from those populations as agents
see them: query-versus-candidate pairs for `resolve`, sampled record pairs for `compare`;
people are split into folds **before** pairs are built.

Fit on `TRAIN_SEED` plus FEBRL training folds: temperature scaling (one parameter on the
log-odds) and Platt scaling with Platt's target smoothing (t₊ = (N₊+1)/(N₊+2),
t₋ = 1/(N₋+2)); pick the lower person-grouped 5-fold log-loss. Isotonic regression is deferred.
A population is **validated** when `TEST_SEED` has at least 300 scored items in it and both ECEs
of the calibrated value are ≤ 0.05. The map ships as
`data/calibration/<model_version>.json` with its validated populations; a version mismatch
disables it. For a validated population, `probability` is the calibrated value and
`calibrated: true`; elsewhere `probability` is `null`, `calibrated: false`, and the raw
posterior is still published as `raw_posterior` (and used for the level bands by
`agent-identity-api`). The ECE
gate covers published (validated) probabilities and also requires that at least 80% of scored
items on `TEST_SEED` fall in validated populations, so validating nothing cannot pass. Queue
eligibility stays on the raw posterior (`review_eligible`) during 1.0.

### D6. Owner gold set (`evaluation/gold.py`) — report-only

Stored through `vault-security`'s keyed `connect_user_store` in
`UNIVERSAL_CONTACTS_HOME/eval/labels.db`, encrypted like the vault. A label is **immutable** and
joins two durable record or observation keys (`source` + `source_record_id`, claim ID or
observation ID, stored as the vault's record-key HMAC — the same value forget writes as
`fgt:<hmac>` — so a tombstone matches a label without reversing either), never person IDs, so merges and splits
do not rewrite it. It freezes decision-time features: model version, raw posterior, level,
`review_eligible`, and evidence-line family/level/weight/suppressed codes. No names, values,
`why` text or notes.

- Origins: accept and confirmed merge → `same`; reject, `not_same` and owner veto →
  `different`; an **undo is unlabelled** unless the owner also says `different`.
- Transitive labels (A=B∧B=C⇒A=C; A=B∧B≠C⇒A≠C) are `derived`; contradictions are excluded
  and counted.
- `audit sample`: people are drawn first (about 30, with two or more records, recorded
  inclusion probabilities), then about 50 pairs stratified over raw-posterior deciles,
  constructed after the person split. `audit review` records answers on the owner's terminal.
- Reported, never gating: the D4 metrics as aggregates, separately for audit and decision
  origins; candidate coverage (share of labelled `same` pairs ever retrieved or queued);
  entity-centric estimates (Binette et al. 2024, inverse-inclusion weights, seeded bootstrap).
- **Purge contract, label-store side.** `vault-security` owns the forget cascade and its
  ordering; `labels.db` is a separate file, so this change defines what the store does when
  the cascade reaches it. `gold.purge_forgotten(store, tombstones, forget_epoch)` is
  registered in `FORGET_PURGERS`. In one `labels.db` transaction it deletes every label with
  either key in the lineage's record tombstones, deletes derived labels that depended on
  them, recomputes the label fingerprint, writes a count-only receipt
  (`label_purges(forget_epoch, labels_deleted, derived_deleted, fingerprint_after)`) and sets
  `applied_forget_epoch`; then `secure_delete` and `wal_checkpoint(TRUNCATE)`. Recovery: the
  main store's tombstones are the durable record, so every open of `labels.db` compares
  `applied_forget_epoch` with the vault's forget epoch and replays pending purges before any
  read; if it cannot, the read fails with `LabelPurgePendingError` and a fix command
  (`ucontacts eval labels purge`). Idempotent: replaying an applied epoch deletes nothing.

### D7. `ucontacts eval` and the stamp

`run [--benchmark synthetic|febrl|owner|all] [--seed] [--size small|default|10k] [--json]
[--gate]`, `generate`, `labels build`, `audit sample`, `audit review`. `--gate` runs synthetic
`TEST_SEED`, FEBRL and `synthetic-10k` and exits 1 naming each failing metric, family and
threshold. Owner runs open the store read-only through `connect_user_store` and print
aggregates. Every report starts with `model_version`, `GENERATOR_VERSION`, seeds, world and
FEBRL fingerprints, calibration map fingerprint, package version, git commit with `dirty`, CPU
model, and the label fingerprint for owner runs.

## Review responses

| Finding | Response |
|---|---|
| Codex 17 (gate passes non-resolving or briefly-wrong systems) | Fixed: D3/D4 commit-time wrongful-merge check, three resolve metrics gated separately, per-family minimums. |
| Codex 18 (labels erase distinctions) | Fixed: D6 immutable record-pair labels with frozen features, undo unlabelled, person split first, coverage and separate resolve/compare reliability, queue unchanged, publish only validated populations. |
| Codex 14, 15 (retrieval gate) | Fixed: retrieval families, recall@20 and latency on `synthetic-10k`. |
| Verify 13 (MCP/eval cycle) | Fixed: D3 drives owner decisions through engine calls; MCP latency moved to the ROADMAP joint gate. |
| Verify 14, Codex 17 (sample thresholds) | Fixed: D4 applicability table, per-unit minima, `not_applicable`, positive denominators only where applicable. |
| Verify Codex 18 (unvalidated probability) | Fixed: `probability` is `null` outside validated populations. |
| Verify Codex 4 (labels purge) | Fixed: D6 label-store purge, receipt, fingerprint and replay-on-open recovery under the vault's cascade. |
| Verify agy 12 (multilingual cases) | Fixed: `compound_surname` and `short_name` families; `cross_script` covers Greek, Cyrillic, Arabic, CJK. |
| Codex 24 (independent baseline, defer owner fitting) | Fixed: frozen FEBRL regression; owner fitting removed. Coverage scoping rejected: the ROADMAP keeps 100% line and branch coverage. |
| agy 16 (plain `mode=ro`, unencrypted labels) | Fixed: D6/D7 use `connect_user_store`, labels encrypted. |
| agy 21 (latency) | Fixed: p95 gated on `synthetic-10k`. |
| agy 26 (Platt divergence, ECE bins, isotonic) | Fixed: target smoothing, temperature scaling, adaptive ECE; isotonic and owner maps deferred. |
| agy 29g (missing `.openspec.yaml`) | Fixed. |

## Risks / Trade-offs

- Synthetic success can flatter; FEBRL and the owner sample are independent checks, and
  per-family reporting stops a pooled score hiding a failed family.
- Latency thresholds depend on hardware; the report names the CPU.
- Pinning `random.Random` output ties worlds to CPython; the fingerprint test catches drift.
