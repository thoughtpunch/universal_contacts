## 1. Preconditions
- [ ] 1.1 `stable-person-ids` is archived (registry, `person_records`, feed); this change lands #2, before `contact-facts-ledger`, which then registers its `claims` purger and uses `vault.receipts`; owner answers the open questions in proposal.md
- [ ] 1.2 Spike: pinned `sqlcipher3` wheel on the supported CPython matrix (macOS, Linux); confirm FTS5 with `secure-delete`, JSON1, WAL, backup API and `sqlcipher_export`; record versions in design.md

## 2. Backend and encryption
- [ ] 2.1 `DBConnection`, `DB_ERROR` tuples; migrate every vault annotation and `except sqlite3.*`; AST gate test
- [ ] 2.2 `connect_user_store` (lock, header check, key, pragmas, `read_only`, build check) with failing tests first; route the labels store, staging and backups through it
- [ ] 2.3 Key custody: key file with permission checks, refusal of `UNIVERSAL_CONTACTS_DB_KEY` / `UNIVERSAL_CONTACTS_AGENT_TOKEN`, keychain via `keyring`, `vault init`, `vault key show`; keychain mocked at the `keyring` boundary plus one opt-in real-keychain test
- [ ] 2.4 Encrypted test mode (`UC_TEST_ENCRYPTED=1`) as a required CI job

## 3. Lock, migration, backups
- [ ] 3.1 Maintenance lock in every opener; `VaultBusyError`, `VaultMaintenanceError`
- [ ] 3.2 `vault encrypt` (checkpoint, staged export, verify, journal, durable rename, recovery); fault injection at every step; test with a live reader holding the store
- [ ] 3.3 `vault backup`; replace every `sqlite3 … .backup` hint (`cli._snapshot_hint`, AGENTS.md, README)

## 4. Authorization
- [ ] 4.1 Matrix module consulted by MCP registration and by every write path; policy version constant; test that matrix rows equal the MCP catalogue families (no rows for CLI-only operations)
- [ ] 4.2 `--allow-*` × token intersection, `AgentTokenRequiredError`, `--delegate-review` / `--delegate-merge`, `decided_by`
- [ ] 4.3 `DECISION_TTL` (24 hours) as the only preview expiry; decision-token binding with `requested_by` separate from `decided_by`; the six-step commit order (with `agent-identity-api`'s `decide`)
- [ ] 4.3a `vault.errors` code table (D5b) imported by every other change; test that no other module defines these codes
- [ ] 4.4 `agent_tokens`, `vault token create|list|revoke`, token file, per-call re-check
- [ ] 4.5 `operation_receipts` as the one receipt table via `vault.receipts` (with `requested_by`): authority → receipt → freshness order, `idempotency_key_reused`, scoping, 30-day expiry, migration from `correction_idempotency_keys` with `principal = 'owner'` and `NULL` digest

## 5. Audit
- [ ] 5.1 `audit_log` with triggers; rows for previews that mint tokens and for commits; `vault audit`
- [ ] 5.2 PII test with synthetic data (`alice@example.com`, `+1555-0100`)

## 6. Forget
- [ ] 6.1 `vault_meta`, `forget_salt`, `forget_tombstones` (key and record kinds, tenure, `exclusive`), `key_family`
- [ ] 6.2 Block function on every ingest path; held shared collisions; `ucontacts transfer-key`
- [ ] 6.3 `FORGET_PURGERS` registry with a coverage test over every table with a person column; erase, scrub, WAL checkpoint; FTS5 `secure-delete`
- [ ] 6.4 Tests: decrypted-copy scan after forget (tables, FTS shadow tables, WAL), transferred number, shared household line, email/`calendar_email` family, forget + rebuild + re-import
- [ ] 6.4a `forget_jobs` for the labels store: HMACs computed before the erase, job row in the erase transaction, labels purge + derived-label recompute, run-on-open recovery, `ForgetPendingError`, `vault forget-resume`; fault injection between the two commits
- [ ] 6.5 CLI-only `unforget`; `vault forget-migrate` with `--dry-run`; `health` pending count

## 7. Errors and transport
- [ ] 7.1 `review.error_payload` from fixed templates; test with an instruction-like synthetic name
- [ ] 7.2 Test that `mcp` opens no listening socket
- [ ] 7.3 D9a `TABLE_CATEGORIES` entries, `created_at`/`updated_at` and reset tests for all six new tables

## 8. Prove
- [ ] 8.1 100% line and branch coverage for new and changed code; `uv run ruff check` clean on touched files
- [ ] 8.2 Owner runs `vault backup` then `vault encrypt` on the real store; only table row counts before and after are reported

## 9. Docs
- [ ] 9.1 README: encryption, key file vs keychain, key loss, `vault` commands, tokens, allow/delegate flags, `decide`
- [ ] 9.2 AGENTS.md: the store is encrypted; backup command; invariants for the matrix, audit log and forget (amend invariant 3: forget scrubs values in `merge_log` and `corrections`)
- [ ] 9.3 Threat model: what encryption, tokens and the audit log do not protect against (a local attacker with the key, old backups, downstream copies)
- [ ] 9.4 `openspec validate --all --strict`
