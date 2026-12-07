## ADDED Requirements

### Requirement: One CLI verb per MCP tool
Every tool of the `agent-mcp-surface-v1` catalogue SHALL have exactly one `ucontacts` command calling the same contract function: `status`, `resolve`, `show`, `compare`, `history`, `changes list`, `review list`, `guide`, `observe`, `update`, `review decide`, `preview merge`, `preview unmerge` and `preview forget`, whose `--json` output SHALL equal the tool's `structuredContent` for the same arguments and vault.

#### Scenario: Same payload on both surfaces
- **WHEN** the parity test calls each tool through the in-memory client and its command through `CliRunner` on the same seeded vault
- **THEN** each pair of payloads is equal

#### Scenario: Interactive review is kept
- **WHEN** the owner runs bare `ucontacts review`
- **THEN** today's interactive review walk starts, and `ucontacts review list --json` returns the `contacts_review` payload

### Requirement: Parity verbs never collide with owner commands
No parity verb SHALL shadow, rename or re-register a command an earlier row owns (`decide`, `forget`, claim promotion, `migrate origin`, `changes baseline`, `enrich location`, `push`, `vault`, `eval`), and `ucontacts decide <token>` SHALL stay the owner commit command of `vault-authorization-and-receipts`.

#### Scenario: Collision test
- **WHEN** the test suite walks the Click tree
- **THEN** every owner command of an earlier row is registered once by its owner, and `contacts_decide` maps to `ucontacts review decide`

### Requirement: Parity verbs act as an agent
Parity verbs SHALL run as the agent principal `cli-agent` under CLI rows they register on the policy matrix of `vault-authorization-and-receipts`: `update` and `observe` write `agent` claims, and `review decide`, `preview merge`, `preview unmerge` and `preview forget` only preview.

#### Scenario: Preview, then owner commit
- **WHEN** `ucontacts preview merge --json` runs and the owner then runs `ucontacts decide <decision_token>` and answers yes
- **THEN** the preview commits nothing, prints `decision_token`, `expires_at` and `next_step` naming `ucontacts decide`, and the decision commits with `decided_by: owner`

#### Scenario: Update is an agent claim
- **WHEN** `ucontacts update --json` commits a change
- **THEN** the claim has `asserted_by: agent`, and an op aimed at an owner value reports `outranked`

### Requirement: Errors and exit codes
A failed parity verb SHALL print the tool's error object and exit 2 for invalid input, 3 not found, 4 ambiguous, 5 stale, conflict or expired, 6 forbidden, and 1 otherwise.

#### Scenario: Same error on both surfaces
- **WHEN** a tool and its command are called with an ambiguous reference
- **THEN** both return the same error object, and the command exits 4

### Requirement: Schema command
`ucontacts schema --json` SHALL print, for each tool, its name, family, annotations, input and output schemas, and CLI command.

#### Scenario: Catalogue printed
- **WHEN** the owner runs `ucontacts schema --json`
- **THEN** all fourteen tools are listed in catalogue order with their CLI command
