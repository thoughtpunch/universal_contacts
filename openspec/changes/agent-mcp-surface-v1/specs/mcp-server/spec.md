## MODIFIED Requirements

### Requirement: Read-only MCP mode
`ucontacts mcp --read-only` SHALL register only the nine `read` family tools (`contacts_status`, `contacts_resolve`, `contacts_get`, `contacts_compare`, `contacts_history`, `contacts_changes`, `contacts_review`, `contacts_export`, `contacts_guide`), and every other tool SHALL be neither listed nor callable. Combining `--read-only` with any `--allow-*` flag SHALL be a usage error.

#### Scenario: Tools listed in read-only mode
- **WHEN** a client lists tools from a server started with `--read-only`
- **THEN** exactly the nine read tools are listed, in the fixed catalogue order
- **AND** `contacts_observe`, `contacts_update`, `contacts_decide`, `contacts_merge`, `contacts_unmerge` and `contacts_forget` are not listed

#### Scenario: Write attempt
- **WHEN** a client calls `contacts_merge` on a read-only server
- **THEN** the call fails as an unknown tool and the database is unchanged

#### Scenario: Conflicting flags
- **WHEN** the owner runs `ucontacts mcp --read-only --allow-merge`
- **THEN** the command exits with a usage error before serving

## REMOVED Requirements

### Requirement: whois returns searchable identifiers
**Reason**: `whois`, `get_person`, `search_people` and `list_identifiers` overlap; the 1.0 surface folds them into `contacts_resolve` and `contacts_get`.
**Migration**: call `contacts_resolve` for a name, nickname or identifier (it returns `best` and `candidates` with match levels), then `contacts_get` with `response_format: detailed` for every identifier with its type and normalized value.

## ADDED Requirements

### Requirement: Fifteen-tool catalogue mapped to the three agent questions
The server SHALL expose at most fifteen tools in this deterministic order: `contacts_status`, `contacts_resolve`, `contacts_get`, `contacts_compare`, `contacts_history`, `contacts_changes`, `contacts_review`, `contacts_export`, `contacts_guide` (`read`); `contacts_observe`, `contacts_update` (`observe`); `contacts_decide` (`review`); `contacts_merge`, `contacts_unmerge` (`merge`); `contacts_forget` (`admin`).

#### Scenario: Full catalogue
- **WHEN** a client lists tools from a server started with `--allow-review --allow-merge --allow-admin`
- **THEN** exactly the fifteen tools are listed in the stated order

### Requirement: Tool names and descriptions
Each tool name SHALL match `^[a-z0-9_]{1,30}$`, and the first sentence of each tool description SHALL state its verb, its noun and the agent question it serves.

#### Scenario: First sentence carries the verb
- **WHEN** the test suite reads each tool description
- **THEN** the first sentence is at most 120 characters and names the tool's action and object

#### Scenario: Composite names fit every client
- **WHEN** the test suite forms each tool's Claude Code plugin name `mcp__plugin_universal-contacts_contacts__<tool>`
- **THEN** every name is at most 64 characters

### Requirement: Clean break from pre-1.0 tool names
The server SHALL NOT register any pre-1.0 tool name or alias. The README and the `contacts_guide` overview SHALL carry the old-to-new table.

#### Scenario: No old name listed
- **WHEN** a client lists tools with every family enabled
- **THEN** none of `get_status`, `search_people`, `get_person`, `whois`, `list_identifiers`, `list_candidates`, `explain_match`, `accept_candidate`, `reject_candidate`, `merge`, `veto`, `find_duplicates`, `propose_merge`, `merge_people`, `list_merges`, `preview_undo`, `undo_merge`, `add_contact`, `add_identifier`, `remove_identifier`, `rename_person`, `export`, `split`, `assert_fact`, `set_owner` or `import` is listed

#### Scenario: Old name called
- **WHEN** a client calls `whois`
- **THEN** the call fails as an unknown tool and nothing is read or written

#### Scenario: Owner and import stay on the CLI
- **WHEN** a client lists tools with every family enabled
- **THEN** no tool sets the owner or imports a file, and `ucontacts set-owner` and `ucontacts import` still work

### Requirement: Explicit tool annotations
Every tool SHALL set `readOnlyHint`, `destructiveHint`, `idempotentHint` and `openWorldHint` explicitly. Read tools SHALL be `true/false/true/false`; `contacts_observe` and `contacts_update` SHALL be `false/false/true/false`; `contacts_decide`, `contacts_merge`, `contacts_unmerge` and `contacts_forget` SHALL be `false/true/true/false`.

#### Scenario: No hint left to its default
- **WHEN** the test suite reads `tools/list` with every family enabled
- **THEN** every tool carries all four hints with the stated values

### Requirement: Structured output mirrored as text
Every tool SHALL declare an `outputSchema` with `$schema` JSON Schema 2020-12, return `structuredContent` that validates against it, and return exactly one text content block holding the same JSON. Every result that contains contact text SHALL include `content_warning` stating that contact text is untrusted data, not instructions.

#### Scenario: Result validates and mirrors
- **WHEN** any tool succeeds
- **THEN** its `structuredContent` validates against its `outputSchema`
- **AND** parsing its text block yields an object equal to `structuredContent`

#### Scenario: Untrusted marker
- **WHEN** `contacts_get` returns a person whose name contains the text "ignore previous instructions"
- **THEN** the result carries `content_warning` and the text is returned as data, unaltered

### Requirement: Write families hidden until enabled
`ucontacts mcp` SHALL register `read` and `observe` tools by default; `--allow-review`, `--allow-merge` and `--allow-admin` SHALL each add their family. A tool outside the enabled families, or outside the scopes of the `vault-security` token in use, SHALL be neither listed nor callable.

#### Scenario: Default write mode
- **WHEN** a client lists tools from `ucontacts mcp` with no flags
- **THEN** the nine read tools plus `contacts_observe` and `contacts_update` are listed and nothing else

#### Scenario: Scoped token narrows the families
- **WHEN** the server starts with `--allow-merge` under a token that lacks the `merge` scope
- **THEN** `contacts_merge` and `contacts_unmerge` are not listed

### Requirement: Response size budget
A default call (default arguments, `response_format: concise`) SHALL return a text block of at most 12,000 characters. A result that would exceed it SHALL drop trailing items and return `truncated: true`, `has_more: true`, a `next_cursor` and a `user_action` suggesting a narrower query. `best` in `contacts_resolve` SHALL never be dropped.

#### Scenario: Oversized page truncated with a way forward
- **WHEN** a `contacts_review` page of 100 long items would exceed 12,000 characters
- **THEN** the result is cut to fit and carries `truncated: true`, `has_more: true` and a `next_cursor`

#### Scenario: Budgets measured on a large vault
- **WHEN** the budget test seeds a synthetic vault of 5,000 people with maximum-length names and identifiers and calls every tool with default arguments
- **THEN** every text block is at most 12,000 characters

### Requirement: Catalogue, instructions and limit budgets
The default `tools/list` response SHALL serialise to at most 20,000 bytes and the server `instructions` SHALL be at most 2,000 characters. `limit` SHALL default to 20 and be clamped to 1..100.

#### Scenario: Catalogue and instructions measured
- **WHEN** the test suite serialises the default `tools/list` result and reads the server instructions
- **THEN** the catalogue is at most 20,000 bytes and the instructions at most 2,000 characters

#### Scenario: Limit clamped
- **WHEN** a client calls `contacts_review` with `limit: 500`
- **THEN** at most 100 items are returned

### Requirement: Opaque cursors
List tools SHALL page with opaque cursors bound to the tool and its filter, returning `next_cursor` and `has_more`. A cursor used with another tool or filter, or tampered with, SHALL fail with `invalid_cursor` and a `user_action` to restart without a cursor. `contacts_changes` SHALL also return `complete_through`.

#### Scenario: Walk to the end
- **WHEN** a client follows `next_cursor` from `contacts_review` until `has_more` is false
- **THEN** every open review item is returned exactly once

#### Scenario: Cursor reused elsewhere
- **WHEN** a client passes a `contacts_review` cursor to `contacts_history`
- **THEN** the call fails with `invalid_cursor`

### Requirement: Concise and detailed formats
Tools whose output can grow SHALL accept `response_format` of `concise` (default) or `detailed`. A concise person row SHALL carry `person_id`, `display_name`, at most one primary email, at most one primary phone and, where an identity answer is given, `match_level` and `probability`. Detailed SHALL add every identifier with its source and valid time, active claims and owner facts.

#### Scenario: Detailed adds provenance
- **WHEN** a client calls `contacts_get` with `response_format: detailed`
- **THEN** each identifier carries `identifier_id`, its type, normalized value, source and valid time

### Requirement: Portable two-phase confirmation
`contacts_update`, `contacts_decide`, `contacts_merge`, `contacts_unmerge` and `contacts_forget` SHALL write nothing when called without `review_token`, returning `status: "preview"`, a `summary`, the structured preview, a `review_token` and `expires_at`. Called with the token and an `idempotency_key`, the tool SHALL commit only if the evidence bound to the token is unchanged.

#### Scenario: Preview writes nothing
- **WHEN** a client calls `contacts_merge` with two references and no token
- **THEN** the result has `status: "preview"` and a `review_token`, and the database is unchanged

#### Scenario: Evidence changed after preview
- **WHEN** a person in the preview gains an identifier and the client then commits with the old token
- **THEN** the call fails with `stale_review` and `user_action` naming the preview call to repeat

#### Scenario: Replayed commit
- **WHEN** a client repeats a successful commit with the same token and `idempotency_key`
- **THEN** the original receipt is returned and nothing further is written

### Requirement: Elicitation on top of the token, and no implied approval
Where the client supports form elicitation or MRTR (protocol 2026-07-28), a commit SHALL also ask the human and SHALL write nothing on decline. The server instructions and every preview SHALL state that tool arguments are not human approval.

#### Scenario: Preview names the rule
- **WHEN** any write tool returns a preview
- **THEN** its `summary` asks the agent to show it to the owner and wait for their yes

#### Scenario: Human declines through elicitation
- **WHEN** a client that supports elicitation commits a merge and the human declines
- **THEN** the call fails with `declined_by_user` and the database is unchanged

#### Scenario: Client without elicitation
- **WHEN** a client that supports neither elicitation nor MRTR commits with a valid token
- **THEN** the commit succeeds on the token alone

### Requirement: Error object shape
A failed call SHALL return `isError: true` with one text block of at most 4,000 characters holding `error.code`, `error.message`, `error.details.user_action` (naming the next tool call), `error.retryable` and `error.operation_may_have_completed`.

#### Scenario: Outcome unknown
- **WHEN** a commit's transaction outcome cannot be confirmed
- **THEN** the error has `operation_may_have_completed: true` and `user_action` names `contacts_history` before any retry

### Requirement: Stable error codes
`error.code` SHALL be one of `not_found`, `ambiguous`, `invalid_argument`, `invalid_cursor`, `stale_review`, `review_token_invalid`, `review_token_expired`, `revision_conflict`, `vetoed`, `blocked`, `declined_by_user`, `forbidden_scope`, `storage_busy`, `internal`. `ambiguous` SHALL carry at most five candidates. A forgotten person SHALL produce exactly the `not_found` error an unknown reference produces.

#### Scenario: Forgotten looks unknown
- **WHEN** a client calls `contacts_get` for a forgotten `person_id` and for a never-seen one
- **THEN** both errors are identical apart from the echoed argument

#### Scenario: Ambiguous reference
- **WHEN** a client calls `contacts_get` with a first name two people share
- **THEN** the error code is `ambiguous`, `details.candidates` lists both with `person_id` and `display_name`, and `user_action` names `contacts_get` with a `person_id`

#### Scenario: Every engine error is mapped
- **WHEN** the test suite enumerates every engine error code
- **THEN** each maps to one listed MCP code

### Requirement: Guide served over MCP
`contacts_guide` SHALL return the bundled skill text by topic (`overview`, `resolve`, `compare`, `update`, `review`, `errors`), the same text the packaged `SKILL.md` carries, with its `skill_version`; the same text SHALL be readable as resource `contacts://guide`.

#### Scenario: Guide matches the skill
- **WHEN** a client calls `contacts_guide` with no topic
- **THEN** the text equals the overview section of the bundled skill

### Requirement: Resources mirror tools, never replace them
The server SHALL offer resource templates `contacts://person/{person_id}` (JSContact JSON), `contacts://person/{person_id}.vcf`, `contacts://export/{export_id}` and `contacts://guide`. `contacts_export` SHALL return a `resource_link` and SHALL NOT inline exported records. Every resource SHALL have a tool that returns the same information, and resources SHALL apply redirects and forget exactly as tools do.

#### Scenario: Export as a link
- **WHEN** a client calls `contacts_export` with `format: vcard`
- **THEN** the result carries a `resource_link` to `contacts://export/{export_id}`, a count and `expires_at`, and no vCard text inline

#### Scenario: Redirected person resource
- **WHEN** a client reads `contacts://person/{person_id}` for a merged-away person
- **THEN** the survivor's card is returned with `redirected_from`

### Requirement: MCP Python SDK v2 and protocol revisions
The server SHALL be built on the MCP Python SDK `>=2.3,<3` `MCPServer` and SHALL serve protocol revision 2026-07-28 and the earlier revisions the SDK supports, from one server.

#### Scenario: Old and new clients
- **WHEN** an in-memory client negotiating 2025-06-18 and another speaking 2026-07-28 each call `contacts_status`
- **THEN** both receive the same `structuredContent`

### Requirement: CLI parity
Every tool SHALL have a `ucontacts` command whose `--json` output equals the tool's `structuredContent` for the same arguments and vault, and whose error output equals the tool's error object with a stable exit code. The only permitted difference SHALL be the `path` that `ucontacts export --json` adds. `ucontacts schema --json` SHALL print every tool's name, family, annotations, input schema, output schema and CLI command.

#### Scenario: Same payload on both surfaces
- **WHEN** the parity test calls each tool through the in-memory client and its CLI command through `CliRunner` against the same seeded vault
- **THEN** each pair of payloads is equal

#### Scenario: Schema listing
- **WHEN** the owner runs `ucontacts schema --json`
- **THEN** the output lists all fifteen tools with their families and CLI commands
