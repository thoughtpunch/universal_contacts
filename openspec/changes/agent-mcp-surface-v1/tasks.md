## 0. Preconditions

- [ ] 0.1 ROADMAP step 0 done: `add-read-only-mcp` archived so `openspec/specs/mcp-server/spec.md` exists (this delta MODIFIES and REMOVES requirements in it); run the ordered archive rehearsal through this change
- [ ] 0.2 Engine verbs on `main`: `resolve`, `compare`, `observe`, `how`, `why`, review tokens (`agent-identity-api`); `update_contact`, `get_card`, `field_history`, `list_conflicts`, `promote_claim`, receipt store (`contact-facts-ledger`); `changes_since` and its cursor codec (`stable-person-ids`); the authorization matrix and audit log (`vault-security`); calibration status (`identity-eval-and-calibration`)

## 1. SDK v2

- [ ] 1.1 Spike on `mcp==2.3.*`: `MCPServer` names for annotations, `outputSchema`/`structuredContent`, `instructions`, protocol negotiation; record in `design.md` D9
- [ ] 1.2 Pin `mcp>=2.3,<3`; refresh `uv.lock`; test a 2025-06-18 client and a 2026-07-28 client get the same `contacts_status`

## 2. Contract module

- [ ] 2.1 `mcp_contract.py`: one function per tool shared by MCP and CLI; person summaries; `fields`/`field_limit`/per-field cursors; `content_warning`
- [ ] 2.2 Cursors through the `stable-person-ids` codec with scope and filter digest; tests for walk-to-end, cross-tool reuse, malformed
- [ ] 2.3 Budget guard per D6 (lists, single objects, never-dropped keys); tests
- [ ] 2.4 Error table (16 codes) with a test that enumerates every engine error code; tests for `ambiguous` (≤5), forgotten-equals-unknown, 4,000-character cap, no contact text in errors, `operation_may_have_completed`
- [ ] 2.5 Output schemas for all fourteen tools; a test validating every success result and its text mirror

## 3. Tools

- [ ] 3.1 Read tools with a test per branch: resolve (reference, attribute query, four statuses, `invalid_query`, calibrated/uncalibrated), get (identity-only default, fields, `as_of`, `known_at`, conflicts, redirect, forgotten), compare (candidate, stored pair, virtual side, `not_merged_because`), history (merges, claims, field history, paging), changes (passthrough, baseline watermark, `invalid_cursor`), review, guide, status
- [ ] 3.2 `contacts_observe`: four statuses, `unapplied`, `person_exists`, agent claims without linking authority, idempotent replay, `idempotency_key_reused`
- [ ] 3.3 `contacts_update`: batch ops, dry run, CAS `revision_conflict`, missing revision, `outranked`, redirect, replay, `idempotency_key_reused`
- [ ] 3.4 `pending_decisions` table (additive, encrypted with the store, purged by forget) and the four privileged preview tools; test that a second call with the token commits nothing without delegation
- [ ] 3.5 `ucontacts decide <token> [--yes]` and `decide --list`: matrix re-check (expired, revoked token), engine token re-check under `BEGIN IMMEDIATE`, `stale_review`, `decision_expired`, `decision_unknown`, `decided_by: owner`
- [ ] 3.6 `--delegate-review`, `--delegate-merge`: commit path, `decided_by: agent_delegated` in audit and event, undoable, receipt-before-freshness on retry; usage error for `--delegate-admin`
- [ ] 3.7 `ucontacts promote <claim_id>` wiring to `promote_claim` (owner CLI only); test no MCP tool promotes
- [ ] 3.8 Annotations per mode; `instructions`; no resources registered

## 4. Families

- [ ] 4.1 Flags rendered through the `vault-security` matrix; test `tools/list` equals the callable set for every accepted combination; `--read-only` conflicts
- [ ] 4.2 Remove all 24 old tools and both aliases; test none is listed or callable

## 5. Budget tests

- [ ] 5.1 Synthetic 5,000-person fixture with maximum-length fields (`example.com`, `+1 555 01xx`) and one 200-number person
- [ ] 5.2 Client-rendering harness for Hermes, OpenClaw, Claude Code and Codex (what each forwards to the model); test serialized and model-facing payloads ≤12,000 for every tool
- [ ] 5.3 Test default `tools/list` ≤20,000 bytes, `instructions` ≤2,000 characters, name rules, composite names ≤64, deterministic order

## 6. CLI parity

- [ ] 6.1 Verbs `status`, `resolve`, `show`, `compare`, `history`, `changes`, `review`, `guide`, `observe`, `update`, `decide`, `merge`, `unmerge`, `forget` call the contract functions with `--json`; human output per surface
- [ ] 6.2 Exit codes and JSON errors; `ucontacts schema --json`
- [ ] 6.3 Parity test per tool and per error code

## 7. Coverage and docs

- [ ] 7.1 100% line and branch coverage for `mcp_server.py`, `mcp_contract.py`, `pending_decisions` and the new CLI verbs
- [ ] 7.2 README MCP section: tools by question, families and delegation, owner commit with `ucontacts decide`, budgets, errors, old→new table
- [ ] 7.3 AGENTS.md layout entry; release notes with the breaking change
- [ ] 7.4 `openspec validate --all --strict` passes
