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
The set of listed tools, and whether each privileged tool may only preview or may also commit, SHALL be the output of the policy matrix of `vault-authorization-and-receipts` for the server's flags and token; `tools/list` SHALL equal the callable set. The catalogue alone decides which operations have a tool: set owner, import, promote, unforget and address-book writeback have none in 1.0, so their matrix cells are unreachable over MCP.

#### Scenario: Default server
- **WHEN** `ucontacts mcp` starts with no flags and no token
- **THEN** the eight read tools plus `contacts_observe` and `contacts_update` are listed and nothing else

#### Scenario: Listed equals callable
- **WHEN** the test suite enumerates every flag and token combination the matrix accepts
- **THEN** for each, every listed tool is callable and every unlisted tool fails as unknown

#### Scenario: Admin family exposes only the forget preview
- **WHEN** a server runs with `--allow-admin` and a token granting `admin`
- **THEN** the only added tool is `contacts_forget`, and no tool previews set owner, import, promote, unforget or writeback

### Requirement: The catalogue's own policy rows
This change SHALL add one MCP row per catalogue tool to the policy matrix of `vault-authorization-and-receipts` and remove the rows of the retired pre-1.0 tools, so that the matrix's MCP rows equal this catalogue.

#### Scenario: Matrix follows the catalogue
- **WHEN** the test suite compares the matrix's MCP rows with the catalogue
- **THEN** every catalogue tool has exactly one row in its family, no retired tool has a row, `admin` over MCP covers only `contacts_forget`, and set owner, import, export, promote and unforget have no MCP row

### Requirement: Wire schemas imported from the engine
Each tool's arguments and result SHALL embed the engine's own schema for the verb it calls (generated from the engine models of `agent-identity-api`, `contact-facts-core`, `location-enrichment`, `staged-rebuild-and-feed` and `vault-authorization-and-receipts`), adding only `content_warning`, `next_step`, `truncated` and field-page cursors; for the same input, the embedded object SHALL equal the engine's return value.

#### Scenario: Abstention keeps its candidates
- **WHEN** `contacts_resolve` and `identity_api.resolve` receive `{names: ["Bob"], org: "Acme"}` on a vault with two Bobs at Acme
- **THEN** both return `status: "insufficient_evidence"`, the same two candidates with `matched_fields`, and the same `needed_to_disambiguate`

#### Scenario: Observe hold and miss pass through
- **WHEN** `contacts_observe` and `identity_api.observe` receive an observation that bridges two people, and then one that locates no one with `if_unmatched: "return"`
- **THEN** both surfaces return `held` and then `not_found` with equal candidates and nothing written

#### Scenario: Split allocation passes through
- **WHEN** `contacts_unmerge` previews a split by `record_keys` and the commit names no allocation for an ambiguous claim
- **THEN** the MCP error is `split_allocation_required` with the same claim IDs the engine's `SplitAllocationRequiredError` lists

### Requirement: Explicit tool annotations
Every tool SHALL set all four hints. Read tools, and privileged tools that can only preview on the running server, SHALL be `readOnly true, destructive false, idempotent true, openWorld false`; `contacts_observe` and `contacts_update` SHALL be `false/false/true/false`; `contacts_decide`, `contacts_merge` and `contacts_unmerge` under delegation SHALL be `false/true/true/false`.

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
`contacts_status` SHALL take no arguments and return `person_count`, `pending_reviews`, `owner` (person summary or null), `families` (per family: `listed`, `commit` of `none|owner|agent_delegated`), `model_version`, `calibrated_populations`, `protocol_version`, `server_version` and `next_step`.

#### Scenario: Status names the families
- **WHEN** a server started with `--allow-merge` and a token granting `merge` is asked for status
- **THEN** `families.merge` is `{listed: true, commit: "owner"}`

### Requirement: contacts_resolve arguments
`contacts_resolve` SHALL take exactly one of `reference` (string) or `query` (the engine attribute set: `names`, `emails`, `phones`, `handles` as `{type, value, issuer}`, `org`, `email_domain`, `city`, `context_note`), plus `include_phone_location` (default `false`), `limit` (default 5, max 20), `fields` and `response_format` (`concise` default, `detailed`).

#### Scenario: Issuer carried
- **WHEN** a client passes a handle `{type: "slack_uid", value: "U0EXAMPLE", issuer: "T0EXAMPLE"}`
- **THEN** the engine receives the issuer and only same-issuer handles match

#### Scenario: Phone location only on opt-in
- **WHEN** a client passes `{names: ["Bob"], city: "Denver"}` and the only Bob linked to Denver has it only as a `phone_location`
- **THEN** that Bob matches the city only when `include_phone_location` is `true`, and then with matched field `phone_location`, exactly as `identity_api.resolve` returns

#### Scenario: Both forms given
- **WHEN** a client passes both `reference` and `query`
- **THEN** the call fails with `invalid_argument`

### Requirement: contacts_resolve result
The result SHALL carry the engine's `status` (`resolved`, `ambiguous`, `not_found`, `insufficient_evidence`), its candidates on every status (person summary, `match_level`, `basis`, `raw_posterior`, `probability`, `calibrated`, `review_eligible`, `matched_fields`, `match_key`; reasons when detailed), `needed_to_disambiguate`, `more_candidates`, `model_version`, `truncated` and `next_step`.

#### Scenario: Abstention is an answer with candidates
- **WHEN** the engine returns `insufficient_evidence` with candidates
- **THEN** the result lists those candidates and `needed_to_disambiguate`, and `next_step` asks for the first missing field

#### Scenario: Uncalibrated probability is labelled
- **WHEN** the candidate's population is not validated
- **THEN** the candidate carries `calibrated: false` and a `likely_same` top yields `ambiguous`, as the engine decides

### Requirement: contacts_get arguments and result
`contacts_get` SHALL take `person_id` or a reference, `fields` (including `location` and `phone_location`), `field_limit` (default 5, max 50), per-field `cursors`, `as_of`, `known_at`, `include_conflicts` and `response_format`, and SHALL return the person summary, `redirected_from`, `contact_revision`, `etag`, the selected fields' values with `claim_id`, `asserted_by` and validity, `field_names` with counts, and conflicts when asked.

#### Scenario: Identity only by default
- **WHEN** a client calls `contacts_get` with only `person_id`
- **THEN** the result carries the summary and `field_names` with counts and no email, phone, handle or address value

#### Scenario: Location fields name their basis
- **WHEN** a client calls `contacts_get` with `fields: ["location", "phone_location"]`
- **THEN** each `location` value carries `basis`, `confidence` and `asserted_by`, each `phone_location` value carries the same plus the `claim_id` of the phone it came from and `label: "area code suggests"`, and `best_location` never presents a `phone_location` as a stated location

#### Scenario: Point in time
- **WHEN** a client calls `contacts_get` with `fields: ["phone"]` and `as_of` a past date
- **THEN** the values are those `get_card` returns for that `as_of`

### Requirement: contacts_compare arguments and result
`contacts_compare` SHALL take `candidate_id`, or `a` and `b` each a reference or an engine attribute set (a virtual record that is never stored), `include_phone_location` (default `false`) and `response_format`; it SHALL return the engine judgment, Explanation, `matched_fields`, `next_action` (`already_same`, `vetoed`, `held`, `propose_merge`, `observe`, `none`), `not_merged_because` for two stored persons, and `next_step`.

#### Scenario: Virtual side writes nothing
- **WHEN** a client compares a stored person with an attribute set
- **THEN** the store's change counter is unchanged and the result equals `identity_api.compare`

#### Scenario: Contested pair
- **WHEN** two stored persons contest a hard value
- **THEN** `match_level` is `different` with basis `conflict` and `next_action` is `held`

### Requirement: contacts_history arguments and result
`contacts_history` SHALL take `person_id`, `kinds` (any of `merges`, `splits`, `decisions`, `claims`), optional `field`, `limit` (default 20, max 100) and `cursor`, and SHALL return `events` (`event_id`, `kind`, `at`, `decided_by` or `asserted_by`, `summary`, `can_undo`), `next_cursor` and `has_more`.

#### Scenario: Field history
- **WHEN** a client calls `contacts_history` with `kinds: ["claims"]` and `field: "phone"`
- **THEN** the events are the engine's `field_history` for that field, retracted claims included, paged

### Requirement: contacts_changes passes the feed contract through
`contacts_changes` SHALL take `cursor`, or `after` (a baseline watermark), plus `limit` and `kinds`, and return the engine's `changes_since` page: `events`, `next_cursor`, `has_more` and `complete_through` as the last delivered sequence, with the engine's `invalid_cursor` on an unusable cursor. To meet the response budget it SHALL pass a smaller `limit` to the engine and SHALL NOT drop events from an engine page.

#### Scenario: Same page on both surfaces
- **WHEN** the engine and `contacts_changes` are called with the same cursor and limit
- **THEN** the events, cursor and `complete_through` are equal

#### Scenario: From a baseline
- **WHEN** a consumer passes the watermark of `ucontacts changes baseline` as `after`
- **THEN** `contacts_changes` returns the events after that watermark with a signed `next_cursor`

#### Scenario: Budget never skips events
- **WHEN** the requested page would exceed the budget
- **THEN** the result holds fewer events, `complete_through` is the last returned event's `seq`, and following `next_cursor` delivers the next event

### Requirement: contacts_review arguments and result
`contacts_review` SHALL take `limit` (default 20, max 100), `cursor`, `min_level` (default `possibly_same`), `owner_only` and `response_format`, and return `items` (`candidate_id`, two person summaries, `match_level`, `probability`, `review_eligible`, `held_reason`, a one-line headline), `total`, `next_cursor` and `has_more`. Held cases (contested keys, bridge holds) and `review_eligible` cases SHALL be included whatever their level; `min_level` SHALL filter only the others.

#### Scenario: Held contested pair appears by default
- **WHEN** a contested pair reads `different` and the client calls `contacts_review` with default arguments
- **THEN** the pair is listed with `held_reason: "contested_identifier"`

#### Scenario: Walk to the end
- **WHEN** a client follows `next_cursor` until `has_more` is false
- **THEN** every open candidate is returned exactly once

### Requirement: contacts_guide schema
`contacts_guide` SHALL take an optional `topic` (`overview`, `resolve`, `compare`, `update`, `decisions`, `location`, `errors`) and return `topic`, `text` and `skill_version`, the text being the canonical guide section this change owns as package data, which `agent-packaging` embeds in the skill verbatim.

#### Scenario: Guide is the canonical source
- **WHEN** a client calls `contacts_guide` with no topic
- **THEN** the text equals the packaged `overview` section and contains the two mandatory sentences on `content_warning` and on owner commits through `ucontacts decide`

#### Scenario: Location guidance
- **WHEN** a client calls `contacts_guide` with `topic: "location"`
- **THEN** the text says that `location` is what the owner or a source stated, that `phone_location` is only what a phone's area code suggests and must never be reported as where someone lives, and that `include_phone_location` opts into it for retrieval

### Requirement: contacts_observe arguments and result
`contacts_observe` SHALL take `source`, `identifiers` (issuer included for handles), `names`, optional `context`, `if_unmatched` (`return` default, `create`) and `idempotency_key`, and return the engine's `status` (`matched_existing`, `created`, `held`, `ambiguous`, `not_found`, `insufficient_evidence`), `person_id`, `candidates`, `unapplied` and `next_step`. Every value it adds SHALL be an `agent` claim without linking authority.

#### Scenario: Located but not linked
- **WHEN** an observation's email locates one person and carries a new phone number
- **THEN** the status is `matched_existing` and the phone is an `agent` claim that opens no identifier tenure

#### Scenario: Unmatched evidence is not minted by default
- **WHEN** no linkable key locates a person and `if_unmatched` is `return`
- **THEN** nothing is written and the status is `ambiguous`, `not_found` or `insufficient_evidence` with candidates

#### Scenario: Refusal looks like forget
- **WHEN** an observed value belongs to a forgotten person
- **THEN** it is listed in `unapplied` with reason `not_applied`, exactly as a ledger refusal is

### Requirement: contacts_update arguments and result
`contacts_update` SHALL take `person_id` or a reference, `changes` (each `{op: add|replace|retire|retract, field, value?, replaces?, params?, valid_from?, valid_to?}`), `source_note`, `expected_revision`, `idempotency_key` and `dry_run`, call `update_contact` atomically as an `agent` writer, and return per-op results (`applied`, `no_op`, `outranked`, `conflict`), `contact_revision`, `etag`, `redirected_from` and `would_queue_review` on a dry run.

#### Scenario: Dry run is the preview
- **WHEN** a client calls `contacts_update` with `dry_run: true`
- **THEN** the result carries the card diff and per-op results and nothing is written

#### Scenario: Compare-and-swap
- **WHEN** a `replace` carries an `expected_revision` that is no longer current
- **THEN** the call fails with `revision_conflict` carrying the current revision and nothing is applied

#### Scenario: Agent claims need no owner step and never outrank the owner
- **WHEN** a client commits an update
- **THEN** the claims are written with `asserted_by: agent`, and an op aimed at an owner value reports `outranked`

### Requirement: Privileged tools preview and hand off to the owner
`contacts_decide`, `contacts_merge`, `contacts_unmerge` and `contacts_forget` SHALL return the engine preview, `summary`, the decision token of `vault-authorization-and-receipts` as `decision_token`, its `expires_at` (TTL owned by that row) and `next_step` naming `ucontacts decide <decision_token>`, the owner command that row owns.

#### Scenario: Privileged arguments
- **WHEN** the test suite reads the four input schemas
- **THEN** `contacts_decide` takes `candidate_id` or `a` and `b`, `decision` (`same`, `different`, `defer`) and `preferred_name`; `contacts_merge` takes `a`, `b`, `preferred_name` and `override_veto`; `contacts_unmerge` takes `merge_event_id`, or `person_id`, `record_keys`, `move_claims` and `keep_claims`; `contacts_forget` takes `person_id` and `reason`

#### Scenario: Agent cannot commit a merge alone
- **WHEN** a client on a server without `--delegate-merge` calls `contacts_merge` again with the returned `decision_token`
- **THEN** no merge is committed and `next_step` names `ucontacts decide`

#### Scenario: Owner commits
- **WHEN** the owner runs `ucontacts decide <decision_token>` and answers yes
- **THEN** the decision commits with `decided_by: owner` after the checks `vault-authorization-and-receipts` and `agent-identity-api` define, in that row's order

#### Scenario: Expiry comes from the vault policy
- **WHEN** the owner runs `ucontacts decide` after the TTL of `vault-authorization-and-receipts`
- **THEN** it fails with that row's `decision_expired` and commits nothing

### Requirement: Per-family delegation
With `--delegate-review` or `--delegate-merge` (and the matching `--allow-*` flag and token the matrix requires), the matching tool called with its `decision_token` and an `idempotency_key` SHALL commit through the same checks as `ucontacts decide`, record `decided_by: agent_delegated`, and stay undoable. Forget SHALL never be delegable.

#### Scenario: Delegated merge
- **WHEN** a delegated merge server receives `contacts_merge` with a valid `decision_token`
- **THEN** the merge commits with `decided_by: agent_delegated` and `contacts_history` shows it with `can_undo: true`

#### Scenario: Forget stays with the owner
- **WHEN** a client calls `contacts_forget` with a `decision_token` on any server
- **THEN** nothing is forgotten and `next_step` names `ucontacts decide`

#### Scenario: Retry answered from the vault receipt
- **WHEN** a delegated commit is retried with the same `idempotency_key` and request digest
- **THEN** the receipt in the `operation_receipts` of `vault-authorization-and-receipts` is returned with `replayed: true` and nothing is written again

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
Every cursor SHALL be produced and checked by the signed cursor codec of `staged-rebuild-and-feed`, scoped to one tool and one filter. A cursor used with another tool or filter, or malformed, SHALL fail with `invalid_cursor` and a `user_action` to restart.

#### Scenario: Cursor reused elsewhere
- **WHEN** a client passes a `contacts_review` cursor to `contacts_history`
- **THEN** the call fails with `invalid_cursor`

### Requirement: Error object
A failed call SHALL return `isError: true` with one text block of at most 4,000 characters holding `code`, `message`, `details.user_action` naming the next call, `retryable` and `operation_may_have_completed`, and SHALL never quote contact text.

#### Scenario: Error text is bounded
- **WHEN** any error is returned
- **THEN** its text block is at most 4,000 characters and contains no name, address or number from the vault

### Requirement: Error codes
`code` SHALL come from the error table of `vault-authorization-and-receipts`; this change SHALL add no code of its own, and every code the engine or vault can raise on an MCP path SHALL have exactly one mapped value.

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
- **WHEN** the test suite enumerates every engine and vault error raised on an MCP path
- **THEN** each maps to exactly one code of that error table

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
