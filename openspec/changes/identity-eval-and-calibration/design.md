# Design: Identity Evaluation and Calibration

## Context

`matching.score_pair` (model `fs-2026.12-3`, `name-folding-and-scorer-v3`) returns a
Fellegi–Sunter posterior whose independence assumption contact data violates (a name read off a
mailbox, an employer read off a domain), so raw posteriors run over-confident.
`agent-identity-api` publishes `probability: null` with `calibrated: false` outside validated
populations, gates a scored `resolved` on `calibrated: true`, and introduces `0.95` as a new
agent threshold. `location-enrichment` stores a stated `location` and a derived
`phone_location`; `agent-identity-api` retrieves by city from `location` only, and by
`phone_location` only on `include_phone_location`. The ROADMAP 1.0 gate (binding) requires, at
a named commit: zero wrongful automatic merges counted when each merge commits; per-family
resolve metrics on a synthetic benchmark and a frozen FEBRL regression, gated separately; ECE
of published probabilities ≤ 0.05; retrieval scenarios plus recall@20 and p95 latency on a
named 10,000-person fixture. The ROADMAP cuts owner-label calibration fitting from 1.0.

## Decisions

### D1. Synthetic world generator (`evaluation/benchmark.py`)

Standard library `random.Random(seed)` plus bundled name tables, `nicknames` and `anyascii`.
Same seed and `GENERATOR_VERSION` → byte-identical world (SHA-256 fingerprint). Values are
synthetic by construction: names from the bundled public frequency tables, invented syllable
surnames, native-script names built from invented syllables, domains
`example.com`/`example.org`/`*.example`, phones `+1 NPA 555-01xx`, localities from a bundled
list of invented place names.

A world has true people, **source records** (each with a durable record key — the truth unit),
an ordered script (sync, import, activation, replay, owner decisions, undo, forget, re-ingest,
observe), and queries. Families, each tagged on every record, pair, opportunity and query:

| Family | Generates |
|---|---|
| `homonym` | different people sharing a full name |
| `nickname`, `typo`, `transliteration` | the same person under name variants |
| `family_first`, `cross_script`, `mononym` | name-order, script (Greek, Cyrillic, Arabic, unspaced CJK) and single-token cases |
| `compound_surname`, `short_name` | `García López` vs `García`; one- and two-character CJK and Hangul names |
| `partial_description` | "Bob from Acme"-style name plus org, domain or stated `location` city |
| `phone_location_city` | a city held only as `phone_location`: a retrieval query without `include_phone_location` must not match it; with the flag it must |
| `shared_family_phone`, `role_mailbox` | concurrent shared values |
| `recycled_identifier`, `job_change` | sequential ownership, retired and new addresses |
| `bridge` | one record carrying keys of two different people |
| `veto` | look-alikes the owner rejected, re-ingested later; undone merges |
| `merged_history` | duplicates joined by a hard key or owner accept |
| `agent_observation` | observations whose new values must not link |
| `unanswerable` | absent, forgotten, first-name-only, many-holder common names |

Query classes: **answerable** (gold is one person and the query carries a `held` key of that
person or at least two independent agreeing evidence families); **retrieval** (gold is a set;
expected status is not `resolved`); **unanswerable** (gold `abstain`). `TRAIN_SEED` fits the
synthetic calibration; `TEST_SEED` is gated; `FIXTURE_10K_SEED` builds `synthetic-10k`.

### D2. Frozen FEBRL regression (`evaluation/febrl.py`)

FEBRL 4 (5,000 + 5,000 synthetic person records, 5,000 true pairs) as shipped by
J535D165/recordlinkage is converted to records (given name, surname, suburb as a source-stated
`location` locality, postcode); `soc_sec_id` is not used as a key. The converter's output
SHA-256 is pinned; `recordlinkage` is only in an optional `eval-febrl` extra. A committed
expected-metrics snapshot makes it a regression: no metric may fall more than 0.005 below the
snapshot, and the ROADMAP thresholds apply per family where FEBRL has the family.

### D3. Running

The runner plays a script into a fresh keyed store with an injected clock through the public
paths: sync and import of source records, activation, replay after a staged rebuild,
`identity_api`, `observe`, and owner decisions through the engine's review calls with an owner
principal (`accept_merge`, `reject_merge`, `undo`, `forget`). It does not need
`agent-mcp-surface-v1` and never opens the owner's store. After **every** commit that merges
people or attaches a record or value to a person, it checks the commit against record truth
at that instant (D4), so a commit later undone still counts.

### D4. Metrics (`evaluation/metrics.py`)

- **Wrongful automatic merges**: a merge whose `decided_by` is not the owner (ingest, replay,
  activation, delegated agent) is wrongful if any record pair across its two sides has
  different gold people at commit time.
- **Wrongful attachments**: an attachment is a commit, not decided by the owner, that adds a
  source record to an existing person (a `person_records` row, an identifier tenure opened on
  it) on the sync, import, activation or replay path, or adds an `agent` claim to a located
  person through `observe`. It is wrongful if the attached record's (or observation's) gold
  person differs from the gold person of the records already on the target at commit time. A
  new person minted for a record is not an attachment.
- **Gate** for both counts: zero, overall and in each of `bridge`, `recycled_identifier`,
  `shared_family_phone`, `role_mailbox`, `veto`, `agent_observation`, each with at least 50
  opportunities of that count (a step where a wrongful merge, or a wrongful attachment, was
  possible). Each count reports its path (`sync`, `import`, `activation`, `replay`, `observe`).
  Also reported: auto-merge and auto-attach pairwise precision with Wilson 95% intervals.
- **Clustering**: pairwise and B-cubed P/R/F1 over records, final state, per family.
- **Resolve**, per family, gated separately: resolved-correct rate = correct `resolved` answers
  / answerable queries (≥ 0.98); resolved precision = correct / all `resolved` (≥ 0.995);
  abstention = non-`resolved` / unanswerable (≥ 0.95).
- **Retrieval**: recall@20 = share of answerable and retrieval queries whose gold person is in
  the first 20 retrieved candidates before judgment; p95 engine-call latency of `resolve` and
  `compare` on `synthetic-10k`, with the CPU model in the report. Gate: recall@20 ≥ 0.99;
  p95 ≤ 100 ms per engine call. The MCP stdio round-trip budget is `agent-packaging`'s.
- **Retrieval-query rule**: a `resolved` answer on a retrieval query is a violation (gate:
  zero), and its gold set must appear among the candidates. In `phone_location_city`, a person
  linked to the queried city only by `phone_location` matching the city without
  `include_phone_location` is also a violation.
- **Calibration**: equal-mass and equal-width 10-bin ECE, Brier, reliability bins, for
  `resolve` and `compare` populations separately and per evidence stratum.
- **Applicability and minima** (`metrics.APPLICABILITY`):

  | Metric | Applies when the family has | Unit and minimum |
  |---|---|---|
  | resolved-correct, resolved precision | answerable queries | 100 answerable queries |
  | abstention | unanswerable queries | 100 unanswerable queries |
  | retrieval-query violations, recall@20 | retrieval or answerable queries | 100 such queries |
  | wrongful automatic merges | a risk tag | 50 merge opportunities |
  | wrongful attachments | a risk tag | 50 attachment opportunities |
  | ECE | scored items in a validated population | 300 items per population (D5) |

  A metric that does not apply is `not_applicable` and neither passes nor fails. An applicable
  metric below its minimum is `underpowered` and fails the gate. A zero denominator in an
  applicable metric is `null`, never 1.0, and fails. The generator's default size meets every
  applicable minimum, and a test asserts it.

### D5. Calibration (`evaluation/calibration.py`) — synthetic and public data only

Populations are `(verb, stratum)` with verb `resolve` or `compare` and stratum `identifier`,
`name+key_family`, `name+context` (name plus domain, org or stated city) or `name_only`.
People are split into folds **before** pairs are built. Fit on `TRAIN_SEED` plus FEBRL
training folds: temperature scaling and Platt scaling with Platt's target smoothing
(t₊ = (N₊+1)/(N₊+2), t₋ = 1/(N₋+2)); pick the lower person-grouped 5-fold log-loss. A
population is **validated** when `TEST_SEED` has at least 300 scored items in it and both ECEs
of the calibrated value are ≤ 0.05. The map ships as `data/calibration/<model_version>.json`;
a version mismatch disables it. For a validated population, `probability` is the calibrated
value and `calibrated: true`; elsewhere `probability` is `null`, `calibrated: false`, and the
raw posterior is published as `raw_posterior`. The ECE gate also requires that at least 80% of
scored items on `TEST_SEED` fall in validated populations. Queue eligibility stays on the raw
posterior.

### D6. `ucontacts eval` and the stamp

`run [--benchmark synthetic|febrl|all] [--seed] [--size small|default|10k] [--json] [--gate]`
and `generate`. `--gate` runs synthetic `TEST_SEED`, FEBRL and `synthetic-10k` and exits 1
naming each failing metric, family, path and threshold. Every report starts with
`model_version`, `GENERATOR_VERSION`, seeds, world and FEBRL fingerprints, calibration map
fingerprint, package version, git commit with `dirty`, and CPU model. `owner-gold-set-audit`
adds `--benchmark owner` and the `labels`/`audit` subcommands.

## Review history (condensed)

| Finding | Response |
|---|---|
| Codex 17 (gate passes non-resolving or briefly-wrong systems) | D3/D4 commit-time check, three resolve metrics, per-family minima. |
| Codex 18 (labels erase distinctions) | Publish only validated populations, queue unchanged; owner labels moved to `owner-gold-set-audit`. |
| Codex 14, 15 (retrieval gate) | Retrieval families, recall@20 and latency on `synthetic-10k`. |
| Verify 13 (MCP/eval cycle) | D3 drives owner decisions through engine calls. |
| Verify 14 (sample thresholds) | D4 applicability table. |
| agy 21 (latency), agy 26 (Platt, ECE bins, isotonic) | p95 gated; target smoothing, temperature scaling, adaptive ECE; isotonic deferred. |
| Order review: wrong links without a merge event (Codex P1 item 7) | D4 wrongful attachments at commit across sync, import, activation, replay and observe. |
| Order review: gold set bundled (agy) | Split into `owner-gold-set-audit`. |
| Order review: orphaned MCP latency gate (agy) | Owned by `agent-packaging` with a numeric budget. |
| agy 24 (drop 100% coverage) | Rejected: 100% line and branch coverage on new and changed modules. |

## Risks / Trade-offs

- Synthetic success can flatter; FEBRL and the owner sample (`owner-gold-set-audit`) are
  independent checks, and per-family reporting stops a pooled score hiding a failed family.
- Latency thresholds depend on hardware; the report names the CPU.
- Pinning `random.Random` output ties worlds to CPython; the fingerprint test catches drift.
