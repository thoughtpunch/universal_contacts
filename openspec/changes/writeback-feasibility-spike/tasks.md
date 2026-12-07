# Tasks: Prove Apple Contacts writeback before promising it

## 1. Harness
- [ ] 1.1 `tools/writeback_probe/` with `probe init`, `probe run`, `probe report`; guard checks from design D1 with a hermetic unit test for each refusal (fake store, no PyObjC)
- [ ] 1.2 Synthetic seeding per container (`example.com`, `+1555-01xx`, probe note marker)
- [ ] 1.3 Trial runner for the matrix in design D2; foreign-edit helpers for `local_process` and a manual-step prompt for `remote_device`

## 2. Run
- [ ] 2.1 Set up a throwaway macOS user with test iCloud and Google accounts (never the owner's) and a second device on the same accounts
- [ ] 2.2 Run every cell on the target macOS major; record unreadable keys, identity mapping and sync timings

## 3. Record and decide
- [ ] 3.1 `src/universal_contacts/data/writeback_feasibility.json` (schema v1, no contact data) and `docs/decisions/writeback-feasibility.md` with the per-cell evidence
- [ ] 3.2 Schema test: the JSON validates, every cell has a verdict, unknown cells read as `not_proven`
- [ ] 3.3 Hand the D5 release-gate wording and the verdict to the roadmap coordinator; note in W1/W2 tasks which container types are `automated` and which are `owner_operated`
- [ ] 3.4 100% line and branch coverage on the harness's pure parts (guards, verdict rule, report); `openspec validate --all --strict`; quote the commit measured at
