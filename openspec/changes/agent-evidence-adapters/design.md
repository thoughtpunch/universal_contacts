# Design: Agent evidence adapters (row 4b)

## Context

Row 4a ships the adapter contract and the trusted sources. Row 7b ships `observe`, which
locates a person by a linkable key the person holds, stores new values as `agent` Claims with
no tenure, keeps display names as candidates, and holds a record that bridges two people. This
row adds the two agent-authority sources on top of both.

## Goals / Non-Goals

**Goals:** msgvault and pushed agent evidence that never links on its own.

**Non-Goals:** any write to msgvault; background sync; downstream ID maps.

## Decisions

### 1. Manifests

| Adapter | `source` | `authority` | `card_id` |
|---|---|---|---|
| msgvault | `msgvault` | agent | profile vCard UID, or `participant:<id>` |
| JSONL push | `push:<tool>` | agent | content hash of the line |

`trust_rank` does not apply to agent tier (survivorship ranks tier first).

### 2. msgvault

- **Version gate.** `GET /api/v1/health` must report an `api_schema_version` at or above the
  pinned minimum; otherwise `ProviderUnavailableError` with an upgrade `user_action`.
- **Credentials.** The API key comes from `SecretStore`; `check_health` returns `unauthorized`
  naming the variable before any request. The base URL defaults to loopback.
- **Profiles.** `GET /api/v1/people/directory`, paged. **Participants** through the route
  pinned in task 1.2.
- **Each record** goes to `observe` with `source = msgvault`: locate by an existing linkable
  key; new values become `agent` Claims; display names are candidates; a two-person record is
  held. The database is never opened.

### 3. JSONL push format (`uc.identity-signal/1`)

```json
{"schema":"uc.identity-signal/1","source":"push:hermes","observed_at":"2026-12-07T10:00:00Z",
 "identifiers":[{"type":"email","value":"carol@example.com"}],
 "display_name":"Carol","context":"Hermes gateway"}
```

- **Validation.** `type` is an `IdentifierType`; `source` matches `push:[a-z0-9_.-]{1,48}`;
  `observed_at` is timezone-aware; unknown keys, including `is_self`, are refused; errors name
  the line number and field, never the value.
- **Applying.** Preview by default (would-locate, would-create, held, errors); `--yes` applies.
  Each line goes through `observe`. Re-pushing the same file is idempotent.
  `docs/signals-jsonl.md` documents the format with a JSON Schema.

## Review responses (condensed, carried from `source-adapters-v1`)

| Finding | Response |
|---|---|
| Codex 1 — agent evidence gains authority through JSONL and msgvault | §1 `authority = agent`; §2 and §3 route through `observe`. |
| Codex 2 — a single record fuses two people | `observe` holds bridges. |
| **Order review 2026-12-07** — Codex 2, agy 4: these adapters need row 7b, which needs row 5, which needs row 4a | Split out of row 4a; this row depends on rows 4a and 7b. |

## Risks / Trade-offs

- **msgvault API drift.** The version gate fails closed with an upgrade instruction rather than
  ingesting a misread shape.
