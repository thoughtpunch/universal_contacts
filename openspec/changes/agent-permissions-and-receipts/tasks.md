## 1. Preconditions
- [ ] 1.1 Row 1a (`person-id-registry`) is archived and synced; owner answers the open questions in proposal.md

## 2. Policy
- [ ] 2.1 Failing tests: registered MCP tools equal `MCP_MATRIX` keys; no `CLI_ONLY` prefix is an MCP tool; default server lists exactly the seven read tools
- [ ] 2.2 `vault.policy` (`MCP_MATRIX`, `CLI_ONLY` incl. `push.*`, policy version); `create_server` registers from the matrix; withdraw baseline write tools from MCP
- [ ] 2.3 `--allow-*` × token intersection, `AgentTokenRequiredError`, `--delegate-review` / `--delegate-merge`, `never_delegable`, `--read-only` conflicts

## 3. Tokens
- [ ] 3.1 `agent_tokens`, `vault token create|list|revoke`, token file under the private-file rule (`vault.private_file.check`, tested here), `uct_` option and env refusal, per-call re-check

## 4. Decisions
- [ ] 4.1 `vault_meta.decision_key`; `pending_decisions`; `vault.decisions.preview`; `DECISION_TTL` as the only preview expiry
- [ ] 4.2 `EXECUTORS` for `merge`, `unmerge`, `split`, `review.accept`, `review.reject`; the six-step commit order with `requested_by` and `decided_by`
- [ ] 4.3 `ucontacts decide <token> [--yes]` (fixed-template summary, TTY confirmation, non-TTY refusal); tests minting previews as a real token principal, revoked-requester refusal, revision change, expiry
- [ ] 4.4 `vault.errors` code table; test that no other module defines these codes

## 5. Receipts and audit
- [ ] 5.1 `operation_receipts` via `vault.receipts`: authority → receipt → freshness order, `idempotency_key_reused`, scoping, 30-day expiry, migration from `correction_idempotency_keys` with `principal = 'owner'` and `NULL` digest
- [ ] 5.2 `audit_log` with triggers; rows for previews that mint tokens and for commits; `vault audit`
- [ ] 5.3 PII test with synthetic data (`alice@example.com`, `+1555-0100`)

## 6. Errors and transport
- [ ] 6.1 `review.error_payload` from fixed templates; test with an instruction-like synthetic name
- [ ] 6.2 Test that `mcp` opens no listening socket
- [ ] 6.3 D10 categories, `created_at`/`updated_at` and reset tests for the four new tables

## 7. Prove
- [ ] 7.1 100% line and branch coverage for new and changed code; `uv run ruff check` clean on touched files

## 8. Docs
- [ ] 8.1 README: tokens, allow/delegate flags, `decide`, MCP tools now read-only until 1.0 tools ship
- [ ] 8.2 AGENTS.md invariants: one matrix, one TTL, one error table, one receipt table, append-only audit log
- [ ] 8.3 Threat model addendum: what tokens and the audit log do not protect against
- [ ] 8.4 `openspec validate --all --strict`
