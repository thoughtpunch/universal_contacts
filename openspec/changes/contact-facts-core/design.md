# Design: Contact facts core (row 3a)

## Context

`identifiers` is the exclusive, time-sliced linking index. `persons.preferred_name` is
overwritten in place. `corrections` logs owner actions. `directory_cards` keeps raw cards. A
rebuild deletes the projection tables (`persons`, `identifiers`), but row 1a keeps every
`person_id`, and its `contact_revision`, in the durable `person_id_registry`. This row adds a
fact ledger that survives rebuild.

**Shared contracts (ROADMAP "Single owners").** This row owns `claims`, `claim_allocations`
and the closed claim field set. It reads the registry's `contact_revision` (row 1a), emits
`claim_changed` through row 1b's change-event writer, and writes receipts to row 2b's one
`operation_receipts` table. It owns no revision or receipt table. The identifier holder rule
is row 3b's; the adapter contract and its trust ranks are row 4a's.

## Goals / Non-Goals

**Goals:**
- One Claim shape for every contact fact.
- Deterministic cards, including at any past `as_of` / `known_at`.
- Safe, retryable agent writes that never merge.

**Non-Goals:**
- CRM data.
- Identifier validation and the holder rule (row 3b).
- File codecs (row 4a). Location semantics (row 5). Write-back (rows W1–W3).

## Decisions

### 1. Tables

```sql
CREATE TABLE claims (
  claim_id TEXT PRIMARY KEY NOT NULL CHECK (claim_id <> ''),          -- UUID v7
  person_id TEXT NOT NULL REFERENCES person_id_registry(person_id),
  field TEXT NOT NULL CHECK (field IN ('name','nickname','email','phone','handle','url',
        'organization','title','department','address','birthday','anniversary','relationship',
        'location','phone_location')),
  kind TEXT NOT NULL DEFAULT 'assert' CHECK (kind IN ('assert','deny')),
  value TEXT NOT NULL, value_normalized TEXT NOT NULL CHECK (value_normalized <> ''),
  params TEXT NOT NULL DEFAULT '{}',          -- type/label/pref; migrated_from; later rows add keys
  source TEXT NOT NULL CHECK (source <> ''), source_record_id TEXT,
  asserted_by TEXT NOT NULL CHECK (asserted_by IN ('owner','source','agent','inferred')),
  valid_from TEXT, valid_to TEXT CHECK (valid_to IS NULL OR valid_from IS NULL OR valid_to >= valid_from),
  recorded_at TEXT NOT NULL, retracted_at TEXT CHECK (retracted_at IS NULL OR retracted_at >= recorded_at),
  supersedes TEXT REFERENCES claims(claim_id),
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE claim_allocations (            -- sole owner: this row; written only by the split step
  claim_id TEXT NOT NULL REFERENCES claims(claim_id),
  person_id TEXT NOT NULL REFERENCES person_id_registry(person_id),
  merge_event_id TEXT NOT NULL,             -- the split's merge_log row
  allocated_at TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
  PRIMARY KEY (claim_id, merge_event_id)
);
```

- **References.** Both tables reference the registry, never `persons`.
  `reset_identity_projection` touches neither, so a rebuild with foreign keys on cannot fail.
- **Categories.** Both are `LOG_APPEND`; both join row 1b's rebuild-preserve list through the
  category, not a hand list.
- **Updates.** A trigger allows only setting `retracted_at` from `NULL`; `claim_allocations`
  rejects every update. Forget is the only delete.
- **Empty intervals.** `[t, t)` is legal and never current, so a value added and retired at the
  same injected `now` cannot abort.
- **Merges.** Claims stay on the `person_id` they were written to; the card reads the lineage.
- **Revisions.** Every Claim-writing transaction bumps `person_id_registry.contact_revision`.

### 2. Fields and normalizers

| Field | Cardinality | Normalizer |
|---|---|---|
| name | single | casefold + the `matching.py` transliteration of `full` |
| nickname, organization, title, department | multi | casefold, collapse whitespace |
| email | multi | `normalize_email` |
| phone | multi | `normalize_phone_e164` |
| handle `{service, handle}` | multi | `normalization.normalize` for `HANDLE_SERVICE_MAP[service]` |
| url | multi | lowercase scheme and host, strip a trailing `/` |
| address `{street?, locality?, region?, postal_code?, country?, country_code?}` | multi | casefold of the joined components |
| birthday, anniversary | single | `YYYY-MM-DD` or `--MM-DD` |
| relationship `{label, related_person_id?, related_name?}` | multi | label plus the redirect-resolved ID, or the casefolded name |
| location, phone_location | — | **reserved**: in the CHECK, write-disabled (`ClaimValueError`, reason `field_not_enabled`) until row 5 registers shape, normalizer and tier guard |

**`HANDLE_SERVICE_MAP`** is the one table from a service string to an `IdentifierType` plus an
`issuer_scoped` flag: `linkedin` → `linkedin_url`, `twitter` → `twitter_handle`, `instagram` →
`instagram_handle`, `github` → `github_handle`, `facebook` → `facebook_url`, `whatsapp` →
`whatsapp_jid`, `slack` → `slack_uid` (`issuer_scoped`), `imessage` → `imessage_handle`. An
unknown service is stored with `url` semantics. Row 3b reads the flag; row 4a maps Apple
service strings onto this table.

Declaring every field here, including the two location fields, is deliberate (agy order
finding 11): SQLite cannot alter a `CHECK`, and a table rebuild in a later row would be a
second owner of the DDL.

### 3. Survivorship and point-in-time reads

For a person P at `(as_of, known_at)`, both defaulting to now:

1. **Visible.** Claims with `recorded_at ≤ known_at`, minus those with `retracted_at ≤ known_at`.
2. **Lineage at `known_at`.** Claims whose owner at `known_at` is P or a `person_id` merged into
   P by `merge_log` events with `merged_at ≤ known_at`, minus merges undone by `known_at`. A
   Claim's **owner at `known_at`** is the `person_id` of its latest allocation with
   `allocated_at ≤ known_at`, else its written `person_id`.
3. **Applicable at `as_of`.** `[valid_from, valid_to)` contains `as_of`; `NULL` is open.
4. **Supersession, after applicability.** A statement is hidden by `supersedes` only when the
   superseding statement is itself visible and applicable at `as_of`. A newer statement with a
   disjoint interval never hides an older tenure.
5. **Rank per `(field, value_normalized)`:** best tier (owner 0, source 1, agent 2,
   inferred 3); then the best source trust rank; then latest `recorded_at`; then `claim_id`.
   A governing `deny` means the value is not current; a `deny` masks every lower tier.
   - **Trust rank in this row** is a static `SOURCE_TRUST_RANK` map in `claims.py`
     (`owner` and owner CLI 0, `apple_contacts` 10, `file:*` 20, anything else 50). Row 4a
     replaces the map with each `AdapterManifest.trust_rank`; the comparison does not change.
6. **Retirement.** An `assert` whose `valid_to` closes the writer's interval **plus** a `deny`
   from `valid_to` onward, so lower tiers are masked from that date and earlier history stays.
7. **Multi-valued.** All current values; `preferred` by `(tier, trust rank)`, then
   `params.pref`, then recency, so a source's `PREF` cannot beat the owner's choice.
8. **Single-valued.** The first current value in the same order; the others are
   `alternatives`.

**Conflicts** are derived, never stored: two current single-valued values whose governing
statements share a tier; a lower-tier assertion masked by a higher `deny`; a lower-tier
retirement or retraction aimed at a value governed above it. Masked statements stay visible in
`field_history` and `list_conflicts`; nothing is stored already-retracted.

### 4. Preferred name as a projection (MODIFIED baseline hierarchy)

`persons.preferred_name` is written only from the card's surviving `name` value (§3.8), in the
same transaction as the Claim change, merge, undo or split that moved it. The baseline
variant-promotion rules (agy order finding 13d) are restated over tiers:

- an owner `name` Claim (from `correct … preferred_name`, `rename` from row 0a, or the merge
  name pick from row 0a) governs;
- a `source` `name` from a trusted address book beats agent and inferred names;
- an `agent` display name is an `agent` `name` Claim;
- the count-based promotion (`observed_count >= 3`, strictly above the incumbent) produces an
  `inferred` `name` Claim and therefore only governs when no higher tier names the person;
- opaque handles and derived placeholders (`email_local_part`) are never `name` Claims; they
  stay in `name_variants` and are replaced as soon as any `name` Claim exists;
- `llm-name-inference` output stays candidate-only and never becomes a Claim until the owner
  accepts it (an owner Claim).

### 5. Authority

`asserted_by` is stamped where data enters and kept through replay and migration:

| Ingestion path (present when this row lands) | `asserted_by` |
|---|---|
| Owner CLI | `owner` |
| Apple Contacts, file import | `source` |
| Legacy MCP writes (`add_contact`, `add_identifier`, `assert_fact`) | `agent` |
| Rules (name-variant counts) | `inferred` |

Later rows stamp through the same `Authority` enum: row 4a's vdir snapshots are `source`;
row 7b's `observe`, row 4b's msgvault and JSONL pushes, and row 9a's MCP `update` are `agent`.

- **Tenure in this row.** Owner and source Claims on `email`, `phone` and hard `handle` types
  open their tenure through the existing tenure writer in the same transaction. Agent and
  inferred Claims never call it. Row 3b replaces the writer with `reconcile_tenure`.
- **Locating.** Agent paths may use a key already held in `identifiers` to locate a person.
- **Promotion.** `promote_claim(claim_id)` is owner-only, CLI-only (`admin` family). It appends
  an owner Claim for the same value and keeps the agent Claim as provenance.

### 6. `update_contact`

Request: `(reference, changes[{op, field, value, replaces?, params?, valid_from?,
valid_to?}], source_note, expected_revision?, idempotency_key, dry_run=false)`.

| op | Effect |
|---|---|
| add | Append an `assert`; the same writer, value and interval again is `no_op`. |
| replace | Retire `replaces` (§3.6) at the new `valid_from` (default now), then add. |
| retire | §3.6 at `valid_to` (default now). |
| retract | Set `retracted_at` on the writer's own visible Claims for the value. Only the writer can retract. To say a value is false, the owner uses `update --deny`. |

- **Atomicity.** One `BEGIN IMMEDIATE`; any refused op applies nothing. Each op reports
  `applied`, `no_op`, `outranked` or `conflict`.
- **Hard identifier held by another live person:** `conflict: identifier_held` with the
  holder's `person_id`; a `contact_claim` review candidate is committed in its own
  transaction (a dry run reports `would_queue_review`). A value held by a forgotten person
  (row 2c tombstone) returns `identifier_unavailable`, names no one and queues nothing. Nothing
  ever merges. Row 3b adds `identifier_contested` and the `shared` outcome.
- **Revision.** ETag `"<person_id>:<contact_revision>"`. `expected_revision` is required with
  `replace`, `retire` or `retract`; a mismatch returns `revision_conflict`.
- **Idempotency.** Row 2b's `operation_receipts`, `operation = "update_contact"`. Order on
  retry is row 2b's: authority re-checked; a matching receipt is returned **before** any
  revision check; a different digest returns `idempotency_key_reused`. The receipt commits with
  the Claims.
- **Dry run.** A rolled-back savepoint; returns the card diff and per-op results.
- **Uncertain outcome.** `operation_may_have_completed` is `true` only when the commit was
  issued and its result not observed.
- **References.** `resolve_reference`; redirected references carry `redirected_from`;
  forgotten or unknown return `person_not_found`; ambiguous return `reference_ambiguous`.
- **Audit and feed.** One `corrections` row (`claim_update`, claim IDs only) and one
  `claim_changed` event (`person_id`, field names, `contact_revision`; no values) per applied
  request.

### 7. Splits allocate Claims

Row 1a's split primitive moves records. This row adds the Claim step to it, in the split's
transaction: `preview_split` lists Claims tied to moving records by `source_record_id` and the
ambiguous Claims (no source record, or recorded after the merge that brought a moving record);
the commit requires each ambiguous Claim in `move_claims` or `keep_claims`, appends one
`claim_allocations` row per moved Claim stamped with the split's `merged_at`, and never updates
a Claim. A read before the split still shows the pre-split card.

### 8. Forget contribution

Registered in row 2c's `FORGET_PURGERS` (its coverage test fails on an unregistered person
column):
- `claims`: every Claim of the forgotten lineage, and every inbound `relationship` Claim whose
  `related_person_id` resolves into it;
- `claim_allocations`: the rows of those Claims;
- the lineage's own hard keys from Claims, including agent-only ones never in `identifiers`,
  are passed to row 2c's tombstone step scoped by Claim interval, so a later holder of a
  transferred or shared value is untouched.

Receipts are erased by row 2c's own receipt step; the registry row stays (row 1a). Claim writes
refuse a forgotten lineage.

### 9. Source Claims

`DirectoryCard` and `IdentitySignal` gain an optional `contact_fields: ContactFields`, persisted
in `directory_cards.fields_json` and included in `content_digest`, so a fields-only edit is a
change. When a card activates or changes, its fields become `source` Claims with
`source_record_id = card_id`. A value that disappears is retired at the read's `observed_at`,
only after a **complete** read. A deleted card retires all of its Claims. Which fields a
provider fills is row 4a's.

### 10. Backfill and `ucontacts migrate origin`

One idempotent run under row 2a's maintenance lock. It never raises authority:

| Evidence for an `identifiers` row or owner correction | Claim |
|---|---|
| A `corrections` row with `source` in the owner CLI set (`cli`, `owner`) wrote it | `owner` |
| The key is on a `directory_identifiers` row of a card activated into the lineage | `source`, `source = apple_contacts`, `source_record_id = card_id` |
| `identifiers.source = 'mcp'`, or a `corrections` row with `source = 'mcp'` | `agent` |
| Anything else (`file_import`, caller-chosen labels, signal sources) | `agent` with `params.migrated_origin = "unknown"` |

- Intervals come from the row (the epoch maps to `NULL`); `params.migrated_from` names each
  origin row. Owner `identity` name corrections become owner `name` Claims chained by
  `supersedes`; `owner_fact` aliases and relationships become owner `nickname` and
  `relationship` Claims; `mcp`-sourced ones become `agent` Claims.
- Every `identifiers` tenure backed only by agent-tier Claims is closed at the backfill time.
  Existing merges are untouched. Row 3b's cutover later re-derives every tenure.
- **Owner review.** Unknown-origin Claims are grouped by original `source` label into one
  `migration_origin` review item per label, counts only. The owner previews and commits through
  **`ucontacts migrate origin <label> --as source:<adapter>|agent [--yes]`**: `source` appends a
  `source` Claim per row with the original interval and re-opens tenure through the tenure
  writer; `agent` keeps them as evidence. MCP can preview the item, never commit it. The verb is
  not `decide`, which row 2b owns for decision tokens.
- The run reports counts per tier and per label, never values.

## Review responses (condensed, carried from `contact-facts-ledger`)

| Finding | Response |
|---|---|
| Codex 1, agy 4 — agent observations gain merge authority | §5: agent paths only locate; agent Claims hold no tenure. Row 3b excludes them from claimants. |
| Codex 4, 5; agy 8 — forget leaks or over-erases | §8: lineage-only deletion, inbound relationships, allocations, interval-scoped keys, through row 2c's registry. |
| Codex 6, agy 2 — FK to `persons` breaks rebuild | §1 FK to `person_id_registry`. |
| Codex verify 7, 9 — two revision owners; split moves immutable claims | Registry `contact_revision` only (§1); splits append allocations (§7). |
| Codex verify 8 — backfill raises authority | §10 recovers the principal; unknown origin is evidence until the owner decides. |
| Codex verify 10 — supersession hides a disjoint interval | §3.4. |
| Codex 12, agy 15 — two receipt tables | §6 uses row 2b's `operation_receipts`; no ledger table. |
| Codex 13, agy 5 — MCP batch mismatch | §6 is the engine contract; row 9a maps `contacts_update`; promotion is CLI-only. |
| agy 20, agy 27b — table categories; handle map | §1, §2. |
| **Order review 2026-12-07** — Codex 6, agy 2: `claim_allocations` defined twice | This row is the sole owner (DDL, split step, purger); row 1a defines none. |
| agy 6: `decide migration-origin` collides with row 2b's `decide <token>` | Renamed `ucontacts migrate origin` (§10). |
| agy 11: field CHECK omits location; `trust_rank` from a later row; `content_warning` on engine reads | §2 declares `location`/`phone_location` (write-disabled until row 5); §3.5 static rank map replaced by row 4a; `content_warning` is row 9a's wire field only. |
| agy 13d: missing MODIFIED deltas | `preferred_name` hierarchy here (§4, identity-resolution delta). `identifiers` schema/reset and quarantine stubs are row 3b's; the baseline export boundary is row 4a's. |
| agy 10: oversized change | Split into 3a (this), 3b (holder rule), and codecs moved to 4a. |

## Risks / Trade-offs

- **Two tenure writers for one row's lifetime.** Between 3a and 3b, owner and source Claims
  open tenures through the legacy writer. Row 3b's cutover re-derives every tenure from Claims,
  so the window cannot leave a stale holder.
- **Backfill closes tenures** held only by legacy MCP rows, so some exact lookups stop
  resolving until the owner promotes or migrates them. Loud and correct beats a silent
  authority raise.

## Migration Plan

1. Additive DDL: `claims`, `claim_allocations`, `fields_json`. Requires rows 1a, 1b, 2a, 2b,
   2c on `main`.
2. The backfill (§10), under the maintenance lock.
3. Switch readers to the card; `preferred_name` from the card (§4).
4. Re-express `correct_person`, `add_identifier` and `assert_fact` (alias, relationship) as
   Claim writes.
