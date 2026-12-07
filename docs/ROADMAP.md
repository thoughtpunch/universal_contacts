# Roadmap to 1.0: the contacts vault for agents

**Goal:** the best identity searcher, linker and fact-rememberer for agents in the world.

Universal Contacts 1.0 is to people what msgvault is to messages: a local-first vault that
agents such as Hermes, OpenClaw, Claude Code and Codex consult and update. It answers three
questions that no agent memory system answers well today:

1. **"Is this this person?"** Given a handle, an address, a name or a partial description,
   which person in the vault is it, how sure are we, and why?
2. **"Are these two the same person? How confident?"** A calibrated answer with reasons for
   and against, which abstains when the evidence is too thin.
3. **"Update what we know about this person's contact data."** Record a new number, a new
   employer or a retired address with its source and the time it was true, never losing the
   old value and never letting an agent's guess override what the owner said.

It is **not a CRM**. It stores who a person is and how to reach them: names, identifiers,
handles, organisation and title, addresses, dates, URLs and owner-stated relationships
that bear on identity. It does not store interactions, notes, deals, tasks, cadence or
scores. Those belong in a consumer (Hermes memory, a CRM, OpenClaw Knowledge) that keys its
rows on our stable person ID. We can power CRM-like uses and identity mapping. We are not
one.

## Roles

| Role | What it means here | 1.0 change |
|---|---|---|
| Identity searcher | `resolve` and `search` find the person behind any reference, ranked, with a match level, a probability and a reason | `agent-identity-api` |
| Linker | `observe` links new evidence to a person; hard identifiers link, everything else is a reviewed candidate | `agent-identity-api` |
| De-duper | Fellegi–Sunter review queue with evidence-bound review tokens, veto, undo, split | `agent-identity-api`, existing scorer |
| Source of truth | Stable person IDs that survive merge, undo, split and rebuild; a change feed downstream stores follow | `stable-person-ids` |
| Fact-rememberer | Contact facts stored as sourced claims with valid time and recorded time; survivorship decides the card | `contact-facts-ledger` |
| Librarian | Provenance for every value, `history` for every person, audits, and an evaluation set that proves accuracy | `identity-eval-and-calibration` |
| Exporter | vCard 4.0, JSContact, CSV, JSON; CardDAV write-back; ID maps for Honcho, OpenClaw Knowledge, msgvault | `source-adapters-v1`, `agent-packaging` |

## Prior art: what we reuse and what we build

The research behind this section is summarised in [research notes](#research-notes).

**Reused, unchanged:** the official MCP Python SDK; Click; python-phonenumbers;
email-validator; nameparser; nicknames; RapidFuzz; vobject; SQLite with FTS5.

**Reused as ideas, not code:**

- **msgvault** (2.2k★, MIT): observed identifiers kept apart from curated people; "names
  alone never combine people"; review tokens bound to an evidence snapshot; merge with
  revisions and idempotency keys; retired UIDs that redirect; write families that are off by
  default and hidden until enabled; an opaque-cursor change feed with `has_more` and
  `complete_through`; `operation_may_have_completed`; skills installed with a generation
  marker and a CI drift test.
- **Senzing**: `why`/`how` explanations, a match key such as `+EMAIL+NAME-PHONE`, a small
  closed set of match levels, demoting identifiers shared by many people, search by
  attributes, and what-if resolution of a record that is never stored.
- **Graphiti (Zep)**: bitemporal facts (when it was true, when we learned it) and
  invalidation instead of deletion.
- **Reltio / MDM practice**: merged-away IDs redirect to the survivor and are never reused;
  scores order the queue, rules decide merges; per-field survivorship.
- **JSContact (RFC 9553, updated by RFC 9982)**: the export and wire shape for a contact card.
- **Binette et al. (2024)** and B-cubed metrics: how to evaluate entity resolution from a
  sample of resolved people.
- **Agent Plugins v1.0.0 and agentskills.io**: one package installs in Hermes and OpenClaw.

**Not adopted:** Splink (measured: slower ingest, +195 MB, no accuracy gain at a few thousand
people; see the closed `feat/splink-linkage` experiment). Senzing (proprietary, 500-record
cap without a licence). Any LLM-decided merge: an LLM may propose, never merge.

**Built here, because nothing else does it:** a person-identity layer for agents that
combines hard-identifier linking, a calibrated and explainable same-person probability that
can abstain, reversible merges with vetoes, owner assertions that outrank inference,
field-level provenance with valid time, forget that survives re-import, stable IDs with a
change feed, and an MCP surface small enough for an agent's context. The research found no
open project with this combination, and no benchmark that measures person-identity accuracy;
we build that benchmark too.

## Principles

1. **Never guess a merge.** Only a valid, unambiguous hard identifier or an owner decision
   merges. Everything else is a ranked, explained candidate.
2. **Abstain out loud.** "Not enough evidence" is an answer with its own level, not a low
   score.
3. **Owner beats source beats agent beats inference.** An agent's write is a sourced claim;
   it never silently overrides what the owner said.
4. **Nothing is lost.** Values are superseded or retracted, never overwritten. Merges are
   undoable. A forgotten person stays forgotten across re-import.
5. **Stable IDs.** A person ID handed to an agent keeps working: after a merge it redirects,
   after a rebuild it is the same ID.
6. **Small surface.** About fifteen tools, responses under 12,000 characters, cursors for the
   rest.
7. **Contact text is untrusted.** Names and notes can carry prompt injection. Tool output
   says so; the skill says so.
8. **Local and private.** Encrypted at rest, no network unless a source needs it, aggregates
   only in logs.
9. **Earn complexity.** Each change states the agent question it serves. Anything that does
   not serve the three questions waits until after 1.0.

## Shared vocabulary (every 1.0 change uses these exact terms)

### Person ID
`person_id`: an opaque, stable string (UUID v7 form), also used as the vCard and JSContact
`uid`. A merged-away `person_id` resolves to its survivor with `redirected_from`. A forgotten
`person_id` resolves exactly like an unknown one.

### Match level
A closed set, returned by `resolve`, `compare` and the review queue:

| Level | Meaning | Basis |
|---|---|---|
| `same` | Already one person, or the owner said so | `identifier`, `owner` |
| `likely_same` | Probability ≥ 0.95, not yet merged | `scored` |
| `possibly_same` | 0.20 ≤ probability < 0.95 | `scored` |
| `unlikely_same` | Probability < 0.20 with some shared evidence | `scored` |
| `different` | The owner vetoed the pair, or a hard identifier conflicts | `owner`, `conflict` |
| `insufficient_evidence` | Nothing beyond a common name or a first name | `insufficient` |

The numeric thresholds are the scorer's existing review bands and are tuned only through
`identity-eval-and-calibration`. `probability` is the calibrated posterior and is `null`
when the basis is not `scored`.

### Explanation
Every answer about identity carries `match_key` (Senzing-style, e.g. `+EMAIL+NAME-PHONE`),
`reasons_for`, `reasons_against` (plain sentences) and `basis`.

### Claim
A contact fact: `{claim_id, person_id, field, value, source, asserted_by, valid_from,
valid_to, recorded_at, retracted_at, supersedes}`. `asserted_by` is one of `owner`,
`source`, `agent`, `inferred`. The person card is a projection of active claims under the
survivorship policy.

### Change event
One feed for downstream stores: `merged`, `unmerged`, `split`, `forgotten`, `claim_changed`,
`person_created`. Opaque cursor, `has_more`, `complete_through`; `invalid_cursor` means
restart from zero.

### Write families and scopes
`read` (always), `observe` (add evidence and agent claims), `review` (accept/reject queue
items), `merge` (merge, split, undo), `admin` (forget, set owner, import). Families other
than `read` and `observe` are off by default on MCP and hidden from `tools/list` until
enabled.

## Changes and order

```
stable-person-ids ──┬── agent-identity-api ──┬── agent-mcp-surface-v1 ── agent-packaging
                    │                        │
contact-facts-ledger┘                        └── identity-eval-and-calibration
vault-security (independent)          source-adapters-v1 (after contact-facts-ledger)
```

| # | Change | Answers | Depends on |
|---|---|---|---|
| 0 | Close out current work: archive `probabilistic-matching` and `add-read-only-mcp`; owner decision on `merge-provenance-undo` 1.1; replace `add-universal-source-adapters` with `source-adapters-v1` | — | — |
| 1 | `stable-person-ids` | Source of truth | — |
| 2 | `contact-facts-ledger` | Q3, fact-rememberer | 1 |
| 3 | `agent-identity-api` | Q1, Q2, linker | 1, 2 |
| 4 | `agent-mcp-surface-v1` | All three, for agents | 3 |
| 5 | `identity-eval-and-calibration` | How confident, proven | 3 |
| 6 | `vault-security` | Vault | — |
| 7 | `source-adapters-v1` | Exporter, more evidence | 2 |
| 8 | `agent-packaging` | Hermes, OpenClaw, Claude Code, Codex | 4 |

## 1.0 release gate

1.0 ships when all of these hold, measured at a named commit:

- The eight changes above are archived and their specs synced.
- On the synthetic benchmark: automatic merges have pairwise precision ≥ 0.999; `resolve`
  returns the right person first for ≥ 0.98 of answerable queries and abstains on ≥ 0.95 of
  unanswerable ones; expected calibration error of `probability` ≤ 0.05.
- On the owner's own audited sample (kept outside the repo): the same metrics are reported,
  aggregates only.
- A person ID survives merge, undo, split and rebuild in an end-to-end test.
- Every default MCP response is under 12,000 characters; the default `tools/list` is under
  20 KB.
- `hermes`, `openclaw` and `claude` each install the package with one command and answer
  the three questions in a scripted session.
- The store is encrypted at rest by default; a plaintext store is migrated by one command.
- 100% line and branch coverage; `openspec validate --all --strict` passes.

## After 1.0 (not now)

Locale-aware nicknames (Spanish and Portuguese diminutives), CRM adapters (HubSpot,
Salesforce, Twenty, Monica), Signal and Telegram, Microsoft Graph, active learning that
re-estimates match weights from review decisions, an HTTP transport beyond loopback, and an
optional LLM adjudicator that proposes but never decides.

## Open owner decisions

1. Product name for 1.0 (keep "Universal Contacts", or "contacts vault"), CLI name, and MCP
   server name (`contacts` proposed).
2. Whether agent writes through MCP with client confirmation count as `owner` or `agent`
   claims (proposed: `agent`, promoted to `owner` only by an explicit owner action).
3. `merge-provenance-undo` task 1.1: keep all merge events through a projection reset
   (implemented) — confirm.
4. The parked stricter rule on branch `fix/ingest-hardening-review3-full` (never auto-merge a
   record that bridges two people through different keys).

## Research notes

Three research passes on 2026-12-07 ([msgvault, Hermes, OpenClaw](research/2026-12-07-msgvault-hermes-openclaw.md); [agent memory](research/2026-12-07-agent-memory-systems.md); [entity resolution and standards](research/2026-12-07-entity-resolution-and-standards.md)) covered msgvault, Hermes Agent and OpenClaw
integration; agent memory systems (Graphiti, Mem0, Letta, Cognee, Supermemory, the MCP
memory server, GraphRAG, neo4j agent-memory); and entity-resolution products and standards
(Senzing, Tilores, AWS Entity Resolution, Reltio, Amperity, vCard 4.0, JSContact, CardDAV,
PROV-O, SQLCipher, ER evaluation). Findings that shaped a change are cited in that change's
proposal under "Prior art".
