# Proposal: Identity Evaluation and Calibration (`identity-eval-and-calibration`)

## Prior Art

### Reused
- **The engine as the system under test**: ingest, `identity_api` (`resolve`, `compare`,
  `observe` from `agent-identity-api`), engine review calls, merge events, and
  `connect_user_store` plus the forget cascade (`vault-security`). No dependency on
  `agent-mcp-surface-v1`, which lands after this change.
- **Bundled data**: `data/firstnames.json`, `data/surnames.json`, `nicknames`, and the
  `anyascii` transliteration `agent-identity-api` adopts.
- **FEBRL 4** (synthetic person records) as shipped by J535D165/recordlinkage (1,067★,
  BSD-3-Clause, last push 2024-02), converted once and pinned by checksum; `recordlinkage`
  only in an optional `eval-febrl` extra.
- **Published formulas, reimplemented**: pairwise P/R/F1; B-cubed (Bagga and Baldwin 1998);
  entity-centric estimates (Binette, Steorts et al. 2024, arXiv 2404.05622); equal-width and
  equal-mass ECE; temperature scaling; Platt scaling with Platt's target smoothing.
  [ER notes](../../../docs/research/2026-12-07-entity-resolution-and-standards.md) §0 item 9, §4.
- **Gold-set recipe** (same notes §4.3), amended: immutable record-pair labels, undo
  unlabelled, person split before sampling.

### Considered, not adopted (`gh api`, 2026-12-07)
- **OlivierBinette/er-evaluation** (40★, AGPL-3.0, last push 2023-12): AGPL and stale; the
  formulas are short.
- **scikit-learn** (68.5k★, BSD-3-Clause): a large compiled dependency for two
  one- or two-parameter fits.
- **joke2k/faker** (19.5k★, MIT): realistic fake people can resemble real ones, and its
  locale data drifts between releases, breaking byte-identical seeds.
- **Isotonic regression and owner-label maps**: cut from 1.0 by the ROADMAP.

### Built, and why
No benchmark measures person-identity accuracy for agents
([agent-memory notes](../../../docs/research/2026-12-07-agent-memory-systems.md) §14, §16 item 9),
and FEBRL lacks multi-handle records, nicknames, shared family phones, role mailboxes,
bridges and agent evidence. We build the seeded generator, a commit-time wrongful-merge
counter, per-family metrics, a calibration that publishes only validated populations, a
report-only owner gold set, and `ucontacts eval`.

## Why

ROADMAP question 2 asks "how confident?" and principle 2 says abstain out loud, but nothing
shows that 0.9 means right nine times in ten, and the 1.0 gate is stated in numbers no command
measures. The librarian role has to prove accuracy at a named commit. The gate must catch a
system that never resolves, one that merges the wrong people briefly, and one whose pooled score
hides a failing family.

## What Changes

- **Synthetic world generator**: seeded and committed, with durable source-record keys as
  truth and 19 families, including "Bob from Acme", mononyms, family-first, compound-surname,
  short CJK and cross-script names, bridges, recycled and shared values, vetoes and agent observations. Queries are
  answerable, retrieval or unanswerable. Named seeds plus the `synthetic-10k` fixture.
- **Frozen FEBRL regression** against a committed metrics snapshot.
- **Wrongful automatic merges counted at commit** against record truth, gated at zero
  overall and per risk family with minimum opportunities.
- **Per-family metrics**: resolved-correct rate, resolved precision and abstention, each gated
  separately; pairwise and B-cubed; recall@20 and p95 latency on `synthetic-10k`; ECE (both
  binnings), Brier and reliability for `resolve` and `compare` separately; each metric applies
  only to families that generate its unit, with its own minimum; underpowered fails. MCP
  latency moves to the ROADMAP joint gate.
- **Calibration** on synthetic and FEBRL data only (temperature or smoothed Platt). It
  publishes `probability` only for validated `(verb, stratum)` populations (`null`
  elsewhere).
  Queue eligibility stays on the raw posterior.
- **Owner gold set**, encrypted and report-only: immutable record-pair labels with
  decision-time features, undo unlabelled, people sampled before pairs, aggregates and
  candidate coverage only; the label store's side of the forget purge.
- **`ucontacts eval`** (`run`, `generate`, `labels build`, `audit sample`, `audit review`) with
  `--gate` and a report stamp (model, generator, seeds, fingerprints, commit, CPU).

## Capabilities

### New Capabilities
- `identity-evaluation`.

### Modified Capabilities
- `identity-resolution`: `probability` published only for validated populations.

## Impact

- New `src/universal_contacts/evaluation/` (`benchmark.py`, `febrl.py`, `metrics.py`,
  `calibration.py`, `gold.py`, `report.py`); `cli.py` (`eval`); `identity_api.py` (apply the
  map per population); `data/calibration/<model_version>.json`;
  `tests/fixtures/eval/febrl4-expected.json`.
- No runtime dependency added. Depends on `agent-identity-api` and `vault-security`;
  `agent-mcp-surface-v1` depends on this change.

## Out of scope

Fitting on owner labels, isotonic regression, active learning or m/u re-estimation (after
1.0); gating on the owner sample.

## Open questions

1. Are recall@20 ≥ 0.99 and p95 ≤ 100 ms per engine call the right budgets?
2. Is a quarterly audit of about 30 people and 50 pairs an acceptable owner burden?
3. Should FEBRL also be run with corrupted `soc_sec_id` as an account key to exercise key
   typos?
