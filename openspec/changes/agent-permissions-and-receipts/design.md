# Design: Agent permissions and receipts

## Context

`mcp_server.create_server` registers 24 tools: seven read tools, then — unless `read_only` — every
write tool, each taking a `confirmation_token` the agent itself can supply.
`correction_idempotency_keys` keys on a global `idempotency_key`. After row 1a there is a
registry with `contact_revision`, the one store connection `connect_store` with its maintenance
lock, and `vault_meta`. Nothing here depends on encryption, which is the optional row 6. This
change's capability is `permissions`; the former `vault-security` capability name is not used.
The `vault` CLI group, the `vault.*` Python package and `vault_meta` keep their names: they name
the product's store, not encryption.

## Decisions

### D1. Principals and the MCP matrix

Principals: `owner` (CLI and in-process API), `token:<token_id>` (MCP with an agent token),
`mcp-anonymous` (MCP without a token). `vault.policy.MCP_MATRIX` maps each **registered MCP tool**
to one family; a tool not in it is not registered, and a test fails if the registered tools and
the matrix keys differ.

| Family | CLI | MCP default | `--allow-<family>` + token granting it | plus `--delegate-<family>` |
|---|---|---|---|---|
| `read` | commit | commit | commit | — |
| `observe` | commit | commit (agent claims) | commit | — |
| `review` | commit | none | preview | commit, `agent_delegated` |
| `merge` | commit | none | preview | commit, `agent_delegated` |
| `admin` | commit | none | preview | never |

Rows at this change: `get_status`, `search_people`, `get_person`, `whois`, `list_identifiers`,
`list_candidates`, `explain_match` → `read`. No `observe`, `review`, `merge` or `admin` tool exists
yet; their flags parse and grant nothing to register. `agent-identity-api` (7b) and
`agent-mcp-surface-v1` (9a) add rows with their tools.

### D2. CLI-only policy table

`vault.policy.CLI_ONLY` lists owner operations that are never MCP tools, by command prefix:
`set-owner`, `import`, `export`, `rebuild`, `vault.*`, `transfer-key`, `unforget`, `push.*`, plus
the baseline write operations withdrawn from MCP here (merge, undo, split, accept/reject
candidate, add/remove identifier, rename, add contact, assert fact). Later rows add their own
(`promote`, `migrate origin` in 3a). A prefix in `CLI_ONLY` can never be a key of `MCP_MATRIX`
(test), and the MCP-catalogue parity test reads only `MCP_MATRIX`.

### D3. Flags and token checks

`--allow-*` is the ceiling and a token must also grant the family; an `--allow-*` flag without a
token refuses to start (`agent_token_required`). `--read-only` disables `observe` and is a usage
error with any `--allow-*`/`--delegate-*`. Every MCP call re-reads its token row: revoked or
expired → `agent_token_revoked` / `agent_token_expired`, no effect; `read` keeps serving.

### D4. Agent tokens

`agent_tokens(token_id PK, name UNIQUE, secret_sha256, families_json, created_at, expires_at,
revoked_at, last_used_at, updated_at)`; the principal is `token:<token_id>`, so a reused name is a
different principal. `ucontacts vault token create --name N --family F… [--expires 30d]` prints
`uct_` + 43 base64url chars once. `mcp --token-file PATH` (or
`UNIVERSAL_CONTACTS_AGENT_TOKEN_FILE`) reads it under the **private-file rule** owned here (`vault.private_file.check`: a regular file
owned by the user with no group or other permission bits; row 6 reuses it for its key file). An
option value starting with `uct_`, or `UNIVERSAL_CONTACTS_AGENT_TOKEN` set in the environment, is
refused naming the file variable. SHA-256 without salt suffices for a 256-bit secret; comparison
uses `hmac.compare_digest`.

### D5. Decision tokens and `ucontacts decide`

```
pending_decisions(decision_id PK, operation, family, payload_json, payload_digest, requested_by,
                  revisions_json, policy_version, expires_at, consumed_at, decided_by,
                  created_at, updated_at)
```

`vault.decisions.preview(conn, principal, operation, payload)` checks the matrix allows the
principal at least `preview`, stores a row, and returns `ucd_` + base64url(`decision_id` ‖
HMAC-SHA256 under `vault_meta.decision_key`). `DECISION_TTL = 24 hours` is the only preview
expiry; later rows take it from here (7b's evidence-bound review token adds no time expiry; its
staleness is the revision check). The row binds vault, `requested_by`, operation, payload digest,
the `contact_revision` of every person involved, policy version and `expires_at`.

`vault.decisions.EXECUTORS` maps an operation to the engine call that commits it. This change
registers `merge`, `unmerge`, `split`, `review.accept`, `review.reject`; later rows add theirs.
Tests mint previews as a real `token:<id>` principal through the engine API, so nothing here
depends on a future MCP tool.

`ucontacts decide <token> [--yes]` is the owner's commit: it prints the operation, the involved
`person_id`s and counts from fixed templates, asks for confirmation on a TTY unless `--yes`
(refuses on a non-TTY without `--yes`), then commits as `decided_by = owner`. A delegated MCP
commit calls the same function with `decided_by = agent_delegated`. Commit order:

1. the committer's authority under the matrix;
2. the requester's agent token is still valid (a revoked token's previews die with it);
3. a matching receipt (D7) → replay;
4. token signature, then known and unconsumed;
5. expiry;
6. payload digest, revisions and policy version.

`decide` is the only top-level `decide` verb; review queue decisions are `ucontacts review
decide` (7b) and ledger migration decisions `ucontacts migrate origin` (3a). Consumed and expired
rows are pruned 30 days after expiry.

### D6. Error mapping (owned here; other rows import `vault.errors`)

| Condition | `code` | Class |
|---|---|---|
| `--allow-*` without a token | `agent_token_required` | `AgentTokenRequiredError` |
| token file fails permission check, unknown secret, raw-token variable set | `agent_token_invalid` | `AgentTokenError` |
| token revoked / expired | `agent_token_revoked` / `agent_token_expired` | `AgentTokenError` |
| `--delegate-admin` or any forget delegation | `never_delegable` | usage error |
| a principal commits what the matrix lets it only preview | `owner_decision_required` | `AuthorizationError` |
| decision token malformed or bad signature | `decision_invalid` | `DecisionTokenError` |
| decision token unknown or already consumed | `decision_unknown` | `DecisionTokenError` |
| decision token past `DECISION_TTL` | `decision_expired` | `DecisionTokenError` |
| a bound revision, payload or policy version changed | `stale_review` | `StaleDecisionError` |
| direct write with a stale `expected_revision` | `revision_conflict` | `RevisionConflictError` |
| same principal, operation and key, other digest | `idempotency_key_reused` | `IdempotencyError` |

No other module defines these codes; `review_token_invalid`/`review_token_expired` and
`token_revoked`/`token_expired` are retired. Every error carries `user_action` and `fix_commands`
from fixed templates (D9).

### D7. Operation receipts

```
operation_receipts(vault_id, principal, requested_by, operation, idempotency_key,
                   request_digest, receipt_json, committed_at, expires_at, created_at, updated_at,
                   PRIMARY KEY (vault_id, principal, operation, idempotency_key))
```

The **one** idempotency-receipt table; every row writes and reads receipts through
`vault.receipts`. `principal` is the committing principal; there is no `cli` principal. On a write
with an `idempotency_key`: (1) authority (D5 steps 1–2); (2) receipt lookup: same digest → stored
receipt with `replayed: true` before any freshness check; other digest → `idempotency_key_reused`;
(3) else execute and store the receipt in the same transaction. Receipts expire after 30 days.
**Migration:** every `correction_idempotency_keys` row was written by the in-process owner API, so
each copies with `principal = requested_by = 'owner'`, operation = its endpoint and a `NULL`
digest that replays on key match for that operation until it expires. The old table is then
read-only and dropped in 1.0.0.

### D8. Audit log

```
audit_log(seq INTEGER PK AUTOINCREMENT, recorded_at, principal, surface, operation, family,
          phase, decided_by, outcome, error_code, person_ids_json, counts_json,
          created_at, updated_at)
  surface = cli | mcp | api ; phase = preview | commit ; outcome = ok | denied | error | conflict
```

`BEFORE UPDATE/DELETE` triggers abort. One row per write commit and per preview that mints a
token, in the write's transaction (or its own on failure). Arguments, names, identifier values and
hashes of them are never stored; reads are not audited. `ucontacts vault audit --json --since SEQ`.

### D9. Error text and transport

`review.error_payload` builds `message` and `user_action` from fixed templates and IDs; no
contact-supplied text is interpolated. The `content_warning` result field is 9a's. The MCP server
serves stdio only and opens no listening socket.

### D10. Table categories

| Table | Category | On reset / rebuild | Other removal |
|---|---|---|---|
| `agent_tokens` | `STATE_META` | kept | never; revoke sets `revoked_at` |
| `pending_decisions` | `STATE_META` | kept | pruned 30 days after expiry |
| `operation_receipts` | `STATE_META` | kept | pruned after 30 days |
| `audit_log` | `LOG_APPEND` | kept | never (triggers) |

Forget (2c) registers purgers for the person-scoped rows of `pending_decisions` and
`operation_receipts`.

## Review responses (condensed)

- **Codex 12, agy 6 and 15 (authorization, retries).** D1–D7. agy 15 proposed a composite key on
  `correction_idempotency_keys`; a new receipts table keyed by vault, principal, operation and key
  is used instead, because the old rows have no principal.
- **agy 6(c) (MCP `unforget`).** Unforget is CLI-only (D2).
- **Codex 26 (`content_notice`).** The field is `content_warning`, owned by 9a.
- **Round 2 (verify review).** New 10: one TTL, requester and committer bound separately (D5);
  one error table (D6); one receipt table with migrated principal `owner` (D7). 15: file
  references only, raw variables refused (D4).
- **Order review (agy 3, 6, 7; Codex P1-6).** Matrix rows now cover only tools that exist at
  this row (no forward dependency on 9a's catalogue); `push.*` lives in a separate CLI-only table
  outside the parity test; `pending_decisions` and `ucontacts decide <token> [--yes]` are owned and
  implemented here; colliding verbs renamed (`review decide`, `migrate origin`).
