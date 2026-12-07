## 0. Preconditions

- [ ] 0.1 Confirm `add-read-only-mcp` is archived and `openspec/specs/mcp-server/spec.md` exists (this delta MODIFIES and REMOVES requirements in it; archive refuses otherwise)
- [ ] 0.2 Confirm `agent-identity-api`, `contact-facts-ledger`, `stable-person-ids` and `vault-security` engine verbs are on `main`; list the exact function names this change calls

## 1. SDK v2

- [ ] 1.1 Spike: on `mcp==2.3.*`, confirm the `MCPServer` names for tool annotations, `outputSchema`/`structuredContent`, `resource_link`, resource templates, server `instructions`, form elicitation and MRTR via `Resolve`; record findings in `design.md` D8
- [ ] 1.2 Pin `mcp>=2.3,<3` in `pyproject.toml`; refresh `uv.lock`
- [ ] 1.3 Port the server skeleton to `MCPServer` with stdio transport; test that a 2025-06-18 client and a 2026-07-28 client both get the same `contacts_status`

## 2. Contract module

- [ ] 2.1 Add `mcp_contract.py`: per-tool functions shared by MCP and CLI, result envelopes, `content_warning`, concise/detailed row builders
- [ ] 2.2 Opaque HMAC-signed cursors bound to tool and filter; tests for walk-to-end, cross-tool reuse, tampering and `invalid_cursor`
- [ ] 2.3 Budget guard (12,000 characters, `best` never dropped, 48,000 cap on detailed `contacts_get`); tests for truncation, `has_more`, `next_cursor`, `user_action`
- [ ] 2.4 Error mapping table from engine codes to the fourteen MCP codes; a test that enumerates every engine error code and fails on an unmapped one; tests for `ambiguous` candidates (≤5), forgotten-equals-unknown, the 4,000-character cap, `operation_may_have_completed`
- [ ] 2.5 Output schemas (2020-12, `$schema` declared) for all fifteen tools; a test validating every success result and the text mirror

## 3. Tools

- [ ] 3.1 Read tools: `contacts_status`, `contacts_resolve`, `contacts_get`, `contacts_compare`, `contacts_history`, `contacts_changes`, `contacts_review`, `contacts_export`, `contacts_guide`, with unit tests per branch (found, abstained, ambiguous, redirected, forgotten, empty page, last page)
- [ ] 3.2 Observe tools: `contacts_observe` (hard-identifier link, no link, new person, idempotent replay) and `contacts_update` (preview, commit, `stale_review`, `revision_conflict`, replay, retract, supersede)
- [ ] 3.3 Review/merge/admin tools: `contacts_decide`, `contacts_merge`, `contacts_unmerge` (undo and split), `contacts_forget`, each with preview-writes-nothing, commit, stale, expired, invalid token, replay, vetoed/blocked
- [ ] 3.4 Elicitation/MRTR layer: tests with an elicitation-capable in-memory client (accept, decline), a 2026-07-28 MRTR client (accept, decline) and a client with neither (token alone)
- [ ] 3.5 Explicit annotations for all fifteen tools; a test asserting all four hints per tool
- [ ] 3.6 Resources: person JSON, person vCard, export (1-hour expiry), guide; tests for redirect, forget, expiry, and that `contacts_export` returns a `resource_link` with no inline records
- [ ] 3.7 Server `instructions` (three questions, IDs, untrusted content, confirmation rule, guide pointer)

## 4. Families and flags

- [ ] 4.1 `ucontacts mcp` flags `--read-only`, `--allow-review`, `--allow-merge`, `--allow-admin`; usage error on `--read-only` with any `--allow-*`
- [ ] 4.2 Intersect families with the `vault-security` token scopes; tests that `tools/list` equals the callable set in every flag/scope combination
- [ ] 4.3 Remove all pre-1.0 tools and aliases; a test that none of the 27 old names is listed or callable

## 5. Budgets and catalogue tests

- [ ] 5.1 Synthetic 5,000-person vault fixture with maximum-length fields (generated, `example.com`, `+1555-01xx`)
- [ ] 5.2 Test: every tool's default response ≤12,000 characters on that vault
- [ ] 5.3 Test: default `tools/list` ≤20,000 bytes; report the all-families size in the test output
- [ ] 5.4 Test: `instructions` ≤2,000 characters; tool names match `^[a-z0-9_]{1,30}$`; composite Claude plugin names ≤64; deterministic order

## 6. CLI parity

- [ ] 6.1 Add or reshape `status`, `resolve`, `show`, `compare`, `history`, `changes`, `review`, `export`, `guide`, `observe`, `update`, `decide`, `merge`, `unmerge`, `forget` so `--json` calls the shared contract functions; keep human output
- [ ] 6.2 Stable exit codes (2, 3, 4, 5, 6, 1) and JSON error objects on stdout
- [ ] 6.3 `ucontacts schema --json`
- [ ] 6.4 Parity test: each tool via in-memory client vs its CLI via `CliRunner` on the same vault; equal payloads (export differs only by `path`); also for one error per code

## 7. Coverage and docs

- [ ] 7.1 100% line and branch coverage for `mcp_server.py`, `mcp_contract.py` and the new CLI verbs (`uv run pytest --cov --cov-branch --cov-fail-under=100`)
- [ ] 7.2 README MCP section: the fifteen tools by question, families and flags, budgets, confirmation, error codes, the old→new table
- [ ] 7.3 AGENTS.md layout entry for `mcp_contract.py`; release notes with the breaking change
- [ ] 7.4 `openspec validate agent-mcp-surface-v1 --strict` passes
