# Proposal: Agent permissions and receipts (`agent-permissions-and-receipts`, roadmap row 2b)

## Prior Art

Research: [msgvault/Hermes/OpenClaw](../../../docs/research/2026-12-07-msgvault-hermes-openclaw.md)
§1.3, §1.5, §3.3, §5.3.

**Reused as ideas:** msgvault's write families hidden until enabled, agent tokens stored as SHA-256
and shown once, review tokens bound to an evidence snapshot, idempotency keys, and "a model's tool
arguments do not count as human approval"; MCP annotations are hints only, so the server enforces;
an audit log without values. **Reused code:** stdlib `hmac`, `hashlib`, `secrets`; the official
MCP SDK's registration.

**Built here:** the authorization matrix, decision tokens, operation receipts and the audit log,
because each binds to our own registry (row 1a) and schema. No policy engine (OPA, Casbin) is
worth a dependency for a five-family, two-surface table.

## Why

- Any MCP client gets every write tool unless `--read-only`, and an agent can supply both a
  confirmation token and the "approval" for a merge.
- Nothing records which agent wrote what; retries share one global idempotency key space
  (`correction_idempotency_keys`).
- No later row has one place to take its preview TTL, error codes or receipts from.

## What Changes

- **One authorization matrix** (family × surface → `none` | `preview` | `commit`). Its MCP rows
  cover only MCP tools that exist when this lands: the seven baseline read tools (`get_status`,
  `search_people`, `get_person`, `whois`, `list_identifiers`, `list_candidates`,
  `explain_match`). Every other baseline MCP tool leaves MCP; its operation stays on the CLI.
  Rows 7b and 9a add their tools' rows.
- **A separate CLI-only policy table** (set owner, import, export, rebuild, `vault.*`,
  `transfer-key`, `unforget`, `push.*`, …), outside the MCP-catalogue parity test.
- **Scoped agent tokens**, hashed, shown once, re-checked on every call; `--allow-<family>` and
  `--delegate-<family>` flags.
- **Decision tokens**: `pending_decisions`, one TTL (24 hours), requester and committer bound
  separately, committed by the owner with **`ucontacts decide <token> [--yes]`**.
- **One error table** (`vault.errors`), **one receipt table** (`operation_receipts`, keyed by
  vault, principal, operation and key), **append-only audit log** with no personal data.
- **No contact text in error messages; no network listener.**

## Capabilities

- **New `permissions`** (formerly planned as `vault-security`): matrix, CLI-only table, tokens, decisions, errors, receipts,
  audit.
- **Modified `universal-schema`**: `correction_idempotency_keys` migrates into receipts.
- **Modified `mcp-server`**: tools are registered from the matrix.

## Impact

`mcp_server.py` (registration from the matrix), `cli.py` (`decide`, `vault token`, `vault
audit`), `review.py` (error payloads), new `vault/policy.py`, `vault/decisions.py`,
`vault/errors.py`, `vault/receipts.py`, `vault/audit.py`. Depends on rows 1a, 2a. No new
dependency. Platform: POSIX (macOS and Linux). MCP clients that used baseline write tools must use
the CLI until rows 7b/9a ship the 1.0 tools.

## Out of scope

- Forget (`forget-erasure`, 2c); 1.0 MCP tool names, schemas and guide text
  (`agent-mcp-surface-v1`, 9a); review-token evidence binding (`agent-identity-api`, 7b).
- HTTP transport, OAuth, any listener; gating the CLI and in-process API (both act as owner).

## Open questions for the owner

1. Delegation flags exist for `review` and `merge` only (admin and forget never). Default none?
2. Operation receipts are kept 30 days, then deleted. Long enough?
