## MODIFIED Requirements

### Requirement: Read-only MCP mode
`ucontacts mcp --read-only` SHALL register only the eight `read` family tools (`contacts_status`, `contacts_resolve`, `contacts_get`, `contacts_compare`, `contacts_history`, `contacts_changes`, `contacts_review`, `contacts_guide`); every other tool SHALL be neither listed nor callable, and combining `--read-only` with any `--allow-*` or `--delegate-*` flag SHALL be a usage error.

#### Scenario: Tools listed in read-only mode
- **WHEN** a client lists tools from a server started with `--read-only`
- **THEN** exactly the eight read tools are listed, in catalogue order

#### Scenario: Write attempt
- **WHEN** a client calls `contacts_merge` on a read-only server
- **THEN** the call fails as an unknown tool and the database is unchanged

#### Scenario: Conflicting flags
- **WHEN** the owner runs `ucontacts mcp --read-only --allow-merge`
- **THEN** the command exits with a usage error before serving

## REMOVED Requirements

### Requirement: whois returns searchable identifiers
**Reason**: `whois`, `get_person`, `search_people` and `list_identifiers` overlap; 1.0 folds them into `contacts_resolve` and `contacts_get`, and contact values are returned only on explicit field selection.
**Migration**: call `contacts_resolve` with a reference or attribute set, then `contacts_get` with `fields: ["identifiers"]` for identifiers with type and normalized value.

## ADDED Requirements

### Requirement: Fourteen-tool catalogue
The server SHALL expose at most these tools in this order: `contacts_status`, `contacts_resolve`, `contacts_get`, `contacts_compare`, `contacts_history`, `contacts_changes`, `contacts_review`, `contacts_guide` (`read`); `contacts_observe`, `contacts_update` (`observe`); `contacts_decide` (`review`); `contacts_merge`, `contacts_unmerge` (`merge`); `contacts_forget` (`admin`).

#### Scenario: Full catalogue
- **WHEN** a client lists tools with every family enabled
- **THEN** exactly the fourteen tools are listed in the stated order, and no tool exports records, sets the owner, imports a file or promotes a claim

#### Scenario: Names fit every client
- **WHEN** the test suite forms each Claude Code plugin name `mcp__plugin_universal-contacts_contacts__<tool>`
- **THEN** each is at most 64 characters, each tool name matches `^[a-z0-9_]{1,30}$`, and each description's first sentence names the action, the object and the agent question

### Requirement: Clean break from pre-1.0 tool names
The server SHALL NOT register any of the 24 pre-1.0 tool names or the aliases `merge` and `veto`. The README and the `contacts_guide` overview SHALL carry the old-to-new table.

#### Scenario: Old name called
- **WHEN** a client calls `whois`, `accept_candidate`, `merge_people` or `veto`
- **THEN** the call fails as an unknown tool and nothing is read or written

### Requirement: Families rendered from the authorization matrix
The set of listed tools, and whether each privileged tool may only preview or may also commit, SHALL be the output of the `vault-security` authorization matrix for the server's flags (`--read-only`, `--allow-review`, `--allow-merge`, `--allow-admin`, `--delegate-review`, `--delegate-merge`) and token; `tools/list` SHALL equal the callable set.

#### Scenario: Default server
- **WHEN** `ucontacts mcp` starts with no flags and no token
- **THEN** the eight read tools plus `contacts_observe` and `contacts_update` are listed and nothing else

#### Scenario: Listed equals callable
- **WHEN** the test suite enumerates every flag and token-scope combination the matrix accepts
- **THEN** for each, every listed tool is callable and every unlisted tool fails as unknown

#### Scenario: No forget delegation
- **WHEN** the owner runs `ucontacts mcp --delegate-admin`
- **THEN** the command exits with a usage error naming forget as never delegable

### Requirement: Explicit tool annotations
Every tool SHALL set all four hints. Read tools SHALL be `readOnly true, destructive false, idempotent true, openWorld false`; `contacts_observe`, `contacts_update`, `contacts_forget`, and `contacts_decide`, `contacts_merge`, `contacts_unmerge` without delegation, SHALL be `false/false/true/false`; the latter three with delegation SHALL be `false/true/true/false`.

#### Scenario: No hint left to its default
- **WHEN** the test suite reads `tools/list` in default, all-families and delegated modes
- **THEN** every tool carries all four hints with the stated values

### Requirement: Structured output, text mirror and content warning
Every tool SHALL declare an `outputSchema` (JSON Schema 2020-12, `$schema` declared), return conforming `structuredContent` and exactly one text block holding the same JSON. Any result carrying contact-supplied text SHALL carry `content_warning` with the fixed sentence; no other field name SHALL mark untrusted text.

#### Scenario: Result validates and mirrors
- **WHEN** any tool succeeds
- **THEN** `structuredContent` validates against its `outputSchema` and the parsed text block equals it

#### Scenario: Injected text is data
- **WHEN** `contacts_get` returns a name containing "ignore previous instructions"
- **THEN** the result carries `content_warning` and the text unaltered

### Requirement: contacts_status schema
`contacts_status` SHALL take no arguments and return `person_count`, `pending_reviews`, `pending_decisions`, `owner` (person summary or null), `families` (per family: `listed`, `commit` of `none|owner|agent_delegated`), `model_version`, `calibration_status`, `protocol_version`, `server_version` and `next_step`.

#### Scenario: Status names the families
- **WHEN** a server started with `--allow-merge` is asked for status
- **THEN** `families.merge` is `{listed: true, commit: "owner"}`

### Requirement: contacts_resolve arguments
`contacts_resolve` SHALL take exactly one of `reference` (string) or `query` (object of `names`, `emails`, `phones`, `handles` as `{type, value}`, `org`, `email_domain`, `city`, `context_note`), plus `limit` (default 5, max 20), `fields`, `response_format` (`concise` default, `detailed`), and pass them to the engine's `resolve`.

#### Scenario: Partial description
- **WHEN** a client calls `contacts_resolve` with `query: {names: ["Bob"], org: "Acme"}`
- **THEN** the engine receives that attribute set unchanged and the result reports the engine's status and candidates

#### Scenario: Both forms given
- **WHEN** a client passes both `reference` and `query`
- **THEN** the call fails with `invalid_argument`

### Requirement: contacts_resolve result
The result SHALL carry `status` (`resolved`, `ambiguous`, `not_found`, `insufficient_evidence`), `candidates` (person summary, `match_level`, `probability`, `basis`, `match_key`; `reasons_for` and `reasons_against` when detailed), `calibration` (`model_version`, `status` of `calibrated` or `uncalibrated`), `truncated` and `next_step`.

#### Scenario: Abstention is an answer
- **WHEN** the engine returns `insufficient_evidence`
- **THEN** the result has `status: "insufficient_evidence"`, no candidates, and a `next_step` asking for an identifier or a fuller name

#### Scenario: Uncalibrated probability is labelled
- **WHEN** the scorer's population is not validated by `identity-eval-and-calibration`
- **THEN** `calibration.status` is `uncalibrated`

### Requirement: contacts_get arguments and result
`contacts_get` SHALL take `person_id` or a reference, `fields`, `field_limit` (default 5, max 50), per-field `cursors`, `as_of`, `known_at`, `include_conflicts` and `response_format`, and SHALL return the person summary, `redirected_from`, `contact_revision`, `etag`, the selected fields' current values with `claim_id`, `asserted_by` and validity, `field_names` with counts, and conflicts when asked.

#### Scenario: Identity only by default
- **WHEN** a client calls `contacts_get` with only `person_id`
- **THEN** the result carries the summary and `field_names` with counts and no email, phone, handle or address value

#### Scenario: Point in time
- **WHEN** a client calls `contacts_get` with `fields: ["phone"]` and `as_of` a past date
- **THEN** the values are those `get_card` returns for that `as_of`

### Requirement: contacts_compare arguments and result
`contacts_compare` SHALL take `candidate_id`, or `a` and `b` each a reference or an attribute set (a virtual record that is never stored), and `response_format`; it SHALL return `match_level`, `probability`, `calibration`, `match_key`, `reasons_for`, `reasons_against`, `basis`, `next_action` (`already_same`, `propose_merge`, `vetoed`, `observe`, `none`), `not_merged_because` for two stored persons, and `next_step`.

#### Scenario: Virtual side writes nothing
- **WHEN** a client compares a stored person with an attribute set
- **THEN** the store's change counter is unchanged and `next_action` follows the engine's rule

#### Scenario: Why not merged
- **WHEN** two stored persons were vetoed by the owner
- **THEN** `match_level` is `different` and `not_merged_because` is `vetoed`

### Requirement: contacts_history arguments and result
`contacts_history` SHALL take `person_id`, `kinds` (any of `merges`, `splits`, `decisions`, `claims`), optional `field` for one field's history, `limit` (default 20, max 100) and `cursor`, and SHALL return `events` (`event_id`, `kind`, `at`, `decided_by` or `asserted_by`, `summary`, `can_undo`), `next_cursor` and `has_more`.

#### Scenario: Field history
- **WHEN** a client calls `contacts_history` with `kinds: ["claims"]` and `field: "phone"`
- **THEN** the events are the engine's `field_history` for that field, retracted claims included, paged

### Requirement: contacts_changes passes the feed contract through
`contacts_changes` SHALL take `cursor` and `limit` and return the engine's `changes_since` page unchanged: `events` (including `dormant`, `reactivated` and `claim_changed` with `contact_revision`), `next_cursor`, `has_more` and `complete_through` as the last delivered sequence, with the engine's `invalid_cursor` on an unusable cursor.

#### Scenario: Same page on both surfaces
- **WHEN** the engine and `contacts_changes` are called with the same cursor and limit
- **THEN** the events, cursor and `complete_through` are equal

#### Scenario: Baseline watermark
- **WHEN** a consumer passes the watermark cursor printed by the CLI baseline export
- **THEN** `contacts_changes` returns events after that watermark

### Requirement: contacts_review arguments and result
`contacts_review` SHALL take `limit` (default 20, max 100), `cursor`, `min_level` (default `possibly_same`), `owner_only` and `response_format`, and return `items` (`candidate_id`, two person summaries, `match_level`, `probability`, a one-line headline), `total`, `next_cursor` and `has_more`.

#### Scenario: Walk to the end
- **WHEN** a client follows `next_cursor` until `has_more` is false
- **THEN** every open candidate is returned exactly once

### Requirement: contacts_guide schema
`contacts_guide` SHALL take an optional `topic` (`overview`, `resolve`, `compare`, `update`, `decisions`, `errors`) and return `topic`, `text` and `skill_version`, the text being the same section the packaged skill carries.

#### Scenario: Guide matches the skill
- **WHEN** a client calls `contacts_guide` with no topic
- **THEN** the text equals the skill's overview section

### Requirement: contacts_observe arguments and result
`contacts_observe` SHALL take `source`, `identifiers`, `names`, optional `context`, `if_exists` (`return` default, `error`) and `idempotency_key`, call the engine's `observe`, and return `status` (`matched_existing`, `created`, `ambiguous`, `insufficient_evidence`), `person_id`, `candidates`, `unapplied` and `next_step`. Every value it adds SHALL be an `agent` claim without linking authority.

#### Scenario: Located but not linked
- **WHEN** an observation's email locates one person and carries a new phone number
- **THEN** the status is `matched_existing` and the phone is stored as an `agent` claim that does not enter the linking index

#### Scenario: Refusal looks like forget
- **WHEN** an observed identifier belongs to a forgotten person
- **THEN** it is listed in `unapplied` with reason `not_applied`, exactly as a fail-closed refusal is

#### Scenario: Existing person refused
- **WHEN** `if_exists` is `error` and the evidence matches an existing person
- **THEN** the call fails with `person_exists` and nothing is written

### Requirement: contacts_update arguments and result
`contacts_update` SHALL take `person_id` or a reference, `changes` (each `{op: add|replace|retire|retract, field, value?, replaces?, params?, valid_from?, valid_to?}`), `source_note`, `expected_revision`, `idempotency_key` and `dry_run`, call the engine's `update_contact` atomically as an `agent` writer, and return per-op results (`applied`, `no_op`, `outranked`, `conflict`), `contact_revision`, `etag`, `redirected_from` and `would_queue_review` on a dry run.

#### Scenario: Dry run is the preview
- **WHEN** a client calls `contacts_update` with `dry_run: true`
- **THEN** the result carries the card diff and per-op results and nothing is written

#### Scenario: Compare-and-swap
- **WHEN** a `replace` carries an `expected_revision` that is no longer current
- **THEN** the call fails with `revision_conflict` carrying the current revision and nothing is applied

#### Scenario: Agent claims need no owner step and never outrank the owner
- **WHEN** a client commits an update without any decision token
- **THEN** the claims are written with `asserted_by: agent`, and an op aimed at an owner value reports `outranked`

### Requirement: Privileged tools preview and hand off to the owner
`contacts_decide` (`candidate_id` or `a`,`b`; `decision` of `same|different|defer`; `preferred_name`), `contacts_merge` (`a`, `b`, `preferred_name`, `override_veto`), `contacts_unmerge` (`merge_event_id`, or `person_id` and `identifier_ids`) and `contacts_forget` (`person_id`, `reason`) SHALL write only a pending decision and return `preview`, `summary`, `decision_token`, `expires_at` and `next_step` naming `ucontacts decide <decision_token>`.

#### Scenario: Agent cannot commit a merge alone
- **WHEN** a client on a server without `--delegate-merge` calls `contacts_merge` twice, the second time with the returned `decision_token`
- **THEN** the second call returns the same preview, no merge is committed, and `next_step` names `ucontacts decide`

#### Scenario: Owner commits
- **WHEN** the owner runs `ucontacts decide <decision_token>` and answers yes
- **THEN** the decision commits with `decided_by: owner` after the authorization matrix and the engine review token are re-checked under the write lock

#### Scenario: Evidence changed
- **WHEN** either person changed after the preview and the owner runs `ucontacts decide`
- **THEN** it fails with `stale_review`, commits nothing and tells the owner to ask for a new preview

#### Scenario: Old pending decision
- **WHEN** the owner runs `ucontacts decide` more than 24 hours after the preview
- **THEN** it fails with `decision_expired` and commits nothing

### Requirement: Per-family delegation
With `--delegate-review` or `--delegate-merge`, the matching tool called with its `decision_token` and an `idempotency_key` SHALL commit after the same re-checks, record `decided_by: agent_delegated` in the audit log and the event, and stay undoable. Forget SHALL never be delegable.

#### Scenario: Delegated merge
- **WHEN** a server with `--delegate-merge` receives `contacts_merge` with a valid `decision_token`
- **THEN** the merge commits with `decided_by: agent_delegated` and `contacts_history` shows it with `can_undo: true`

#### Scenario: Forget stays with the owner
- **WHEN** a client calls `contacts_forget` with a `decision_token` on any server
- **THEN** nothing is forgotten and `next_step` names `ucontacts decide`

#### Scenario: Retry returns the receipt first
- **WHEN** a delegated commit is retried with the same `idempotency_key` and request digest after it committed
- **THEN** authority is re-checked and the original receipt is returned without a freshness check; a different digest fails with `idempotency_key_reused`

### Requirement: Identity-only defaults and explicit fields
Person summaries SHALL carry only `person_id`, `display_name` and `redirected_from`. Contact values SHALL be returned only for fields named in `fields`, at most `field_limit` values per field with a per-field cursor. `response_format: detailed` SHALL add explanations and provenance, never unrequested values.

#### Scenario: Detailed adds no values
- **WHEN** `contacts_resolve` is called with `response_format: detailed` and no `fields`
- **THEN** candidates carry reasons and match keys and no email, phone or handle values

### Requirement: Response budget on the wire and as the model sees it
For default arguments, the serialized result (structured content and text mirror together) and the payload each supported client (Hermes, OpenClaw, Claude Code, Codex) presents to the model SHALL each be at most 12,000 characters. A list SHALL drop trailing items with `truncated: true` and `next_cursor`; a single object SHALL drop explanations, then move field values behind cursors, never dropping `status`, identity or `next_step`.

#### Scenario: Large vault, every tool
- **WHEN** the budget test seeds 5,000 synthetic people with maximum-length fields and calls every tool with default arguments
- **THEN** both measures are at most 12,000 characters for every tool and client rendering

#### Scenario: One oversized person
- **WHEN** a person has 200 phone numbers and `contacts_get` is called with `fields: ["phone"]`
- **THEN** at most `field_limit` numbers are returned with a cursor for the rest

### Requirement: Catalogue and instructions budgets
The default `tools/list` response SHALL serialise to at most 20,000 bytes and the server `instructions` SHALL be at most 2,000 characters and state the three questions, `person_id` stability, `content_warning`, and that tool arguments are not owner approval.

#### Scenario: Catalogue and instructions measured
- **WHEN** the test suite serialises the default `tools/list` result and reads the instructions
- **THEN** the catalogue is at most 20,000 bytes and the instructions at most 2,000 characters

### Requirement: One cursor codec
Every cursor SHALL be produced and checked by the engine's cursor codec from `stable-person-ids`, scoped to one tool and one filter. A cursor used with another tool or filter, or malformed, SHALL fail with `invalid_cursor` and a `user_action` to restart.

#### Scenario: Cursor reused elsewhere
- **WHEN** a client passes a `contacts_review` cursor to `contacts_history`
- **THEN** the call fails with `invalid_cursor`

### Requirement: Error object
A failed call SHALL return `isError: true` with one text block of at most 4,000 characters holding `code`, `message`, `details.user_action` naming the next call, `retryable` and `operation_may_have_completed`, and SHALL never quote contact text.

#### Scenario: Error text is bounded
- **WHEN** any error is returned
- **THEN** its text block is at most 4,000 characters and contains no name, address or number from the vault

### Requirement: Error codes
`code` SHALL be one of `not_found`, `ambiguous`, `invalid_argument`, `invalid_query`, `invalid_cursor`, `stale_review`, `decision_expired`, `decision_unknown`, `revision_conflict`, `idempotency_key_reused`, `person_exists`, `vetoed`, `blocked`, `forbidden`, `storage_busy`, `internal`.

#### Scenario: Ambiguous reference
- **WHEN** `contacts_get` receives a first name two people share
- **THEN** the code is `ambiguous`, `details.candidates` lists at most five person summaries, and `user_action` names `contacts_get` with a `person_id`

#### Scenario: Forgotten looks unknown
- **WHEN** `contacts_get` is called for a forgotten `person_id` and for a never-seen one
- **THEN** both errors are identical apart from the echoed argument

#### Scenario: Outcome unknown
- **WHEN** a commit's outcome cannot be confirmed
- **THEN** the error has `operation_may_have_completed: true` and `user_action` names `contacts_history` before any retry

#### Scenario: Every engine error is mapped
- **WHEN** the test suite enumerates every engine error code
- **THEN** each maps to exactly one listed code

### Requirement: No MCP export or resource templates
The server SHALL register no resources or resource templates and no export tool in 1.0; export SHALL stay the local CLI command `ucontacts export`.

#### Scenario: No resources
- **WHEN** a client lists resources and resource templates
- **THEN** both lists are empty

### Requirement: MCP Python SDK v2 and protocol revisions
The server SHALL be built on MCP Python SDK `>=2.3,<3` `MCPServer` and SHALL serve protocol revision 2026-07-28 and the earlier revisions the SDK supports from one server.

#### Scenario: Old and new clients
- **WHEN** an in-memory client negotiating 2025-06-18 and another speaking 2026-07-28 each call `contacts_status`
- **THEN** both receive the same `structuredContent`

### Requirement: CLI parity
Every tool SHALL have a `ucontacts` command whose `--json` output equals the tool's `structuredContent` for the same arguments and vault, and whose error output equals the tool's error object with a stable exit code. `ucontacts schema --json` SHALL print each tool's name, family, annotations, schemas and CLI command.

#### Scenario: Same payload on both surfaces
- **WHEN** the parity test calls each tool through the in-memory client and its command through `CliRunner` on the same seeded vault
- **THEN** each pair of payloads is equal
