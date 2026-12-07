# Design: Owner gold set and audit

## Context

`identity-eval-and-calibration` (8a) gates on synthetic and FEBRL data and defines the metrics,
applicability rules and report stamp. `forget-erasure` (2c) writes record tombstones as
the record-key HMAC (`fgt:<hmac>`) and runs a generic `forget_jobs` protocol for stores in
other files: a forget enqueues one job per registered consumer and forget epoch; the consumer
applies it and acknowledges; until it has, reads of that store fail with `ForgetPendingError`
naming 2c's replay command. `person-id-registry` (1a) provides `connect_store`.

## Decisions

### D1. Label store

`UNIVERSAL_CONTACTS_HOME/eval/labels.db`, opened only through 1a's `connect_store`, so it is encrypted
exactly when the store is (row 6, optional). A label is
**immutable** and joins two durable record or observation keys (`source` +
`source_record_id`, claim ID or observation ID), stored as 2c's record-key HMAC so a tombstone
matches a label without reversing either; never person IDs, so merges and splits do not rewrite
it. It freezes decision-time features: model version, raw posterior, level,
`review_eligible`, and evidence-line family/level/weight/suppressed codes. No names, values,
`why` text, reason sentences or notes.

### D2. Harvest

`ucontacts eval labels build` reads the owner's decisions: accept and confirmed merge →
`same`; reject, `not_same` and owner veto → `different`; an **undo is unlabelled** unless the
owner also says `different`. Transitive labels (A=B∧B=C⇒A=C; A=B∧B≠C⇒A≠C) are `derived`;
contradictions are excluded and counted. Re-running adds nothing.

### D3. Audit

`audit sample`: people are drawn first (about 30, with two or more records, recorded inclusion
probabilities), then about 50 pairs stratified over raw-posterior deciles, constructed after
the person split. `audit review` records answers on the owner's terminal as `audit`-origin
labels.

### D4. Report-only owner benchmark

`ucontacts eval run --benchmark owner` opens the vault read-only and `labels.db` through
`connect_store` and prints, never gating and never fitting: 8a's metrics as aggregates,
separately for audit and decision origins; candidate coverage (share of labelled `same` pairs
ever retrieved or queued); entity-centric estimates (Binette et al. 2024, inverse-inclusion
weights, seeded bootstrap). The report adds the label fingerprint to 8a's stamp.

### D5. Forget through `forget_jobs`

`gold` registers the consumer `eval_labels` with 2c's `forget_jobs`. Applying a job, in one
`labels.db` transaction: delete every label with either key among the job's record tombstones,
delete derived labels that depended on them, recompute the label fingerprint, store the
applied forget epoch; then `secure_delete` and `wal_checkpoint(TRUNCATE)`; then acknowledge the
job through 2c. Every open of `labels.db` applies pending jobs before any read; if it cannot,
the read fails with 2c's `ForgetPendingError` and its fix command. Replaying an applied job
deletes nothing. The count-only receipt is 2c's job record; this change adds no receipt table.

## Review history (condensed)

| Finding | Response |
|---|---|
| Codex 18 (labels erase distinctions) | D1 immutable record-pair labels with frozen features; D2 undo unlabelled; D3 person split first. |
| agy 16 (plain `mode=ro`, unencrypted labels) | D1/D4 `connect_store`; encrypted iff the store is (row 6). |
| Verify Codex 4 (labels purge) | D5. |
| Order review: one recovery protocol (Codex), align on `forget_jobs`/`ForgetPendingError` (agy) | D5 replaces `LabelPurgePendingError` and `label_purges`. |
| agy 24 (drop 100% coverage) | Rejected: 100% line and branch coverage on new and changed modules. |

## Risks / Trade-offs

- A small owner sample gives wide intervals; the report prints them and never gates.
- The owner must answer audits; the burden is the open question.
