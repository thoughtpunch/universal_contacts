# Proposal: Contact facts ledger (`contact-facts-ledger`)

## Prior Art

**Reused from this repository:**
- The time-sliced `identifiers` table stays the one linking index; its tenure triggers are
  unchanged.
- `normalization.is_usable_key`, `normalize_email`, `normalize_phone_e164` and
  `schemas.name_utils.is_role_address`.
- `vault-security`'s single `operation_receipts` table for idempotency.
- `corrections` as the audit log.
- `merge_candidates` and `matching.py` for review.
- The `person_id_registry`, its `contact_revision`, merge lineage and split allocation from
  `stable-person-ids`.

**Reused as ideas** (see [entity resolution](../../../docs/research/2026-12-07-entity-resolution-and-standards.md) §3, [agent memory](../../../docs/research/2026-12-07-agent-memory-systems.md) §1, [msgvault](../../../docs/research/2026-12-07-msgvault-hermes-openclaw.md) §1.2–1.3):
- Graphiti's bitemporal facts, where a fact is invalidated rather than deleted.
- Informatica and Reltio per-field survivorship by trust rank.
- vCard `PID`/`CLIENTPIDMAP` and JSContact 2.0 (RFC 9553, updated by RFC 9982).
- msgvault's `etag`/`revision`, idempotency keys and `operation_may_have_completed`.

**Built here, and why:**
- The `claims` table and its survivorship rules. XTDB is overkill, and no library encodes
  "owner > source > agent > inferred".
- A small vCard 4.0 reader and writer. vobject targets vCard 3.0 (RFC 2426) and cannot emit
  `PID`/`CLIENTPIDMAP`, `ANNIVERSARY` or `SOCIALPROFILE`, and its 4.0 parsing has no
  provenance round-trip guarantee; it stays only as the 3.0 parser.
- A JSContact converter. No maintained Python library exists.

**Why a new table, not `identifiers` or `corrections`:**
- `identifiers` allows one open holder per value, which is correct for linking. But colleagues
  share an employer and families share an address. Today the second colleague's `org` is
  dropped (`resolution.py`: "a soft key held by someone else cannot be stored on the new
  person").
- `corrections` is an action log. It has no valid time and no state per value.

## Why

This change answers roadmap question 3, **"Update what we know about this person's contact
data,"** and fills the **fact-rememberer** role. Today:
- `correct_person` overwrites the name;
- addresses, birthdays and nicknames are not stored at all;
- nothing records who said a value, when it was true, or whether an agent guessed it.

This is not a CRM.

## What Changes

- **Claims.** A `claims` ledger of Claims (roadmap vocabulary) keyed to
  `person_id_registry(person_id)`, so a rebuild cannot delete or break them. Fields form a
  closed set. A Claim's `kind` is `assert` or `deny`.
- **Authority comes from the ingestion boundary**, as the roadmap's Authority rule defines it:
  - `owner` is the owner;
  - `source` is a trusted, owner-configured address book;
  - `agent` covers `observe`, agent JSONL, msgvault and MCP `update`;
  - `inferred` comes from rules.
  Only owner Claims and source Claims on a *linkable* key hold tenures in `identifiers`. Agent
  Claims never do until the owner promotes them with the CLI `promote` command (`admin`
  family).
- **Linkable-key validation lives at this boundary.** Placeholder or truncated values are
  stored as evidence only and never become hard keys. Examples are a bare `linkedin.com/in`,
  `/groups`, `/company`, `/profile/view`, old `/pub/` URLs, and role mailboxes.
- **Bitemporal reads in a fixed order:**
  1. visibility at `known_at`;
  2. lineage and split allocations at `known_at`;
  3. applicability at `as_of`;
  4. supersession among applicable statements only;
  5. rank, where an explicit denial or retirement masks lower tiers from its effective date.
  Then `get_card(as_of, known_at)` and `field_history` read from that.
- **One holder rule (owned here per the ROADMAP).** `key_status` counts claimants for an
  issuer-qualified link key before any tenure exists: `shared` (three or more, or owner-marked),
  `held`, `contested` (two), or `unheld`. `identifiers` stores only `held` runs, recomputed in
  the same transaction as every transition, so the card, lookup, scoring and replay agree. A
  tenant-scoped handle without an issuer fails closed.
- **`update_contact`** takes `add|replace|retire|retract` batches with atomic apply,
  `expected_revision` (ETag), `dry_run` and `operation_may_have_completed`. Receipts go to
  `vault-security`'s `operation_receipts`; the ETag uses the registry's `contact_revision`.
- **A conflicting hard identifier never merges.** It returns a conflict and queues a review
  candidate.
- **Forget.** The ledger contributes its stores to the single forget cascade in
  `vault-security`: claims, allocations and inbound relationship claims.
- **Backfill never raises authority.** Each legacy row's tier comes from its recovered
  principal; legacy MCP writes become `agent`; unknown-origin rows become non-linking evidence
  until the owner decides them through the CLI.
- **Export.** vCard 4.0 and JSContact files with `uid` = `urn:uuid:<person_id>`. Card reads
  carry `content_warning`.

## Capabilities

### New Capabilities
- `contact-facts`: Claim semantics, survivorship, `update_contact`, reads. No existing
  capability covers facts.

### Modified Capabilities
- `universal-schema`: `claims`, `claim_allocations`, the backfill, `fields_json`.
- `identity-resolution`: linkable and issuer-qualified keys, the holder rule, never-merge.
- `export`: vCard 4.0 (with a provenance round-trip proof) and JSContact.

## Impact

- New `claims.py` (pure), `vcard4.py` and `jscontact.py`.
- `storage.py`, `engine.py` and `normalization.py`.
- CLI `card`, `claims`, `update`, `promote` (all with `--json`, and `--yes` for writes).
- The MCP mapping belongs to `agent-mcp-surface-v1` (`contacts_update`, `contacts_history`).
- Depends on `stable-person-ids` and `vault-security` (maintenance lock, receipts), per the
  ROADMAP order. `agent-identity-api` and `source-adapters-v1` build on this
  change.
- No new runtime dependency.

## Out of scope

Notes, interactions, tasks, deals, cadence, scores, photos and custom fields. Changes to scorer
weights. Write-back to external books. Match levels and score weights, which `agent-identity-api`
owns (it imports `key_status`). Bridge holds on ingest, which the roadmap's Authority rule
covers; the paths that implement it are owned by `agent-identity-api` and `stable-person-ids`.

## Open questions

1. Which domain does the project control for the JSContact vendor-extension prefix?
2. Should `note_person` be retired?
3. Which identifier types beyond `slack_uid` are `issuer_scoped` in 1.0? Proposed: every
   workspace or tenant account ID; public handles stay global.
