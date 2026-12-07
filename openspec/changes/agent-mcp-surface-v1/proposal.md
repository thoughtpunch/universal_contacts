# Proposal: agent-mcp-surface-v1

## Prior Art

**Reused:** the official MCP Python SDK v2 (MIT, 25,086★, v2.3.0 released 2026-10-02, checked
2026-12-07) for the server and its in-memory `Client` in tests; Click for the CLI; the engine
verbs of the sibling changes unchanged: `resolve`, `compare`, `observe`, `how`, `why` and
evidence-bound review tokens (`agent-identity-api`); `update_contact`, `get_card`,
`field_history`, `list_conflicts` (`contact-facts-ledger`); `person_id` and `changes_since`
with its cursor codec (`stable-person-ids`); the authorization matrix, scoped tokens and audit
log (`vault-security`); published calibration status (`identity-eval-and-calibration`).

**Reused as ideas** (research note *msgvault, Hermes, OpenClaw*, sections 1.3, 2.1, 3.1,
5.3–5.5, 6): msgvault's write families hidden from `tools/list`, `operation_may_have_completed`,
idempotency keys and "tool arguments are not human approval", and the warning of its 234 KB
catalogue; Anthropic's tool guidance (few consolidated tools, `response_format`, actionable
errors); measured client caps (OpenClaw 16k with head/tail truncation, Claude Code ~11k error
trim, OpenClaw's 2,000-character instructions cap, Hermes replaying only `readOnlyHint` tools);
the 2026-07-28 changelog (deterministic tool order, server-minted handles as arguments).

**Built, and why:** argument and result schemas that carry the engine contracts to an agent
within a 12,000-character budget, identity-only defaults, the owner-commit handoff
(`ucontacts decide <token>`), and the budget and parity tests. The SDK only registers tools.

## Why

The MCP server grew one tool per engine method: 24 tools plus two deprecated aliases, several
overlapping, none with `outputSchema`, offset paging, unbounded `find_duplicates` and `export`,
and token-only merges that an agent can complete alone. ROADMAP principle 6 and the release
gate ask for about fifteen tools and responses under 12,000 characters, and "Owner decisions
over MCP" requires that identity decisions be previewed by the agent and committed by the owner.

## What Changes

- **BREAKING, one clean break, no aliases.** Fourteen `contacts_*` tools replace all 26 names:
  - Q1 "Is this this person?": `contacts_resolve` (typed attribute query, four statuses),
    `contacts_get`.
  - Q2 "Are these two the same person?": `contacts_compare` (stored or virtual sides),
    `contacts_review`, `contacts_decide`, `contacts_merge`, `contacts_unmerge`.
  - Q3 "Update what we know": `contacts_observe`, `contacts_update` (the ledger's
    `add|replace|retire|retract` batch with compare-and-swap), `contacts_history` (merges,
    claims, field history), `contacts_forget`.
  - Shared: `contacts_status`, `contacts_changes`, `contacts_guide`.
  `set_owner`, `import`, `export` and claim promotion are CLI-only.
- **Owner decisions.** `contacts_decide`, `contacts_merge`, `contacts_unmerge` and
  `contacts_forget` return a preview and the engine's signed token (TTL owned by
  `vault-security`); the owner commits with
  `ucontacts decide <token>`. A per-family delegation flag lets the agent commit review and
  merge decisions, recorded `decided_by: agent_delegated`. Forget is never delegable.
  `contacts_observe` and `contacts_update` write `agent` claims only and need no owner step.
- **Families and authorization** follow the one matrix in `vault-security`; this change
  renders it into `tools/list`.
- **Schemas**: one argument and result schema per tool in the spec delta, all four annotation
  hints explicit, `structuredContent` mirrored as text, `content_warning` on contact text.
- **Budgets**: the serialized response and the payload each supported client shows the model
  stay ≤12,000 characters by default; default `tools/list` ≤20 KB; `instructions` ≤2,000
  characters. Results are identity-only by default; contact values need explicit `fields`
  and come in bounded pages.
- **Errors** with stable codes and a `user_action` naming the next call.
- **Cursors** use the engine's one signed codec; `contacts_changes` passes the feed through and
  never drops events to fit the budget.
- **Wire schemas** are generated from the engine models, so no engine field or outcome is lost.
- **SDK v2** (`mcp>=2.3,<3`), **CLI parity** (`ucontacts <verb> --json`), `ucontacts schema --json`.

## Capabilities

### New Capabilities
- None.

### Modified Capabilities
- `mcp-server` (created by archiving `add-read-only-mcp`, ROADMAP step 0): the 1.0 surface.

## Impact

`mcp_server.py` rewritten as an adapter; new `mcp_contract.py`;
new and reshaped CLI verbs; `mcp>=2.3,<3`. Every client that names old tools breaks once.
ROADMAP #6: after `vault-security` (#2), `agent-identity-api` (#4) and
`identity-eval-and-calibration` (#5). The MCP stdio latency gate is a joint gate after #6 and #9.

## Out of scope

Engine behaviour of the verbs above; the authorization matrix itself; MCP export and resource
templates (cut from 1.0); elicitation or MRTR as an approval path; HTTP transport.

## Open questions

1. Server name `contacts` depends on ROADMAP owner decision 1.
2. Which families, if any, are delegated by default (ROADMAP owner decision 4; proposed none).
