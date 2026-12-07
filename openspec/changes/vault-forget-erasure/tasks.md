## 1. Preconditions
- [ ] 1.1 Rows 1a, 2a and 2b are archived and synced

## 2. Tombstones and block
- [ ] 2.1 `vault_meta.forget_salt`, `forget_tombstones` (key and record kinds, tenure, `exclusive`), `key_family`; D8 categories and reset tests
- [ ] 2.2 `forget.block` on every ingest path (sync, import, activation, replay, observe); held shared collisions; `ucontacts transfer-key`

## 3. Erase
- [ ] 3.1 `FORGET_PURGERS` registry with a coverage test over every table with a person column; purgers for baseline, 1a and 2b tables
- [ ] 3.2 Erase, scrub, registry `forgotten`, WAL checkpoint; FTS5 `secure-delete`
- [ ] 3.3 Tests: decrypted-copy scan after forget (tables, FTS shadow tables, WAL), transferred number, shared household line, email/`calendar_email` family, forget + rebuild + re-import

## 4. External stores
- [ ] 4.1 `ExternalForgetStore` protocol, `forget_jobs`, keys computed before the erase, job row in the erase transaction, run-on-open and `health` recovery, `ForgetPendingError`, `vault forget-resume`
- [ ] 4.2 Fake external store in `testing/`; fault injection between the two commits

## 5. Owner commands
- [ ] 5.1 CLI-only `unforget`; `vault forget-migrate` with `--dry-run`; `health` pending count

## 6. Prove
- [ ] 6.1 100% line and branch coverage for new and changed code; `uv run ruff check` clean on touched files

## 7. Docs
- [ ] 7.1 README: forget is irreversible for data; name-only boundary; `transfer-key`, `unforget`, `forget-resume`
- [ ] 7.2 AGENTS.md: every new person-scoped table registers a purger; amend invariant 3 (forget scrubs values in `merge_log` and `corrections`)
- [ ] 7.3 `openspec validate --all --strict`
