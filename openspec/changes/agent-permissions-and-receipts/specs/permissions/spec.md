## ADDED Requirements

### Requirement: Authorization matrix
One policy SHALL decide, for each family (`read`, `observe`, `review`, `merge`, `admin`) and surface (CLI, MCP), whether a principal may commit, only preview, or neither, and every write path SHALL consult it. Its MCP rows SHALL be exactly the MCP tools registered at that release, and a tool with no row SHALL NOT be registered.

#### Scenario: Default MCP server
- **WHEN** `ucontacts mcp` starts with no flags and no token
- **THEN** `get_status`, `search_people`, `get_person`, `whois`, `list_identifiers`, `list_candidates` and `explain_match` are listed and commit as `read`, and no other tool appears in `tools/list` or can be called

#### Scenario: Matrix equals the registered tools
- **WHEN** the test suite compares `MCP_MATRIX` with the tools the server registers in every flag combination
- **THEN** every registered tool maps to one family and every matrix key is registered when its family is enabled

#### Scenario: Elevated families need a flag and a token
- **WHEN** the server starts with `--allow-merge` and no token, or with a token that does not grant `merge`
- **THEN** it refuses to start with `AgentTokenRequiredError`
- **AND** with a granting token, `merge` tools (when any exist) return previews only, which the owner commits with `ucontacts decide <token>`

#### Scenario: Delegation
- **WHEN** a decision of family `review` or `merge` is committed under `--delegate-<family>` by its requesting token
- **THEN** it is recorded with `decided_by = "agent_delegated"` and remains undoable
- **AND** `--delegate-admin` and any forget delegation fail with `never_delegable`

#### Scenario: Token re-checked on every call
- **WHEN** a token is revoked or expires while its server is running
- **THEN** the next preview or commit it authorizes fails with `agent_token_revoked` or `agent_token_expired` and writes nothing, and `read` tools keep working

### Requirement: CLI-only policy table
Owner operations that are never MCP tools SHALL be listed by command prefix in a separate `vault.policy.CLI_ONLY` table, which SHALL include `push.*`, SHALL stay outside the MCP-catalogue parity test, and SHALL never share a prefix with an MCP tool.

#### Scenario: CLI-only operations
- **WHEN** the test suite inspects the policy
- **THEN** `set-owner`, `import`, `export`, `rebuild`, `vault.*`, `transfer-key`, `unforget` and `push.*` are in `CLI_ONLY`, none of them is a key of `MCP_MATRIX`, and the parity test reads only `MCP_MATRIX`

### Requirement: Scoped agent tokens
Agent tokens SHALL be created by the owner with a name, families and an optional expiry, shown once, stored only as SHA-256, and presented to MCP only through a permission-checked file.

#### Scenario: Create, list, revoke
- **WHEN** the owner runs `vault token create --name hermes --family review`, `vault token list --json` and `vault token revoke hermes`
- **THEN** a secret `uct_` + 43 base64url characters is printed once; the list shows names, families, timestamps and status, never the hash or secret; after revocation the token authorizes nothing

#### Scenario: Presenting a token
- **WHEN** `mcp --token-file PATH` or `UNIVERSAL_CONTACTS_AGENT_TOKEN_FILE=PATH` is used with a file that fails the private-file rule (a regular file owned by the user with no group or other permission bits) or holds an unknown secret
- **THEN** the server raises `AgentTokenError` and exits non-zero before serving
- **AND** any CLI option value starting with `uct_`, or `UNIVERSAL_CONTACTS_AGENT_TOKEN` set in the environment, is refused with a message naming the file variable

### Requirement: Decision tokens committed by the owner
A preview SHALL store a `pending_decisions` row and return a signed decision token that binds the vault, the requesting principal, the operation, a payload digest, the `contact_revision` of every involved person, the policy version and an expiry of `vault.policy.DECISION_TTL` (24 hours); the owner SHALL commit it with `ucontacts decide <token> [--yes]`.

#### Scenario: Owner commits an agent's preview
- **WHEN** an agent with token T previews a merge and the owner runs `ucontacts decide <token>` and confirms
- **THEN** the token binds `requested_by = "token:<T id>"`, the commit runs as `decided_by = "owner"`, the row is marked consumed, and the audit row and the receipt record both principals
- **AND** the commit order is committer authority, requester token validity, receipt replay, token signature and state, expiry, then payload, revisions and policy version

#### Scenario: Confirmation
- **WHEN** `ucontacts decide <token>` runs on a terminal without `--yes`, or on a non-terminal
- **THEN** it prints the operation, the involved `person_id`s and counts from fixed templates and asks for confirmation; on a non-terminal without `--yes` it refuses and writes nothing

#### Scenario: Stale, expired, unknown or orphaned decisions
- **WHEN** a decision token is committed after an involved person's `contact_revision` changed, after `DECISION_TTL`, with a bad signature, a second time, or after the requesting token was revoked
- **THEN** the commit fails with `stale_review`, `decision_expired`, `decision_invalid`, `decision_unknown` or `agent_token_revoked` respectively and writes nothing

#### Scenario: One TTL
- **WHEN** any surface mints a preview or a pending decision
- **THEN** its expiry is `DECISION_TTL` and no other constant sets a preview expiry

### Requirement: One error mapping
Authorization, agent-token, decision-token, revision and idempotency errors SHALL take their `code` from `vault.errors` only.

#### Scenario: Codes
- **WHEN** any change raises such an error
- **THEN** its `code` is one of `agent_token_required`, `agent_token_invalid`, `agent_token_revoked`, `agent_token_expired`, `never_delegable`, `owner_decision_required`, `decision_invalid`, `decision_unknown`, `decision_expired`, `stale_review`, `revision_conflict` or `idempotency_key_reused`, and a test fails if another module defines one of these codes

### Requirement: Operation receipts
Writes that carry an `idempotency_key` SHALL store a receipt in the store's one receipt table, `operation_receipts`, keyed by vault, committing principal, operation and key, recording `requested_by`, and a retry SHALL be answered from it after the authority check and before any freshness check.

#### Scenario: Matching retry
- **WHEN** the same principal repeats an operation with the same key and the same request digest after the first commit
- **THEN** authority is checked first, then the stored receipt is returned with `replayed: true`, even if the preview token has since expired or a revision changed, and nothing is written again

#### Scenario: Reused key
- **WHEN** the same principal sends the same operation and key with a different request digest
- **THEN** the call fails with `idempotency_key_reused` and writes nothing

#### Scenario: Keys are scoped
- **WHEN** two principals, or two operations, use the same key string
- **THEN** each gets its own receipt and neither sees the other's

#### Scenario: Retention and migration
- **WHEN** a receipt is older than 30 days, or the store is upgraded
- **THEN** expired receipts are deleted, and each existing `correction_idempotency_keys` row is copied with `principal = "owner"`, `requested_by = "owner"`, operation = its endpoint and a `NULL` digest that replays on key match only for the owner and that operation

#### Scenario: One receipt table
- **WHEN** any change stores or looks up an idempotency receipt
- **THEN** it goes through `vault.receipts` into `operation_receipts`, and no other table in the store holds receipts once the old table is dropped

### Requirement: Append-only write audit log
Every commit of a write, and every preview that mints a token, SHALL append one `audit_log` row recording principal, surface, operation, family, phase, `decided_by`, outcome, error code, `person_id`s and counts, with no personal data.

#### Scenario: Recorded rows
- **WHEN** principal `token:<hermes id>` previews a merge, the owner commits it with `ucontacts decide`, and a later CLI merge fails on a veto
- **THEN** three rows exist: (`token:<hermes id>`, `api`, `merge`, phase `preview`, `ok`), (`owner`, `cli`, `merge`, phase `commit`, `decided_by` `owner`, `ok`, both `person_id`s), and (`owner`, `cli`, `merge`, `commit`, `conflict`, its error code)

#### Scenario: No personal data
- **WHEN** the log is read after a session with synthetic names, emails and phone numbers
- **THEN** no column contains any of those strings, a substring of three or more characters of them, or their SHA-256

#### Scenario: Immutable
- **WHEN** any statement updates or deletes an `audit_log` row
- **THEN** a trigger aborts it

### Requirement: Authorization tables are categorized
Every table this change adds SHALL have `created_at` and `updated_at`, a `PeopleDB.TABLE_CATEGORIES` entry, and a stated reset behaviour.

#### Scenario: Categories and reset
- **WHEN** `assert_table_categories` runs and then `reset_identity_projection()` runs
- **THEN** `agent_tokens`, `pending_decisions` and `operation_receipts` are `STATE_META`, `audit_log` is `LOG_APPEND`, and reset leaves every row of all four unchanged

### Requirement: Error text carries no contact data
Domain errors on every surface SHALL build `message` and `user_action` from fixed templates and IDs only.

#### Scenario: Instruction-like name
- **WHEN** a tool fails while handling a person whose synthetic name contains an instruction-like string
- **THEN** neither `message` nor `details.user_action` contains that name or any identifier value

### Requirement: No network listener
The MCP server SHALL serve over stdio only and SHALL open no listening socket in 1.0.

#### Scenario: Starting the server
- **WHEN** `ucontacts mcp` starts in any mode
- **THEN** the process has no listening TCP or UDP socket
