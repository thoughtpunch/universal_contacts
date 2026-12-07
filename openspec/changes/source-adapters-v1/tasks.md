# Tasks: Source adapters for 1.0

## 1. Decide and pin
- [ ] 1.1 Owner answers the open questions in proposal.md (Google OAuth token handling, msgvault listing route, default trust ranks)
- [ ] 1.2 Pin the msgvault API: the minimum `api_schema_version` and the participant listing route, against msgvault v0.26 docs; record them in design.md §6
- [ ] 1.3 Confirm that `contact-facts-ledger` is archived (Claims, `ContactFields`, survivorship) before task 4 starts

## 2. Contract
- [ ] 2.1 `AdapterManifest`, `AdapterSyncContext`, `SyncResult`, `SourceAdapter`, `WritableSourceAdapter`, `WriteBackPlan`, `WriteBackResult` in `schemas/providers.py` and `providers/base.py`
- [ ] 2.2 Lazy registry with `ProviderUnavailableError` naming the extra; `sync_state` JSON watermark helpers
- [ ] 2.3 Conform `AppleContactsProvider` to the contract (read-only) and map the full `ContactFields` (design.md §8); fixture tests with mocked `CNContact` objects

## 3. Sources
- [ ] 3.1 Files: vCard 2.1/3.0/4.0 including Apple `itemN.X-ABLabel` and `X-ABRELATEDNAMES`; optional CSV and JSON columns; synthetic fixtures only
- [ ] 3.2 CardDAV client: discovery, `sync-collection`, `getetag` + `addressbook-multiget` fallback, token expiry reset, 404 deletions, empty-read guard, per-card parse isolation, `Retry-After`, basic and bearer auth from `SecretStore`
- [ ] 3.3 CardDAV tests: recorded synthetic iCloud, Fastmail, Nextcloud and Google response fixtures with `httpx.MockTransport`; an opt-in `--real-api` integration test against a local Radicale process; an XML entity-expansion refusal test
- [ ] 3.4 msgvault adapter: version gate, profiles → directory cards, participants → signals with candidate names, API key from `SecretStore`; tests with `httpx.MockTransport`; a test that two participants sharing only a name do not combine
- [ ] 3.5 `signals_jsonl.py`: the format, per-line validation with line numbers and no values, preview/`--apply`, held `is_self` lines and `--trust-self`, an idempotent re-push test; the format documented in `docs/signals-jsonl.md`

## 4. Write-back and export
- [ ] 4.1 `write_back_receipts` additive DDL plus migration idempotency test; forget keeps only `_card` markers; reset keeps receipts
- [ ] 4.2 Planner: linked-card diff, `create` only with `--create`, `delete` only for UC-created cards of forgotten people, agent/inferred exclusion with per-target opt-in, unmodelled properties preserved, plan digest token
- [ ] 4.3 Apply: `If-Match`, `If-None-Match: *`, Google `POST` create, 412 → `conflict_remote_changed`, receipts appended, stale token refused
- [ ] 4.4 Sync honours receipts (no laundering); round-trip test where an agent value is written and read back
- [ ] 4.5 msgvault export target (file or CardDAV collection, `UID:urn:uuid:<person_id>`) and the `by-uid` verification step
- [ ] 4.6 CLI: `sources`, `sync carddav`, `writeback plan|apply`, `import --format signals-jsonl`, `export --target msgvault`; all with `--json`

## 5. Prove and document
- [ ] 5.1 A test for every scenario in the three spec deltas
- [ ] 5.2 100% line and branch coverage for the new modules and changed paths (`pytest --cov --cov-branch`); hermetic, with no network outside `--real-api`
- [ ] 5.3 README: supported sources, the post-1.0 list, CardDAV setup per provider (app-specific passwords, Google bearer token), msgvault in both directions, the push format; AGENTS.md: write-back rules and the receipt invariant
- [ ] 5.4 `openspec validate --all --strict`; `uv run ruff check` on touched files; quote the commit measured at
