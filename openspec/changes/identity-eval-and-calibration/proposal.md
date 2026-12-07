# Proposal: Identity Evaluation and Calibration (`identity-eval-and-calibration`)

Roadmap row **8a**. Depends on `location-enrichment` (5) and `agent-identity-api` (7b).

## Prior Art

### Reused
- **The engine as the system under test**: ingest, sync, import, activation, replay,
  `identity_api` (`resolve`, `compare`, `observe` from `agent-identity-api`), engine review
  calls and merge events, through the keyed store of the earlier rows. No dependency on
  `agent-mcp-surface-v1`, which comes later.
- **Bundled data**: `data/firstnames.json`, `data/surnames.json`, `nicknames`, and `anyascii`
  (adopted by `name-folding-and-scorer-v3`).
- **FEBRL 4** (synthetic person records) as shipped by J535D165/recordlinkage (1,067★,
  BSD-3-Clause, last push 2024-02), converted once and pinned by checksum; `recordlinkage`
  only in an optional `eval-febrl` extra.
- **Published formulas, reimplemented**: pairwise P/R/F1; B-cubed (Bagga and Baldwin 1998);
  equal-width and equal-mass ECE; temperature scaling; Platt scaling with Platt's target
  smoothing. [ER notes](../../../docs/research/2026-12-07-entity-resolution-and-standards.md)
  §0 item 9, §4.

### Considered, not adopted (`gh api`, 2026-12-07)
- **OlivierBinette/er-evaluation** (40★, AGPL-3.0, last push 2023-12): AGPL and stale.
- **scikit-learn** (68.5k★, BSD-3-Clause): a large compiled dependency for two
  one- or two-parameter fits.
- **joke2k/faker** (19.5k★, MIT): realistic fake people can resemble real ones, and its
  locale data drifts between releases, breaking byte-identical seeds.
- **Isotonic regression and owner-label maps**: cut from 1.0 by the ROADMAP.

### Built, and why
No benchmark measures person-identity accuracy for agents
([agent-memory notes](../../../docs/research/2026-12-07-agent-memory-systems.md) §14, §16 item 9),
and FEBRL lacks multi-handle records, nicknames, shared family phones, role mailboxes,
bridges, stated versus area-code locations and agent evidence. We build the seeded generator,
a commit-time counter of wrongful merges **and wrongful attachments**, per-family metrics, a
calibration that publishes only validated populations, and `ucontacts eval run|generate`.

## Why

ROADMAP question 2 asks "how confident?" and principle 2 says abstain out loud, but nothing
shows that 0.9 means right nine times in ten, and the 1.0 gate is stated in numbers no command
measures. The gate must catch a system that never resolves, one that merges the wrong people
briefly, one whose pooled score hides a failing family — and one that never merges anyone but
quietly **attaches a record or value to the wrong existing person**, which leaves no merge
event (Codex order review, P1 item 7).

## What Changes

- **Synthetic world generator**: seeded and committed, durable source-record keys as truth, 20
  families (incl. "Bob from Acme", "Bob in Denver" by stated `location`, a city known only by
  `phone_location`, mononyms, family-first, compound-surname, short CJK and cross-script names,
  bridges, recycled and shared values, vetoes and agent observations). Queries are answerable,
  retrieval or unanswerable. Named seeds plus the `synthetic-10k` fixture.
- **Frozen FEBRL regression** against a committed metrics snapshot.
- **Wrongful automatic merges and wrongful attachments counted at commit** against record
  truth, across sync, import, activation, replay and observe, gated at zero overall and per
  risk family with minimum opportunities.
- **Per-family metrics**: resolved-correct rate, resolved precision and abstention, each gated
  separately; pairwise and B-cubed; recall@20 and p95 engine latency on `synthetic-10k`; ECE
  (both binnings), Brier and reliability for `resolve` and `compare` separately; applicability
  and minima per metric; underpowered fails.
- **Calibration** on synthetic and FEBRL data only (temperature or smoothed Platt), publishing
  `probability` only for validated `(verb, stratum)` populations. Queue eligibility stays on the
  raw posterior.
- **`ucontacts eval run|generate`** with `--gate` and a report stamp. The owner gold set and
  `ucontacts eval labels|audit` are `owner-gold-set-audit` (8b).

## Capabilities

### New Capabilities
- `identity-evaluation`.

### Modified Capabilities
- `identity-resolution`: `probability` published only for validated populations.

## Impact

- New `src/universal_contacts/evaluation/` (`benchmark.py`, `febrl.py`, `metrics.py`,
  `calibration.py`, `report.py`); `cli.py` (`eval run`, `eval generate`); `identity_api.py`
  (apply the map per population); `data/calibration/<model_version>.json`;
  `tests/fixtures/eval/febrl4-expected.json`.
- No runtime dependency added. `owner-gold-set-audit`, `agent-mcp-surface-v1` and
  `agent-packaging` depend on this change.

## Out of scope

The owner gold set (`owner-gold-set-audit`); fitting on owner labels, isotonic regression,
active learning or m/u re-estimation (after 1.0); the MCP stdio latency budget
(`agent-packaging`, joint gate).

## Open questions

1. Are recall@20 ≥ 0.99 and p95 ≤ 100 ms per engine call the right budgets?
2. Should FEBRL also be run with corrupted `soc_sec_id` as an account key to exercise key
   typos?

## Review history (condensed)

Earlier rounds (Codex 14, 15, 17, 18, 24; agy 16, 21, 26, 29g; verify 13, 14) are answered in
`design.md`. The 2026-12-07 order review split the owner gold set into `owner-gold-set-audit`
(wired to the generic `forget_jobs` of `vault-forget-erasure`), added wrongful-attachment
counting at commit across sync, import, activation and replay, added the location families
now that `location-enrichment` precedes this row, and moved the MCP stdio latency budget to
`agent-packaging`.
