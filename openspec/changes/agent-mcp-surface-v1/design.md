# Design: agent-mcp-surface-v1

## Context

`mcp_server.py` registers 24 tools and two aliases on SDK 1.x `FastMCP`. Errors are a
`ToolError` carrying `review.error_payload(exc, "mcp")`. Merge, accept and undo already use
state-bound confirmation tokens, but an agent can preview and commit alone.

The engine verbs come from sibling changes and are not re-specified: `resolve`, `compare`,
`observe`, `how`, `why`, review tokens (`agent-identity-api`); `update_contact`, `get_card`,
`field_history`, `list_conflicts`, `promote_claim` (`contact-facts-ledger`); `person_id`,
redirects and `changes_since` (`stable-person-ids`); the authorization matrix, scoped tokens,
audit log and forget (`vault-security`); calibration status (`identity-eval-and-calibration`).
This change maps arguments, builds envelopes, enforces budgets and hands owner decisions to
the CLI. It holds no identity logic.

## Decisions

### D1. The fourteen tools

Annotations `ro/de/id/ow` = `readOnlyHint/destructiveHint/idempotentHint/openWorldHint`, all
four always set. Order is fixed. The full argument and result schemas are normative in the
spec delta; this table is the index.

| # | Tool | Family | ro/de/id/ow | Engine verb |
|---|---|---|---|---|
| 1 | `contacts_status` | read | T/F/T/F | health, owner, matrix |
| 2 | `contacts_resolve` | read | T/F/T/F | `resolve` |
| 3 | `contacts_get` | read | T/F/T/F | `get_card`, `list_conflicts` |
| 4 | `contacts_compare` | read | T/F/T/F | `compare`, `why` |
| 5 | `contacts_history` | read | T/F/T/F | `how`, `field_history`, merge log |
| 6 | `contacts_changes` | read | T/F/T/F | `changes_since` |
| 7 | `contacts_review` | read | T/F/T/F | review queue |
| 8 | `contacts_guide` | read | T/F/T/F | skill text |
| 9 | `contacts_observe` | observe | F/F/T/F | `observe` |
| 10 | `contacts_update` | observe | F/F/T/F | `update_contact` |
| 11 | `contacts_decide` | review | T/F/T/F; F/T/T/F when delegated | review accept/reject/defer, `not_same` |
| 12 | `contacts_merge` | merge | T/F/T/F; F/T/T/F when delegated | merge, veto override |
| 13 | `contacts_unmerge` | merge | T/F/T/F; F/T/T/F when delegated | undo, split by `record_keys` with claim allocation |
| 14 | `contacts_forget` | admin | T/F/T/F | forget (preview only) |

A preview-only tool changes no vault data (it mints a signed token and appends the audit row
`vault-security` requires), so it is annotated read-only. The admin family has only
`contacts_forget` over MCP: set owner, import, promote, unforget and address-book writeback
have no MCP tool in 1.0, so their matrix cells are unreachable here. The longest Claude Code
composite name, `mcp__plugin_universal-contacts_contacts__contacts_unmerge`, is 57 characters.

### D2. Old → new names (no aliases)

| Old (24 tools + 2 aliases) | New |
|---|---|
| `get_status` | `contacts_status` |
| `search_people`, `whois` | `contacts_resolve` |
| `get_person`, `list_identifiers` | `contacts_get` (`fields: ["identifiers"]`) |
| `explain_match` | `contacts_compare(candidate_id)` |
| `list_candidates`, `find_duplicates` | `contacts_review` (similar-name scan: CLI `ucontacts dupes`) |
| `accept_candidate`, `reject_candidate`, `merge`, `veto`, `assert_fact(not_same)` | `contacts_decide` preview → `ucontacts decide` |
| `propose_merge`, `merge_people` | `contacts_merge` preview → `ucontacts decide` |
| `preview_undo`, `undo_merge`, `split` | `contacts_unmerge` preview → `ucontacts decide` |
| `list_merges` | `contacts_history(kinds: ["merges"])` |
| `add_contact`, `add_identifier` | `contacts_observe` |
| `rename_person`, `remove_identifier`, `assert_fact(alias, relationship)` | `contacts_update` (agent claims) |
| `export`, `import`, `set_owner` | CLI only |

No aliases: they would double the catalogue and keep the agent-only commit path alive.

### D3. Owner decisions and delegation

A privileged preview calls the engine preview, which issues the signed preview token defined by
`agent-identity-api` (binding vault, principal, action, canonical payload, lineage revisions,
evidence, policy version and expiry; TTL and check order owned by `vault-security`). The tool
returns it as `decision_token` with `expires_at` and `next_step: "Ask the owner to run:
ucontacts decide <decision_token>"`. `ucontacts decide` is owned by `agent-identity-api`; this
change only hands off to it. No table is added here.

Delegation: `--delegate-review` and `--delegate-merge` (with the `--allow-*` flag and token the
matrix requires) let the same tool commit when called with `decision_token` and an
`idempotency_key`, recorded `decided_by: agent_delegated`, audited, undoable. There is no
`--delegate-admin`. Receipts are the `vault-security` receipt table.

Elicitation and MRTR are not an approval path in 1.0 (see Review responses).

### D4. Ordinary writes

`contacts_observe` and `contacts_update` write `agent` claims only (ROADMAP "Authority"):
observe may locate a person through an existing linkable key; new values gain no linking
authority until the owner runs `ucontacts promote <claim_id>`. `contacts_update` passes the
ledger's batch straight through: `changes[]` of `add|replace|retire|retract`,
`expected_revision` (required for `replace`, `retire`, `retract`), `source_note`,
`idempotency_key`, `dry_run` (the preview). No decision token: these are attributable agent
claims.

Idempotency: the one `vault-security` receipt table, keyed by vault, principal, operation and
key with a request digest; a retry is answered from it after the authority check and before any
freshness check.

### D5. Identity-only by default, explicit fields, bounded pages

A person summary is `person_id`, `display_name`, `redirected_from?`. Contact values (emails,
phones, handles, addresses, organization, title, dates, URLs) appear only when named in
`fields`; each selected field returns at most `field_limit` values (default 5, max 50) with a
per-field cursor. History is paged. `response_format: detailed` adds explanations and
provenance, not values.

### D6. Budgets

Measured twice per call: (a) the serialized JSON-RPC result (both `structuredContent` and its
text mirror) and (b) the payload each supported client presents to the model (Hermes, OpenClaw,
Claude Code, Codex rendering rules emulated in a test harness). Both ≤12,000 characters for
default arguments. Lists drop trailing items with `truncated: true` and a `next_cursor`; a
single object over budget drops explanations before candidates, then moves fields behind
cursors, and never drops `status`, `best` identity or `next_step`. Default `tools/list` ≤20 KB;
`instructions` ≤2,000 characters.

### D7. Cursors and the feed

All cursors use the signed codec owned by `stable-person-ids` (HMAC under `feed_meta.cursor_key`,
versioned, epoch-bound, filter-bound). `contacts_changes` accepts `cursor` or `after` (the
watermark from `ucontacts changes baseline`) and returns the engine page unchanged. To fit the
budget it asks the engine for a smaller `limit`; it never drops events from a page, so
`complete_through` and `next_cursor` always sit on the last delivered event.

### D8. Errors

`isError: true`, one text block ≤4,000 characters:
`{"error": {"code", "message", "details": {"user_action", "next_call"?, "candidates"?},
"retryable", "operation_may_have_completed"}}`. Codes and messages come from the
`vault-security` error mapping (fixed templates, no contact text); this change adds none. A test
enumerates every engine and vault error reachable from an MCP path and fails on an unmapped one.

### D8a. Review queue defaults

`contacts_review` always includes held cases (contested keys, bridge holds) and
`review_eligible` cases whatever their level; `min_level` filters only the rest, so a contested
pair reading `different` or a calibrated case below `0.20` is never hidden from the owner.

### D8b. Schemas imported from the engine

Argument and result schemas are generated from the engine models (`resolve`, `compare`,
`observe`, `update_contact`, `get_card`, `field_history`, `changes_since`, previews), so MCP
cannot drop an engine field: abstention candidates and `needed_to_disambiguate`, handle
`issuer`, observe `if_unmatched` with `held`/`not_found`, split `record_keys` with
`move_claims`/`keep_claims`. MCP adds only `content_warning`, `next_step`, `truncated` and field
cursors. Parity tests compare each MCP result with the engine call.

### D9. SDK v2

`MCPServer` from `mcp>=2.3,<3`, serving 2026-07-28 and earlier revisions. A spike confirms the
v2 names before the rewrite. No resources are registered.

### D10. CLI parity

Every tool has `ucontacts <verb> --json` calling the same `mcp_contract` function: `status`,
`resolve`, `show`, `compare`, `history`, `changes`, `review`, `guide`, `observe`, `update`,
`decide`, `merge`, `unmerge`, `forget` (the last four print the same preview and token; the
owner then runs `ucontacts decide <token>`). Errors print the same object with exit codes
2 invalid, 3 not found, 4 ambiguous, 5 stale/conflict/expired, 6 forbidden, 1 other.
`ucontacts schema --json` prints the catalogue. Human output is formatted per surface.

## Review responses

- **Codex 3** (agent supplies both halves): fixed by D3; the token-only privileged success
  scenario is removed.
- **Codex 12 / agy 13, 15** (tokens, expiry, idempotency): superseded by round 2; tokens,
  TTL and receipts are owned by `agent-identity-api` and `vault-security`.
- **Codex 13 / agy 1, 5** (dropped inputs and outcomes): the spec delta carries the typed
  attribute query, virtual compare, four resolve statuses, observe outcomes and `unapplied`,
  `as_of`/`known_at`/conflicts, `why`/`how`, calibration metadata, the full update batch, and
  `next_step`. Promotion is CLI-only (`ucontacts promote`), not an MCP `review` tool, because
  ROADMAP lists promote under `admin` and an agent must not grant its own claims authority.
- **Codex 19 / agy 14**: one codec, delivered-sequence `complete_through`, baseline via CLI (D7).
- **Codex 21 / agy 10**: this delta MODIFIES `mcp-server`, which exists only after ROADMAP step 0
  archives `add-read-only-mcp`; existing scenario names are kept; validator INFO about the
  missing target is expected until then and the archive rehearsal checks it.
- **Codex 23 / agy 27a**: D5, D6; MCP export and resources removed.
- **Codex 24** (duplicated presentation): partly rejected. The JSON payload is shared, not
  duplicated (one function, two printers); human output differs per surface, as suggested.
- **Codex 26 / agy 6b**: one field, `content_warning`; export `uid` is `urn:uuid:<person_id>`
  (export is CLI-only); Prior Art first.
- **agy 6a, c, d**: the matrix is `vault-security`'s; this change renders it. Unforget is an
  owner CLI action, not an MCP tool.
- **agy 29b**: count corrected to 24 + 2.
- **Rejected for 1.0: elicitation/MRTR as approval.** The server cannot verify that a human,
  not the agent, answered; OpenClaw shows forms only in an opt-in host and Hermes declines in
  unattended sessions. Owner CLI commit is the one verified path.

### Round 2 (verification review)

- **Codex 11, PARTIAL 14**: D8b; abstention returns candidates; parity scenarios added.
- **Codex 12**: D8a.
- **Codex 13**: no requirement that calibration be on `main` beyond the ROADMAP order (#5 before
  #6); the MCP stdio latency gate is the joint gate after #6 and #9.
- **Codex 10**: TTL, check order, error mapping and receipts are `vault-security`'s; the
  24-hour pending row and `pending_decisions` table are removed.
- **Codex 16/19**: D7, signed codec, `after` watermark, no event dropped for budget.
- **Codex 17**: writeback previews are CLI-only; no MCP tool.
- **agy 6**: the catalogue limits `admin` to the forget preview; other admin previews are
  unreachable over MCP.
- **PARTIAL 21**: tasks 0.1 makes archiving `add-read-only-mcp` first explicit; the strict
  validator's INFO about the missing `mcp-server` spec is expected until then.

## Risks / Trade-offs

- Owner must leave the chat to commit → `next_step` names the exact command; delegation exists.
- Identity-only defaults cost an extra call for values → the guide teaches `fields`.
- SDK v2 drift → spike first; pin `<3`.

## Migration Plan

One break; release notes carry D2; `ucontacts agent setup --check` flags old names.
