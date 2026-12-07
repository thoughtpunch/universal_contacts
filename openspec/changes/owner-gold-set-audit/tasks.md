# Tasks

## 0. Preconditions
- [ ] 0.1 `vault-encryption-and-lock`, `vault-forget-erasure` and `identity-eval-and-calibration` archived

## 1. Label store
- [ ] 1.1 `evaluation/gold.py`: `labels.db` through the keyed opener; schema with hashed record keys and frozen features; label fingerprint
- [ ] 1.2 Harvest (undo unlabelled unless `different`); transitive derivation and contradiction exclusion; idempotent re-run

## 2. Audit and report
- [ ] 2.1 Person-first audit sampling with inclusion probabilities; `audit review`
- [ ] 2.2 `--benchmark owner`: 8a's metrics by origin, candidate coverage, entity-centric estimates; never gating; label fingerprint in the stamp

## 3. Forget
- [ ] 3.1 Register the `eval_labels` consumer with `vault-forget-erasure`'s `forget_jobs`; apply in one transaction; acknowledge
- [ ] 3.2 Apply pending jobs on open; `ForgetPendingError` when they cannot be applied

## 4. CLI
- [ ] 4.1 `ucontacts eval labels build`, `ucontacts eval audit sample|review`, `ucontacts eval run --benchmark owner`

## 5. Tests (synthetic only; 100% line and branch coverage of new and changed modules)
- [ ] 5.1 Immutable labels across merge and split; undo unlabelled; transitive and contradiction rules
- [ ] 5.2 Person-first sampling; no-PII scan of `labels.db` and the report
- [ ] 5.3 Forget job deletes direct and derived labels; crash between the vault forget and the job recovered on open; `ForgetPendingError` when recovery fails; replay idempotent
- [ ] 5.4 Owner run read-only and never changes the exit code; never used to fit a map

## 6. Docs
- [ ] 6.1 README "Evaluation": owner audit section
- [ ] 6.2 `openspec validate --all --strict`
