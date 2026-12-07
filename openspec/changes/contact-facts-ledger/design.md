# Design: Contact facts ledger

## Context

Contact data is spread across four stores today:

- `identifiers`: time-sliced, with one open holder per `(identifier_type, normalized_value)`,
  enforced by `idx_identifiers_open_holder` and the `trg_identifiers_no_overlap_*` triggers.
- `persons.preferred_name`: overwritten by `correct_person`.
- `corrections`: owner actions. `owner_fact` rows carry aliases and relationships.
- `directory_cards`: a display name and relation pairs per source card.

None of them can say "her number was X from 2019 to 2023, the address book said so, and the owner
confirmed it". This change adds that ledger without weakening the linking index.

## Goals / Non-Goals

**Goals:**
- One Claim shape for every contact fact, with valid time and recorded time.
- A deterministic card: the same claims always produce the same card.
- Agent writes that are safe to retry and never merge.
- Honest history and point-in-time answers.
- Forget that removes facts.

**Non-Goals:**
- CRM data.
- Changing how `matching.py` scores pairs.
- Write-back to external books.
- A generic attribute catalog: fields are a closed set and widen only through a spec change.

## Decisions

### 1. Claim table

```sql
CREATE TABLE IF NOT EXISTS claims (
    claim_id         TEXT PRIMARY KEY NOT NULL CHECK (claim_id <> ''),   -- UUID v7
    person_id        TEXT NOT NULL REFERENCES persons(id) CHECK (person_id <> ''),
    field            TEXT NOT NULL CHECK (field IN ('name','nickname','email','phone','handle',
                       'url','organization','title','department','address','birthday',
                       'anniversary','relationship')),
    value            TEXT NOT NULL CHECK (value <> ''),     -- JSON for structured fields
    value_normalized TEXT NOT NULL CHECK (value_normalized <> ''),
    params           TEXT NOT NULL DEFAULT '{}',            -- {"type":["work"],"label":…,"pref":1}
    source           TEXT NOT NULL CHECK (source <> ''),    -- 'owner', 'apple_contacts', 'agent:hermes'
    source_record_id TEXT,                                  -- card id / href; NULL for owner/agent
    asserted_by      TEXT NOT NULL CHECK (asserted_by IN ('owner','source','agent','inferred')),
    valid_from       TEXT,                                  -- NULL = since unknown
    valid_to         TEXT CHECK (valid_to IS NULL OR valid_from IS NULL OR valid_to > valid_from),
    recorded_at      TEXT NOT NULL,
    retracted_at     TEXT CHECK (retracted_at IS NULL OR retracted_at >= recorded_at),
    supersedes       TEXT REFERENCES claims(claim_id),
    created_at       TEXT NOT NULL DEFAULT '',
    updated_at       TEXT NOT NULL DEFAULT ''
);
CREATE INDEX idx_claims_person_field ON claims(person_id, field, value_normalized);
CREATE INDEX idx_claims_value ON claims(field, value_normalized);
CREATE UNIQUE INDEX idx_claims_supersedes ON claims(supersedes) WHERE supersedes IS NOT NULL;
```

A trigger refuses every `UPDATE` except setting `retracted_at` from `NULL`. `DELETE` happens only
in the forget path.

`params` and `source_record_id` extend the roadmap's Claim shape. `params` carries vCard
`TYPE`/label/preference so export round-trips. `source_record_id` lets a source's withdrawal
retire exactly its own claims, and lets write-back map a value to a remote card.

Claims are keyed to the `person_id` they were written against and are never rewritten on merge.
A card reads the person's merge lineage, using the same recursive CTE as `read_owner_facts` and
skipping undone merges. Merge undo therefore needs no claim work, and `stable-person-ids`
guarantees that `person_id` survives a rebuild.

`reset_identity_projection` never touches `claims`.

### 2. Field registry (`claims.py`, pure)

| Field | Cardinality | Value | Normalizer | Linking |
|---|---|---|---|---|
| name | single | `{full, given, family, middle, prefix, suffix}` | casefold+unidecode of `full` | — |
| nickname | multi | text | casefold+unidecode | — |
| email | multi | address | `normalize_email` | hard |
| phone | multi | E.164 | `normalize_phone_e164` (store region) | hard |
| handle | multi | `{service, handle}` | `normalization.normalize` for the mapped `IdentifierType` | hard iff `MERGE_TIER` says so |
| url | multi | URL | lowercase scheme+host, strip trailing `/` | — |
| organization, title, department | multi | text | casefold, collapse whitespace | — |
| address | multi | `{street, locality, region, postcode, country}` | casefold joined components | — |
| birthday, anniversary | single | `YYYY-MM-DD` or `--MM-DD` | as given, validated | — |
| relationship | multi | `{label, related_person_id?, related_name?}` | label + related id or casefolded name | — |

A value that fails its normalizer is refused with a typed `ClaimValueError`. It is never
coerced. This follows AGENTS.md invariant 1.

### 3. Survivorship

The steps run over claims visible at `known_at`: `recorded_at <= known_at`, not retracted by
`known_at`, and not superseded by a claim recorded by `known_at`.

1. **Rank.** Each claim gets `(tier, trust_rank, -valid_from, -recorded_at, claim_id)`, where:
   - `tier` is owner 0, source 1, agent 2, inferred 3;
   - `trust_rank` is the adapter manifest's rank, which the owner can override in config, and is
     0 for non-source tiers;
   - a `NULL` `valid_from` sorts oldest.
2. **Governing claim.** For each `(field, value_normalized)`, the best-ranked claim governs.
3. **Denial.** An owner claim that is retracted is a **denial**. It still governs, and its value
   is never current. Section 5 explains how a denial is created.
4. **Current values.** A value is current at `as_of` iff its governing claim is not a denial and
   `valid_from <= as_of < valid_to`, treating `NULL` as open.
5. **Multi-valued fields.** The card value is the union of current values. `preferred` is the
   current value whose governing claim has the best `params.pref`, then the best rank.
6. **Single-valued fields.** The card value is the best-ranked current value. Other current
   values are `alternatives`.
7. **Winning rule.** Each card value carries `basis`: `owner`, `source:<name>`, `agent` or
   `inferred`. It also lists every source that asserts the value.

**Conflicts** are derived and never stored. A conflict exists when:
- a single-valued field has two current values whose governing claims share a tier;
- a lower-tier claim retires, retracts or replaces a value whose governing claim is higher; or
- a non-owner claim asserts a value the owner denied or retired.

`list_conflicts(person)` returns them. The owner resolves a conflict by asserting, retiring or
retracting, and every resolution is itself a claim.

### 4. Hard identifiers and the linking index

- **Owner and source claims** on a hard field go through the existing `insert_identifier` holder
  check. A free value opens a tenure. A value held by the same person's lineage is a no-op on
  `identifiers`.
- **Agent and inferred claims** on a hard field are stored as claims only. They never enter
  `identifiers`, so an agent's guess can never cause a later auto-merge.
- **Promotion** (`promote_claim`, owner only) appends an owner claim for the same value. At that
  point the value enters `identifiers` if it is free.
- **Held by another live person.** Any tier gets `conflict: identifier_held` with the holder's
  `person_id`, and nothing is stored for that op. A `merge_candidates` row is queued through
  `matching.py` with producer `contact_claim`. The queue is order-independent and deduplicated,
  and the row is never merged automatically.
- **Held by a forgotten person.** The result is `conflict: identifier_unavailable` with no holder
  named and no candidate, which is the same rule `add_identifier` applies today.
- **Owner retires a hard value.** This calls `record_identifier_release` at `valid_to`, so the
  value can later belong to someone else.

### 5. `update_contact` semantics

Request:
`{reference, changes[{op, field, value, replaces?, params?, valid_from?, valid_to?}], source_note,
expected_revision?, idempotency_key, dry_run=false}`.

| op | Effect |
|---|---|
| add | Append a claim. If the same writer already asserts this exact value and validity, the op is a no-op. |
| replace | Append a retiring claim for `replaces` (or, on a single-valued field, the caller-visible current value), with `valid_to` = the new `valid_from` or now and `supersedes` = the writer's own prior claim if one exists. Then append the new value. |
| retire | Append a claim for the value with `valid_to` (default now) that supersedes the writer's own prior claim. |
| retract | Set `retracted_at` on the writer's own active claims for the value. If an owner retracts a value held by other tiers, an owner denial claim is appended, and later non-owner claims for that value are stored already retracted. |

Rules for the request as a whole:

- **Who is writing.** The writer is the request's `asserted_by` plus its `source`.
  - MCP writes are `agent` with source `agent:<client name>`.
  - CLI writes are `owner`.
  - An agent can never retract or supersede another writer's claim.
- **Atomic.** The request applies inside one `BEGIN IMMEDIATE`. Any refused op means nothing is
  applied. The response lists one result per op: `applied`, `no_op`, `outranked` (stored but not
  effective) or `conflict`.
- **Review candidates survive a refused request.** A review candidate caused by
  `identifier_held` is committed in its own transaction even when the request is refused. It is
  evidence, not a write.
- **Revision.**
  - The person card has `contact_revision`, a new `persons` column bumped by every claim write
    and by any merge, undo or split that changes the lineage. The ETag is
    `"<person_id>:<contact_revision>"`.
  - `expected_revision` is required whenever the request contains `replace`, `retire` or
    `retract`. A mismatch returns `revision_conflict` with the current revision, and nothing is
    applied.
- **Idempotency.**
  - The key is stored in `correction_idempotency_keys` with endpoint `update_contact`. The stored
    `response_json` holds the request digest and the response.
  - The same key and digest replays the response.
  - The same key with a different digest returns `idempotency_key_reused`.
- **Dry run.** A dry run executes inside a savepoint that is rolled back. It returns the card
  diff, per-op results and `would_queue_review`. It writes nothing: no candidate, no key, no
  revision bump.
- **Uncertain outcome.**
  - A failure before `BEGIN` returns `operation_may_have_completed: false`.
  - A failure raised while committing, or after a commit whose result was not observed, returns
    `true`.
  - With `true`, the caller reads the card or replays the idempotency key before retrying.
- **References.** `reference` resolves through `resolve_reference`.
  - A retired `person_id` follows its redirect, and the response carries `redirected_from`.
  - A forgotten or unknown reference returns `person_not_found`.
  - An ambiguous reference returns `reference_ambiguous` with candidates.
- **Audit.** Each applied request appends one `corrections` row with
  `correction_type = 'claim_update'`, `corrected_by` = the writer's tier, and `new_value` = a JSON
  list of claim IDs with no values.
- **Feed.** It emits one `claim_changed` event with `person_id`, the changed field names and the
  new revision.

### 6. Reads

- `get_card(reference, as_of=None, known_at=None)` returns the card, `contact_revision`, the ETag
  and `conflicts`.
- `field_history(reference, field)` returns every claim for the field across the lineage,
  ordered by `valid_from` then `recorded_at`, with retraction and supersession marked.
- Responses label contact text as untrusted (roadmap principle 7).

### 7. Forget

`forget_person` deletes every claim whose `person_id` is in the forgotten person's lineage, in the
same transaction as the tombstone. Every claim write checks `is_person_forgotten` for the lineage
first and refuses the write. The `identifiers` rows stay bound to the tombstone, exactly as today,
so re-import never re-links them. `unforget_person` does not restore purged claims; the next
source sync re-derives that person's source claims. The audit rows written under section 5 carry
claim IDs only, so they hold no values to purge.

### 8. Source claims

`DirectoryCard` and `IdentitySignal` gain an optional `contact_fields: ContactFields`.
`directory_cards` gains a `fields_json` column that persists it, so a dormant card can produce
claims when it activates.

When a card activates, or an activated card changes, its fields become source claims with
`source_record_id = card_id`:
- a value that disappears from the card is retired at the sync's `observed_at`, not retracted;
- a deleted card retires all of its claims.

Signals produce source claims at projection, with `source_record_id` = the finding's
`content_hash`. A signal's identifiers and display name always become source claims. This change
maps only today's provider fields; `source-adapters-v1` fills the new fields in.

### 9. Backfill (one-time, idempotent, inside a migration transaction)

- Each open or closed `identifiers` row becomes a `source` claim, except `owner_self` and
  `system`.
  - `field` maps from `identifier_type`: the email family → `email`; `phone_e164` and
    `whatsapp_phone` → `phone`; account types → `handle`; `org` → `organization`;
    `job_title` → `title`; `department` → `department`; `url` → `url`.
  - `valid_from` and `valid_to` come from `valid_from` and `valid_until`; the epoch maps to
    `NULL`.
- Rows whose source is `owner`, and `identifier_add` corrections, become `owner` claims.
- `identity` corrections on `preferred_name` become owner `name` claims, chained by `supersedes`.
- `owner_fact` aliases become owner `nickname` claims. `owner_fact` relationships become owner
  `relationship` claims.
- Each backfilled claim records its originating `correction_id` or `identifiers.seq` in `params`
  under `migrated_from`, so the backfill is checkable and a rerun is a no-op.

### 10. Export

**vCard 4.0** goes through vobject:
- `UID:urn:uuid:<person_id>` and `REV`.
- `FN`/`N`, `NICKNAME`, `EMAIL`, `TEL;VALUE=uri:tel:…`, `IMPP` (handles) or `SOCIALPROFILE`
  (RFC 9554), `URL`, `ORG`, `TITLE`, `ADR`, `BDAY`, `ANNIVERSARY`.
- `RELATED;VALUE=uri:urn:uuid:<id>` when the related person is known, otherwise
  `RELATED;VALUE=text`.
- `PREF=1` on each preferred value.
- `provenance`:
  - `none`;
  - `pid` (the default): one `CLIENTPIDMAP` per contributing source, as
    `urn:uuid:<uuid5(namespace, source)>`, and `PID=<n>.<m>` on each property;
  - `full`: `pid` plus `X-UC-ASSERTED-BY` and `X-UC-SOURCE` parameters.
- Values asserted only by `agent` or `inferred` are included in a local file export unless
  `--exclude-asserted-by` says otherwise.

**JSContact 2.0** is the in-house `jscontact.py`:
- `version: "2.0"` and `uid: urn:uuid:<person_id>`.
- Map keys are a short stable digest of `(field, value_normalized)`, so diffs between exports
  stay stable.
- `pref: 1` marks preferred values.
- Provenance goes under the project's vendor-extension prefix (open question 2).

## Risks / Trade-offs

- **The ledger grows with every sync.** The digest gate means only changed values append. The
  indexes keep card reads bounded per person.
- **Two homes for hard identifiers** (a claim plus a tenure). The single write path keeps them
  consistent: a claim write calls `insert_identifier`. A `health` check reports any owner or
  source hard claim without a matching tenure.
- **Agent hard identifiers are not linkable until promoted.** This deliberately trades recall for
  never guessing a merge (roadmap principle 1).

## Migration Plan

1. Run the additive DDL (`claims`, the trigger, `persons.contact_revision`,
   `directory_cards.fields_json`).
2. Run the backfill under `BEGIN IMMEDIATE`.
3. Switch the readers: `get_person`, `export` and `show` read the card.
4. Make `correct_person`, `add_identifier` and `assert_fact` (alias, relationship) write claims.

To roll back, drop `claims`. The old tables were not changed destructively.
