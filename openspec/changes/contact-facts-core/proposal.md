# Proposal: Contact facts core (`contact-facts-core`, roadmap row 3a)

Split from `contact-facts-ledger` on the 2026-12-07 order review. This row is the claims
ledger itself. Row 3b (`linkable-keys-and-holder-rule`) adds identifier validation and the
holder rule that drives `identifiers`; row 4a (`trusted-sources-and-exports`) adds the
adapter contract, the Apple mapping and the vCard 4.0 / JSContact codecs.

## Prior Art

**Reused from this repository:**
- `normalize_email`, `normalize_phone_e164` and the transliteration `matching.py` uses.
- `corrections` as the audit log; `merge_candidates` for review.
- Row 1a (`person-id-registry`): `person_id_registry`, its `contact_revision`, merge lineage,
  the split primitive.
- Row 1b (`staged-rebuild-and-feed`): the change-event writer (`claim_changed`).
- Row 2a (`vault-encryption-and-lock`): the keyed opener and maintenance lock.
- Row 2b (`vault-authorization-and-receipts`): `operation_receipts`, the authorization matrix,
  the error table.
- Row 2c (`vault-forget-erasure`): the `FORGET_PURGERS` registry and tombstones.

**Reused as ideas** (see [entity resolution](../../../docs/research/2026-12-07-entity-resolution-and-standards.md) §3, [agent memory](../../../docs/research/2026-12-07-agent-memory-systems.md) §1, [msgvault](../../../docs/research/2026-12-07-msgvault-hermes-openclaw.md) §1.2–1.3):
- Graphiti's bitemporal facts, invalidated rather than deleted.
- Informatica and Reltio per-field survivorship by trust rank.
- msgvault's `etag`/`revision`, idempotency keys and `operation_may_have_completed`.

**Built here, and why:** the `claims` table and its survivorship rules. XTDB is overkill, and
no library encodes "owner > source > agent > inferred".

**Why a new table, not `identifiers` or `corrections`:**
- `identifiers` allows one open holder per value, which is right for linking, but colleagues
  share an employer and families share an address. Today the second colleague's `org` is
  dropped (`resolution.py`: "a soft key held by someone else cannot be stored on the new
  person").
- `corrections` is an action log. It has no valid time and no state per value.

## Why

This row answers roadmap question 3, **"Update what we know about this person's contact
data,"** and fills the **fact-rememberer** role. Today `correct_person` overwrites the name,
addresses, birthdays and nicknames are not stored at all, and nothing records who said a value,
when it was true, or whether an agent guessed it. This is not a CRM.

## What Changes

- **Claims.** An append-only `claims` ledger keyed to `person_id_registry(person_id)`, so a
  rebuild cannot delete or break it. A Claim's `kind` is `assert` or `deny`. The field set is
  closed and declared once here, **including `location` and `phone_location`**, which stay
  write-disabled until row 5 (`location-enrichment`) registers their value shape and tier
  guard. No later row rebuilds the table to add a field.
- **`claim_allocations`.** This row is the **sole owner** of the table: its DDL, its
  `LOG_APPEND` category, the split step that appends to it, and its forget purger registered in
  row 2c's `FORGET_PURGERS`.
- **Authority is stamped at the ingestion boundary** (roadmap "Authority"): owner CLI →
  `owner`; trusted address books → `source`; legacy MCP writes and every later agent path →
  `agent`; rules → `inferred`. Agent and inferred Claims never open a tenure in
  `identifiers`. Only the owner promotes an agent Claim, through the CLI (`admin` family).
- **Bitemporal survivorship in a fixed order:** visibility at `known_at`; lineage and split
  allocations at `known_at`; applicability at `as_of`; supersession among applicable
  statements only; rank (tier, then a static source trust rank that row 4a replaces with
  adapter manifests, then recency). An explicit denial or retirement masks lower tiers from its
  effective date.
- **`update_contact`** takes `add|replace|retire|retract` batches with atomic apply,
  `expected_revision` (ETag on the registry's `contact_revision`), `dry_run` and
  `operation_may_have_completed`. Receipts go to row 2b's `operation_receipts`.
- **A hard identifier held by another person never merges.** It returns
  `conflict: identifier_held` and queues a review candidate.
- **The preferred name becomes a projection.** `persons.preferred_name` is written only from
  the card's surviving `name` Claim; the variant-promotion hierarchy is restated over tiers
  (MODIFIED delta).
- **Backfill never raises authority.** Each legacy row's tier comes from its recovered
  principal; legacy MCP writes become `agent`; unknown-origin rows become evidence pending an
  owner decision through **`ucontacts migrate origin`** (not `decide`, which row 2b owns for
  decision tokens). Tenures backed only by agent-tier evidence close at backfill.
- **Forget.** The claims and `claim_allocations` purgers join row 2c's registry; the lineage's
  Claim keys go to its tombstone step, scoped by Claim interval.

## Capabilities

### New Capabilities
- `contact-facts`: Claim semantics, survivorship, `update_contact`, reads, promotion.

### Modified Capabilities
- `universal-schema`: `claims`, `claim_allocations`, `directory_cards.fields_json`, the
  backfill and `ucontacts migrate origin`.
- `identity-resolution`: agent Claims never link; the preferred-name hierarchy over Claim
  tiers (MODIFIED); ledger stores in the forget registry.

## Impact

- New `claims.py` (pure). `storage.py`, `engine.py`, `cli.py` change.
- CLI `card`, `claims`, `update` (`--deny`), `promote`, `migrate origin`, all with `--json`,
  and `--yes` for writes.
- The MCP mapping (`contacts_update`, `contacts_history`) and the `content_warning` wire field
  belong to row 9a (`agent-mcp-surface-v1`).
- Depends on rows 1a, 1b (change-event writer), 2a, 2b, 2c. Rows 3b, 4a, 5, W2, W3, 7b and 9a
  build on it.
- No new runtime dependency.

## Out of scope

Notes, interactions, tasks, deals, cadence, scores, photos and custom fields. Identifier
validation, issuer scoping, contest and sharing (row 3b). vCard 4.0 and JSContact (row 4a). The
Apple field mapping (row 4a). Location value shapes and derivation (row 5). Match levels and
score weights (row 7b). Write-back (rows W1–W3). Bridge holds on ingest (rows 0b/0c).

## Open questions

1. Should `note_person` be retired?
