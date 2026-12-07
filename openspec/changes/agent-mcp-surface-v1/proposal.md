# Proposal: agent-mcp-surface-v1

Roadmap row **9a**. Depends on `staged-rebuild-and-feed` (1b),
`vault-authorization-and-receipts` (2b), `vault-forget-erasure` (2c), `contact-facts-core`
(3a), `location-enrichment` (5), `agent-identity-api` (7b) and
`identity-eval-and-calibration` (8a). No dependency on a later row.

## Prior Art

**Reused:** the official MCP Python SDK v2 (MIT, 25,086★, v2.3.0 released 2026-10-02, checked
2026-12-07) for the server and its in-memory `Client` in tests; the engine verbs of earlier rows
unchanged: `resolve`, `compare`, `observe`, `how`, `why`, identity token binding and
`identity_api.SCHEMAS` (`agent-identity-api`); `update_contact`, `get_card`, `field_history`,
`list_conflicts` (`contact-facts-core`); the `location` and `phone_location` read model
(`location-enrichment`); `person_id` and `changes_since` with its signed cursor codec
(`staged-rebuild-and-feed`); the policy matrix, decision tokens, `pending_decisions`,
`ucontacts decide <token>`, error table, receipts and audit log
(`vault-authorization-and-receipts`); forget preview (`vault-forget-erasure`); published
calibration status (`identity-eval-and-calibration`).

**Reused as ideas** (research note *msgvault, Hermes, OpenClaw*, sections 1.3, 2.1, 3.1,
5.3–5.5, 6): msgvault's write families hidden from `tools/list`, `operation_may_have_completed`,
idempotency keys and "tool arguments are not human approval", and the warning of its 234 KB
catalogue; Anthropic's tool guidance (few consolidated tools, `response_format`, actionable
errors); measured client caps (OpenClaw 16k with head/tail truncation, Claude Code ~11k error
trim, OpenClaw's 2,000-character instructions cap, Hermes replaying only `readOnlyHint` tools),
re-verified here before the budget harness is built; the 2026-07-28 changelog (deterministic
tool order, server-minted handles as arguments).

**Built, and why:** argument and result schemas that carry the engine contracts to an agent
within a 12,000-character budget, identity-only defaults, the hand-off to the owner's
`ucontacts decide <token>`, the canonical guide text, the client-rendering harness, and the
budget tests. The SDK only registers tools.

## Why

The MCP server grew one tool per engine method: 24 tools plus two deprecated aliases, several
overlapping, none with `outputSchema`, offset paging, unbounded `find_duplicates` and `export`,
and token-only merges that an agent can complete alone. ROADMAP principle 6 and the release
gate ask for about fifteen tools and responses under 12,000 characters, and "Owner decisions
over MCP" requires that identity decisions be previewed by the agent and committed by the owner.

## What Changes

- **BREAKING, one clean break, no aliases.** Fourteen `contacts_*` tools replace all 26 names:
  - Q1 "Is this this person?": `contacts_resolve` (typed attribute query incl. `city`,
    `include_phone_location`, four statuses), `contacts_get` (incl. `location` and
    `phone_location`).
  - Q2 "Are these two the same person?": `contacts_compare`, `contacts_review`,
    `contacts_decide`, `contacts_merge`, `contacts_unmerge`.
  - Q3 "Update what we know": `contacts_observe`, `contacts_update`, `contacts_history`,
    `contacts_forget`.
  - Shared: `contacts_status`, `contacts_changes`, `contacts_guide`.
  `set_owner`, `import`, `export` and claim promotion are CLI-only.
- **Owner decisions.** The four privileged tools return a preview and row 2b's decision token;
  the owner commits with row 2b's `ucontacts decide <token>`. Per-family delegation lets the
  agent commit review and merge decisions (`decided_by: agent_delegated`). Forget is never
  delegable.
- **Policy rows.** This change adds the 1.0 catalogue's rows to row 2b's policy matrix (2b
  covers only the tools that existed when it landed) and renders `tools/list` from it.
- **Schemas** generated from the engine models, all four annotation hints explicit,
  `structuredContent` mirrored as text, `content_warning` on contact text.
- **Location**: `contacts_get` returns `location` and `phone_location` on request, each with
  basis, confidence and tier, `phone_location` labelled as an area-code guess;
  `contacts_resolve` and `contacts_compare` pass `include_phone_location` through.
- **Canonical guide**: `contacts_guide` text (incl. how to read `location` vs `phone_location`)
  is owned here as packaged sections; `agent-packaging` embeds them in the skill verbatim.
- **Client-rendering investigation** for Hermes, OpenClaw, Claude Code and Codex is done here
  and feeds the budget harness; real client runs stay in `agent-packaging`'s joint gate.
- **Budgets**: serialized response and the payload each client shows the model ≤12,000
  characters by default; default `tools/list` ≤20 KB; `instructions` ≤2,000 characters.
- **Errors** from row 2b's error table; **cursors** from row 1b's codec; **SDK v2**
  (`mcp>=2.3,<3`).

## Capabilities

### Modified Capabilities
- `mcp-server` (created when `0b close-out` archives `add-read-only-mcp`): the 1.0 surface.

## Impact

`mcp_server.py` rewritten as an adapter; new `mcp_contract.py` (one function per tool, used by
`cli-json-parity`); new `guide/` package data; `mcp>=2.3,<3`. Every client that names old tools
breaks once.

## Out of scope

CLI `--json` parity and `ucontacts schema --json` (`cli-json-parity`); the skill, plugin,
installers, real-client acceptance and the stdio latency budget (`agent-packaging`); engine
behaviour of the verbs above; the policy engine itself (row 2b); MCP export and resource
templates (cut from 1.0); elicitation or MRTR as an approval path; HTTP transport.

## Open questions

1. Server name `contacts` depends on ROADMAP owner decision 1.
2. Which families, if any, are delegated by default (ROADMAP owner decision 4; proposed none).

## Review history (condensed)

Two review rounds are answered in `design.md`. The 2026-12-07 order review (Codex, agy) split
CLI parity into `cli-json-parity`, moved the client-rendering investigation and the canonical
guide contract here from `agent-packaging` (removing the reverse dependency), added `location`,
`phone_location` and `include_phone_location` from `location-enrichment`, gave this change its
own policy rows on row 2b's matrix, aligned token expiry on row 2b's `decision_expired`, and
replaced stale phase numbers with row names.
