## 0. Preconditions

- [ ] 0.1 `add-read-only-mcp` archived and synced by `0b close-out` so `openspec/specs/mcp-server/spec.md` exists; until then `openspec validate --strict` reports the expected INFO that this delta's MODIFIED/REMOVED target is missing. Confirm in the ordered archive rehearsal that this change archives cleanly
- [ ] 0.2 `staged-rebuild-and-feed`, `vault-authorization-and-receipts`, `vault-forget-erasure`, `contact-facts-core`, `location-enrichment`, `agent-identity-api` and `identity-eval-and-calibration` archived (engine verbs, read model, codec, matrix, tokens, `pending_decisions`, `ucontacts decide`, error table, receipts, calibration status). No later row is a precondition
- [ ] 0.3 Client-rendering investigation: verify and record in `design.md` D6, at named client versions, what Hermes, OpenClaw, Claude Code and Codex forward to the model (truncation rules, error trims, instructions caps, which tools are replayed); this feeds task 5.2

## 1. SDK v2

- [ ] 1.1 Spike on `mcp==2.3.*`: `MCPServer` names for annotations, `outputSchema`/`structuredContent`, `instructions`, protocol negotiation; record in `design.md` D9
- [ ] 1.2 Pin `mcp>=2.3,<3`; refresh `uv.lock`; test a 2025-06-18 client and a 2026-07-28 client get the same `contacts_status`

## 2. Contract module

- [ ] 2.1 `mcp_contract.py`: one function per tool (also used by `cli-json-parity`); input/output schemas generated from the engine models plus the envelope fields; person summaries; `fields`/`field_limit`/per-field cursors; `content_warning`
- [ ] 2.2 Cursors through row 1b's signed codec; tests for walk-to-end, cross-tool reuse, tampered, `after` watermark, and a budget-shortened feed page that resumes at the next event
- [ ] 2.3 Budget guard per D6 (lists, single objects, never-dropped keys); tests
- [ ] 2.4 Error envelope over row 2b's error table; a test that enumerates every engine and vault error reachable from MCP; tests for `ambiguous` (≤5), forgotten-equals-unknown, 4,000-character cap, no contact text, `operation_may_have_completed`
- [ ] 2.5 Output schemas for all fourteen tools; a test validating every success result and its text mirror

## 3. Tools

- [ ] 3.1 Read tools with a test per branch: resolve (reference, attribute query incl. `city`, `include_phone_location`, four statuses, `invalid_query`, calibrated/uncalibrated), get (identity-only default, fields incl. `location` and `phone_location`, `as_of`, `known_at`, conflicts, redirect, forgotten), compare (candidate, stored pair, virtual side, `include_phone_location`, `not_merged_because`), history (merges, claims, field history, paging), changes (passthrough, baseline watermark, `invalid_cursor`), review, guide, status
- [ ] 3.2 `contacts_observe`: six statuses, `if_unmatched` return/create, `unapplied`, agent claims without linking authority, idempotent replay, `idempotency_key_reused`
- [ ] 3.3 `contacts_update`: batch ops, dry run, CAS `revision_conflict`, missing revision, `outranked`, redirect, replay, `idempotency_key_reused`
- [ ] 3.4 The four privileged preview tools over the engine previews; `expires_at` from row 2b's TTL; test that a call with the token commits nothing without delegation; split by `record_keys` with `move_claims`/`keep_claims` and `split_allocation_required`
- [ ] 3.5 End-to-end test: MCP preview → row 2b's `ucontacts decide <token>` commits with `decided_by: owner`; expired token → `decision_expired`
- [ ] 3.6 `--delegate-review`, `--delegate-merge`: commit path, `decided_by: agent_delegated`, undoable, receipt replay; usage error for `--delegate-admin`
- [ ] 3.7 Parity tests MCP vs engine: resolve abstention with candidates and `needed_to_disambiguate`, `phone_location` matched field with the opt-in, handle `issuer`, observe `held` and `not_found` with `if_unmatched: return`, compare `held`, split allocation
- [ ] 3.8 `contacts_review` default page includes held and `review_eligible` cases whatever their level; test with a contested `different` pair
- [ ] 3.9 Location: `phone_location` values carry `label: "area code suggests"` and the source phone `claim_id`; `best_location` never presents a `phone_location` as stated; test no MCP tool promotes a claim
- [ ] 3.10 Annotations per mode; `instructions`; no resources registered

## 4. Families and policy rows

- [ ] 4.1 Add the catalogue's MCP rows to row 2b's matrix and remove the 24 retired tools' rows; parity test matrix MCP rows = catalogue
- [ ] 4.2 Flags rendered through the matrix; test `tools/list` equals the callable set for every accepted combination; `--read-only` conflicts
- [ ] 4.3 Remove all 24 old tools and both aliases; test none is listed or callable

## 5. Guide and budget tests

- [ ] 5.1 Canonical guide sections in `universal_contacts/guide/*.md` (incl. `location`, mandatory sentences, old→new table); `contacts_guide` serves them
- [ ] 5.2 Client-rendering harness for Hermes, OpenClaw, Claude Code and Codex from task 0.3; synthetic 5,000-person fixture with maximum-length fields (`example.com`, `+1 555 01xx`) and one 200-number person; test serialized and model-facing payloads ≤12,000 for every tool
- [ ] 5.3 Test default `tools/list` ≤20,000 bytes, `instructions` ≤2,000 characters, name rules, composite names ≤64, deterministic order

## 6. Coverage and docs

- [ ] 6.1 100% line and branch coverage of new and changed modules (`mcp_server.py`, `mcp_contract.py`, `guide/`)
- [ ] 6.2 README MCP section: tools by question, families and delegation, owner commit with `ucontacts decide`, location fields, budgets, errors, old→new table
- [ ] 6.3 AGENTS.md layout entry; release notes with the breaking change
- [ ] 6.4 `openspec validate --all --strict` passes
