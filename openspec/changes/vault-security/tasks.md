## 1. Decide
- [ ] 1.1 Owner answers the four open questions in proposal.md (key lookup order, `observe` default, family of `export`, reversible hide)

## 2. Encryption at rest
- [ ] 2.1 Spike: install the pinned `sqlcipher3` wheel on the supported CPython matrix; prove FTS5, JSON1, WAL and the backup API work under a key; record the result in design.md
- [ ] 2.2 Write failing tests for `connect_user_store`: new store encrypted, plaintext header refused, wrong/missing key, `:memory:` plain, WAL holds no plaintext marker, `VaultBuildError` without FTS5
- [ ] 2.3 Add `sqlcipher3` and `keyring` dependencies; implement `connect_user_store` and `vault_key` (env, then keychain; raw key; no key in logs or errors); `health --json` reports `key_source`
- [ ] 2.4 `vault init` and `vault key show --yes` (TTY only)

## 3. Migration and backups
- [ ] 3.1 `vault encrypt` (exclusive lock, checkpoint, `sqlcipher_export`, verify counts and integrity, atomic replace, delete WAL/SHM, `--keep-plaintext`, list other plaintext files, idempotent)
- [ ] 3.2 Fault-injection tests: failure at each step leaves the original byte-for-byte unchanged and the next run recovers
- [ ] 3.3 `vault backup [PATH]` with verification; replace every `sqlite3 … .backup` hint (`cli._snapshot_hint`, AGENTS.md, README)

## 4. Write families and tokens
- [ ] 4.1 Family table in `mcp_server.py`; register only enabled families; test that every tool is mapped exactly once
- [ ] 4.2 `agent_tokens` table; `vault token create|list|revoke`; refuse `uct_` values as option values
- [ ] 4.3 `mcp --token-file` and `UNIVERSAL_CONTACTS_AGENT_TOKEN_FILE`: file checks, hash compare, expiry, revocation, `AgentTokenError` before serving
- [ ] 4.4 MCP `forget` and `unforget` tools in the `admin` family

## 5. Audit log
- [ ] 5.1 `audit_log` table with update/delete triggers; one row per MCP write tool and CLI write command, in the write's transaction (own transaction on failure)
- [ ] 5.2 `vault audit --json --since`
- [ ] 5.3 PII test: a scripted session with synthetic data (`alice@example.com`, `+1555-0100`) leaves no value, substring of length ≥ 3, or SHA-256 of a value in `audit_log`

## 6. Forget
- [ ] 6.1 `vault_meta.forget_salt` and `forget_tombstones`; both excluded from `reset_identity_projection`
- [ ] 6.2 `forget_person` purge and scrub over the lineage, in one transaction; `unforget_person` lifts tombstones only
- [ ] 6.3 Tombstone check on every ingest path (`assert_identities`, file import, directory indexing, `add_identifier`, MCP `add_contact`); `dropped_forgotten` count; `is_forgotten_identifier` reads tombstones
- [ ] 6.4 Convert existing reversible tombstones on open; `vault forget-migrate --dry-run`
- [ ] 6.5 Test: forget, rebuild, re-import the same source → no person holds a forgotten identifier

## 7. Untrusted content and transport
- [ ] 7.1 `content_notice` on every tool result with contact text; same sentence in server `instructions`
- [ ] 7.2 `review.error_payload` uses fixed templates and IDs only; test with an instruction-like synthetic name
- [ ] 7.3 Test that `mcp` opens no listening socket in any mode

## 8. Prove
- [ ] 8.1 100% line and branch coverage for new and changed code (`uv run pytest --cov --cov-branch`); `uv run ruff check` clean on touched files
- [ ] 8.2 Hermetic tests only: keychain mocked at the `keyring` boundary, plus one `--real-data`-style opt-in test that writes and deletes a throwaway keychain item
- [ ] 8.3 Owner runs `vault backup` of the plaintext store, then `vault encrypt` on the real store; aggregates only (table row counts before and after) are reported

## 9. Docs
- [ ] 9.1 README: encryption, key custody and loss, `vault` commands, token setup for Hermes, OpenClaw and Claude Code
- [ ] 9.2 AGENTS.md: "Real data lives outside the repo" updated (store is encrypted; backup command); invariant for families, audit log and forget
- [ ] 9.3 Threat model section: what encryption, tokens and the audit log do and do not protect against (a local attacker with the key; old backups)
- [ ] 9.4 `openspec validate vault-security --strict` and `openspec validate --all --strict`
