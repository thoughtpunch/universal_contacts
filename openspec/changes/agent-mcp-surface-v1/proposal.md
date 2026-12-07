# Proposal: agent-mcp-surface-v1

## Why

The MCP server grew one tool per engine method: 25 tools plus two deprecated aliases
(`merge`, `veto`), several overlapping (`get_person`, `whois`, `search_people`,
`list_identifiers`), none with `outputSchema`, offset paging, unbounded `find_duplicates` and
`export` output, and every write family visible whenever the server is not `--read-only`.
Agents pay for that in context and in mistakes. ROADMAP principle 6 asks for about fifteen
tools, responses under 12,000 characters and cursors for the rest, and the 1.0 gate measures
it. This change is the agent-facing face of the three questions; the engine verbs come from
`agent-identity-api`, `contact-facts-ledger`, `stable-person-ids` and `vault-security`.

## What Changes

- **BREAKING, one clean break, no aliases.** Replace all 27 tool names with 15 tools named
  `contacts_*`, each mapped to a question:
  - Q1 "Is this this person?": `contacts_resolve`, `contacts_get`.
  - Q2 "Are these two the same person?": `contacts_compare`, `contacts_review`,
    `contacts_decide`, `contacts_merge`, `contacts_unmerge`.
  - Q3 "Update what we know": `contacts_observe`, `contacts_update`, `contacts_history`,
    `contacts_forget`.
  - Shared: `contacts_status`, `contacts_changes`, `contacts_export`, `contacts_guide`.
  The old→new table is in `design.md` and in the README. `set_owner` and `import` leave MCP
  and stay CLI-only (`ucontacts set-owner`, `ucontacts import`).
- **Write families.** Default `ucontacts mcp` lists `read` + `observe` (11 tools).
  `--allow-review`, `--allow-merge`, `--allow-admin` add the rest; `--read-only` lists `read`
  only and conflicts with any `--allow-*`. Disabled tools are absent from `tools/list` and
  uncallable. A `vault-security` scoped token narrows the set further, never widens it.
- **Every tool**: all four annotation hints set explicitly; `outputSchema` (JSON Schema
  2020-12) with conforming `structuredContent` and the same JSON mirrored as one text block;
  `response_format: concise|detailed` (default `concise`) where output can grow.
- **Budgets, measured by tests**: default response ≤12,000 characters; default `tools/list`
  ≤20 KB; server `instructions` ≤2,000 characters; `limit` default 20, max 100; opaque
  cursors; bulk export as a `resource_link`, never inline.
- **Portable confirmation**: every review, merge, unmerge, forget and update is
  preview → `review_token` → commit on the same tool. MCP elicitation (form) or MRTR
  (`input_required`, protocol 2026-07-28) adds a human prompt only where the client supports
  it. Tool arguments are not human approval, and the server says so.
- **Error contract**: stable lowercase codes, `details.user_action` naming the next call,
  `operation_may_have_completed`, `stale_review`, `revision_conflict`, `ambiguous` with
  candidates.
- **Discoverability**: `contacts_guide` serves the skill text; resources mirror person cards
  (`contacts://person/{person_id}`, `.vcf`) and exports, never as the only path.
- **SDK v2**: move to MCP Python SDK `mcp>=2.3,<3` (`MCPServer`, protocol 2026-07-28 plus
  earlier revisions; v2.3.0 is the latest release, checked 2026-12-07).
- **CLI parity**: every tool has a `ucontacts <verb> --json` with an identical payload, and
  `ucontacts schema --json` prints the tool catalogue.

## Capabilities

### New Capabilities
- None.

### Modified Capabilities
- `mcp-server`: replaces the read-only tool list from `add-read-only-mcp` with the 1.0
  surface, families, budgets, confirmation, errors, resources and CLI parity.

## Impact

- `src/universal_contacts/mcp_server.py` rewritten as a thin adapter over engine verbs; new
  `mcp_contract.py` (envelopes, cursors, error mapping, budgets); `cli.py` gains the parity
  verbs and `schema`.
- `pyproject.toml`: `mcp>=2.3,<3`.
- Every MCP client config that names old tools breaks once; `ucontacts agent setup --check`
  (from `agent-packaging`) flags old names.
- No storage change. Depends on `agent-identity-api` (4 in the ROADMAP order).

## Prior Art

**Reused:** the official MCP Python SDK v2 (MIT, 25,086★, v2.3.0) for the server, the
in-memory `Client` used in tests and MRTR via `Resolve`; Click for the CLI; the engine's
existing state-bound tokens (`same_person.py`) as the shape of the review token.

**Reused as ideas** (research note *msgvault, Hermes, OpenClaw*, sections 1.3, 2.1, 3.1,
5.3–5.5, 6): msgvault's per-family write flags hidden from `tools/list`,
`operation_may_have_completed`, revisions and idempotency keys, opaque `invalid_cursor`
cursors, the "tool arguments are not human approval" rule, and the warning of its 234 KB
catalogue; Anthropic's tool-design guidance (`response_format`, few consolidated tools,
actionable errors); measured client caps (OpenClaw 16k with head/tail truncation, Claude Code
~11k error trim, OpenClaw's 2,000-character instructions cap, Hermes replaying only
`readOnlyHint` tools); the 2026-07-28 changelog (MRTR, deterministic tool order, server-minted
handles as tool arguments).

**Built, and why:** the contacts-specific envelope, the 15-tool mapping, the budget guard
and the budget tests. No library gives a size-bounded, family-gated, two-phase identity
surface; the SDK only registers tools.

## Out of scope

Engine behaviour of `resolve`, `compare`, `observe`, `how`/`why`, claims, tokens, the change
feed and scopes (specified by sibling changes); HTTP transport beyond stdio; packaging,
skills and client setup (`agent-packaging`); a `search_tools` meta-tool (unneeded at 15 tools).

## Open questions

1. Server name `contacts` and the `contacts_` prefix depend on ROADMAP owner decision 1.
2. Should a server flag require elicitation/MRTR for destructive commits and refuse
   token-only commits? Proposed: not in 1.0; token plus client `destructiveHint` approval.
3. Review-token lifetime: proposed 15 minutes, owned by `agent-identity-api`.
