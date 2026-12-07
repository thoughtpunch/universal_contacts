# Proposal: CLI JSON parity (`cli-json-parity`)

Roadmap row **9b**. Depends on `agent-mcp-surface-v1` (9a) only.

## Prior Art

**Reused:** Click and its `CliRunner`; `mcp_contract.py` from `agent-mcp-surface-v1` (one
function per tool, schemas generated from the engine); row 2b's policy matrix (CLI surface),
error table and `ucontacts decide <token>`. **Ideas:** gogcli and msgvault keep every agent
operation reachable from a shell with the same JSON as the server
([msgvault notes](../../../docs/research/2026-12-07-msgvault-hermes-openclaw.md) §1.4).

**Built, and why:** thin Click printers over the contract functions, the verb map, the
collision rule and the parity tests. No library maps an MCP catalogue onto an existing Click
tree.

## Why

Some agents run shell commands but not MCP servers, and every skill example must be runnable
both ways (`agent-packaging`'s drift test pairs them). Without one verb per tool returning the
same JSON, the skill and the server drift. The earlier draft overloaded `ucontacts decide` as
the parity verb for `contacts_decide`, colliding with row 2b's owner commit command.

## What Changes

- **One verb per tool**, each `--json` output equal to the tool's `structuredContent`:
  `status`, `resolve`, `show`, `compare`, `history`, `changes list`, `review list`, `guide`,
  `observe`, `update`, `review decide`, `preview merge`, `preview unmerge`, `preview forget`.
- **No collisions**: `decide` (row 2b), `forget` (row 2c), promotion and `migrate origin`
  (row 3a), `changes baseline` (row 1b), `enrich location` (row 5), `push` (rows W1–W3),
  `vault` (rows 2b, 2c) and `eval` (rows 8a, 8b) keep their owners; `review` becomes a group whose
  bare form is today's interactive review.
- **Agent principal**: parity verbs act as an agent, like the MCP server; `update` and
  `observe` write `agent` claims, and the privileged verbs only preview. The owner still
  commits with `ucontacts decide <token>` and corrects with `ucontacts correct`.
- **CLI policy rows** for the parity verbs on row 2b's matrix.
- **Errors**: the tool's error object with stable exit codes.
- **`ucontacts schema --json`**: the catalogue with each tool's CLI command.

## Capabilities

### New Capabilities
- `cli-contract`: CLI parity with the MCP catalogue.

## Impact

`cli.py` (new verbs and groups, reshaped `resolve`, `show`, `history`, `review`). No engine or
MCP change.

## Out of scope

The MCP tools (`agent-mcp-surface-v1`); the skill and drift test (`agent-packaging`); owner
commands of earlier rows.

## Review history (condensed)

Split out of `agent-mcp-surface-v1` on 2026-12-07 after the Codex and agy order review (agy 6:
"`ucontacts decide` overloaded as the CLI parity verb for `contacts_decide`; rename the
colliding verbs (`ucontacts review decide`)"). Codex 24 (duplicated presentation) carried
over: one payload function, printers per surface.
