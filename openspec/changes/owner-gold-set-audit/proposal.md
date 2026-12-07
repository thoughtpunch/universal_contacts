# Proposal: Owner gold set and audit (`owner-gold-set-audit`)

Roadmap row **8b**. Depends on `person-id-registry` (1a), `forget-erasure` (2c)
and `identity-eval-and-calibration` (8a). Can run in parallel with `agent-mcp-surface-v1`.

## Prior Art

### Reused
- **`identity-eval-and-calibration`**: metrics, applicability rules, report stamp and
  `ucontacts eval run`; this change adds the owner benchmark to them.
- **`person-id-registry`**: `connect_store`, so `labels.db` is encrypted exactly when the store
  is (the optional `store-encryption`, row 6, converts it with the rest of the home).
- **`forget-erasure`**: record tombstones (`fgt:<hmac>` record-key HMAC) and the generic
  `forget_jobs` protocol for stores in other files, with its `ForgetPendingError`; labels plug
  in as one consumer.
- **Entity-centric estimates** (Binette, Steorts et al. 2024, arXiv 2404.05622) and the
  gold-set recipe ([ER notes](../../../docs/research/2026-12-07-entity-resolution-and-standards.md)
  §4.3), amended: immutable record-pair labels, undo unlabelled, person split before sampling.

### Considered, not adopted
- **OlivierBinette/er-evaluation** (40★, AGPL-3.0): AGPL and stale; the estimators are short.
- **Fitting calibration on owner labels**: cut from 1.0 by the ROADMAP.

### Built, and why
No tool keeps an owner's identity decisions as immutable, forgettable, value-free labels and
reports accuracy from them without leaking a name. We build the label store, harvest, sampler,
report and the `forget_jobs` consumer.

## Why

The ROADMAP gate reports the same accuracy metrics on the owner's own audited sample,
aggregates only, never gating. Synthetic and FEBRL results can flatter; the owner sample is the
independent check. The labels are personal data, so forget must reach them through the same
recovery protocol as every other external store.

## What Changes

- **Encrypted `labels.db`** under `UNIVERSAL_CONTACTS_HOME/eval/`, opened through the keyed
  opener: immutable labels between hashed durable record or observation keys with frozen
  decision-time features; no names, values, reason text or notes.
- **Harvest** (`ucontacts eval labels build`): accepts → `same`, rejections and vetoes →
  `different`, undo unlabelled unless the owner also said `different`; transitive derivation,
  contradictions excluded.
- **Audit** (`ucontacts eval audit sample|review`): people drawn first with inclusion
  probabilities, then pairs stratified over raw-posterior deciles.
- **Report-only** owner benchmark (`ucontacts eval run --benchmark owner`): 8a's metrics by
  origin, candidate coverage, entity-centric estimates; never changes the exit code.
- **Forget**: `labels.db` is a consumer of `forget-erasure`'s `forget_jobs`.

## Capabilities

### Modified Capabilities
- `identity-evaluation` (created by `identity-eval-and-calibration`): owner gold set.

## Impact

- New `evaluation/gold.py`; `cli.py` (`eval labels build`, `eval audit sample|review`,
  `--benchmark owner`); `labels.db` under the vault home.
- No runtime dependency added.

## Out of scope

Fitting a calibration map on owner labels; gating on the owner sample; the forget cascade
and `forget_jobs` protocol themselves (`forget-erasure`).

## Open questions

1. Is a quarterly audit of about 30 people and 50 pairs an acceptable owner burden?

## Review history (condensed)

Split out of `identity-eval-and-calibration` on 2026-12-07 after the Codex and agy order
review (agy: "the evaluation change mixes gating calibration with report-only encrypted `labels.db`"; "align the gold set
on `forget-erasure`'s `forget_jobs`/`ForgetPendingError`"; Codex: "one recovery protocol for evaluation
labels"). Earlier rounds carried over: Codex 18 (immutable record-pair labels, undo
unlabelled, person split first), agy 16 (encrypted labels), verify Codex 4 (labels purge).
The label-specific `LabelPurgePendingError` and `label_purges` receipt are replaced by row 2c's
generic protocol.
