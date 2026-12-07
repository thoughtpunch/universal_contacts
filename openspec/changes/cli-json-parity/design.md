# Design: CLI JSON parity

## Context

`agent-mcp-surface-v1` (9a) ships `mcp_contract.py` with one function per tool and no new CLI
verb. Today's CLI already has `resolve`, `show`, `history`, `merge`, `review` (interactive),
`explain`, `split`, `correct`, `export` and others. Earlier rows add owner commands: `decide`
(2b), `forget` (2c), promotion and `migrate origin` (3a), `changes baseline` (1b),
`enrich location` (5), `push` (W1–W3), `vault` (2b, 2c), `eval` (8a, 8b). Row 6 adds `vault encrypt|backup|restore|key` later
under the same group.

## Decisions

### D1. Verb map

| Tool | Verb | Note |
|---|---|---|
| `contacts_status` | `ucontacts status` | new |
| `contacts_resolve` | `ucontacts resolve` | reshaped: reference argument or `--name/--email/--phone/--handle/--org/--email-domain/--city`, `--include-phone-location`, `--limit`, `--field` |
| `contacts_get` | `ucontacts show` | reshaped: `--field`, `--field-limit`, `--as-of`, `--known-at` |
| `contacts_compare` | `ucontacts compare` | new |
| `contacts_history` | `ucontacts history` | reshaped |
| `contacts_changes` | `ucontacts changes list` | in row 1b's `changes` group |
| `contacts_review` | `ucontacts review list` | `review` becomes a group; bare `review` is today's interactive walk |
| `contacts_guide` | `ucontacts guide` | new |
| `contacts_observe` | `ucontacts observe` | new |
| `contacts_update` | `ucontacts update` | new |
| `contacts_decide` | `ucontacts review decide` | preview only |
| `contacts_merge` | `ucontacts preview merge` | preview only |
| `contacts_unmerge` | `ucontacts preview unmerge` | preview only |
| `contacts_forget` | `ucontacts preview forget` | preview only |

Each verb parses its options into the tool's arguments, calls the same `mcp_contract`
function, and prints the payload with `--json` or a per-surface human rendering without it.

### D2. Collision rule

A test walks the Click tree and fails when a parity verb shadows, renames or re-registers a
command an earlier row owns (`decide`, `forget`, promotion, `migrate origin`,
`changes baseline`, `enrich location`, `push`, `vault`, `eval`) or when two paths map to one
tool. `ucontacts decide <token>` is never a parity verb.

### D3. Principal and policy

Parity verbs run as an agent principal (`cli-agent`), exactly as the MCP server does, so the
JSON is equal: `update` and `observe` write `agent` claims, and the four privileged verbs print
the preview, `decision_token`, `expires_at` and `next_step` naming `ucontacts decide
<decision_token>`. This change registers their CLI rows on row 2b's matrix (read and observe
commit; review, merge and admin preview only). Owner actions keep their own commands.

### D4. Errors and exit codes

Errors print the tool's error object (row 2b's error table) on stderr with `--json`, and exit
2 invalid, 3 not found, 4 ambiguous, 5 stale/conflict/expired, 6 forbidden, 1 other.

### D5. `ucontacts schema --json`

Prints each tool's name, family, annotations, input and output schemas, and CLI command from
D1. `agent-packaging`'s drift test reads it.

## Review history (condensed)

| Finding | Response |
|---|---|
| agy 6 (`decide` collision) | D1 `review decide`; D2 collision test. |
| Codex 24 (duplicated presentation) | One `mcp_contract` payload; printers per surface. |
| agy 24 (drop 100% coverage) | Rejected: 100% line and branch coverage on new and changed modules. |

## Risks / Trade-offs

- Reshaping `resolve`, `show` and `history` changes their human output; `--json` is the stable
  contract and the release notes list the change.
