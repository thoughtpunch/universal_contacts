# Design: Contact facts ledger

## Context

`identifiers` is the exclusive, time-sliced linking index. `persons.preferred_name` is
overwritten in place. `corrections` logs owner actions. `directory_cards` keeps raw cards. A
rebuild deletes the projection tables (`persons`, `identifiers`), but `stable-person-ids` keeps
every `person_id`, and its `contact_revision`, in the durable `person_id_registry`. This change
adds a fact ledger that survives rebuild and keeps the card, exact lookup and replay in
agreement.

**Shared contracts (ROADMAP "Single owners").** This change owns the identifier tenure and
holder rule: contest, sharing and issuer scoping (§4). It reads the registry's
`contact_revision` (owned by `stable-person-ids`) and writes receipts to `vault-security`'s one
`operation_receipts` table. It owns no revision or receipt table of its own.

## Goals / Non-Goals

**Goals:**
- One Claim shape for every contact fact.
- Deterministic cards, including at any past `as_of` / `known_at`.
- Safe, retryable agent writes that never merge.
- One holder rule, issuer-qualified, that drives linking, lookup and scoring.

**Non-Goals:**
- CRM data.
- Scorer weights and match levels (`agent-identity-api` imports §4's `key_status`).
- Write-back.

## Decisions

### 1. Tables

```sql
CREATE TABLE claims (
  claim_id TEXT PRIMARY KEY NOT NULL CHECK (claim_id <> ''),          -- UUID v7
  person_id TEXT NOT NULL REFERENCES person_id_registry(person_id),
  field TEXT NOT NULL CHECK (field IN ('name','nickname','email','phone','handle','url',
        'organization','title','department','address','birthday','anniversary','relationship')),
  kind TEXT NOT NULL DEFAULT 'assert' CHECK (kind IN ('assert','deny')),
  value TEXT NOT NULL, value_normalized TEXT NOT NULL CHECK (value_normalized <> ''),
  params TEXT NOT NULL DEFAULT '{}',          -- type/label/pref; linkable flag; migrated_from
  source TEXT NOT NULL CHECK (source <> ''), source_record_id TEXT,
  asserted_by TEXT NOT NULL CHECK (asserted_by IN ('owner','source','agent','inferred')),
  valid_from TEXT, valid_to TEXT CHECK (valid_to IS NULL OR valid_from IS NULL OR valid_to >= valid_from),
  recorded_at TEXT NOT NULL, retracted_at TEXT CHECK (retracted_at IS NULL OR retracted_at >= recorded_at),
  supersedes TEXT REFERENCES claims(claim_id),
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE claim_allocations (            -- written only by the split primitive
  claim_id TEXT NOT NULL REFERENCES claims(claim_id),
  person_id TEXT NOT NULL REFERENCES person_id_registry(person_id),
  merge_event_id TEXT NOT NULL,                 -- the split's merge_log row
  allocated_at TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
  PRIMARY KEY (claim_id, merge_event_id)
);
```

- **Claims** reference the registry, never `persons`. `reset_identity_projection` touches
  neither table, so a rebuild with foreign keys on cannot fail on them.
- **Table categories.** `claims` and `claim_allocations` are `LOG_APPEND`.
- **Updates.** A trigger allows only setting `retracted_at` from `NULL`; `claim_allocations`
  rejects every update. Forget is the only delete.
- **Empty intervals.** An empty interval `[t, t)` is legal and is never current, so a value
  added and retired at the same injected `now` cannot abort.
- **Merges.** Claims stay on the `person_id` they were written to. The card reads the lineage
  (see §3).
- **Splits.** Claims are immutable, so a split never moves one. The `stable-person-ids` split
  primitive (D4) appends one `claim_allocations` row per claim it allocates to the new ID,
  including claims tied to moving records, in the split's transaction and stamped with its
  `merged_at`. A claim's **owner at `known_at`** is the `person_id` of its latest allocation
  with `allocated_at ≤ known_at`, else its written `person_id`. A read before the split
  therefore still shows the pre-split card.
- **Revisions.** The ledger bumps `person_id_registry.contact_revision` in the same transaction
  as any Claim write. The merge, undo and split primitives bump it for every `person_id` whose
  lineage or allocation changes (`stable-person-ids` D3).

### 2. Fields, normalizers, linkable keys

| Field | Cardinality | Normalizer | Hard? |
|---|---|---|---|
| name | single | casefold + the transliteration `matching.py` uses, applied to `full` | — |
| nickname, organization, title, department | multi | casefold, collapse whitespace | — |
| email | multi | `normalize_email` | yes |
| phone | multi | `normalize_phone_e164` | yes |
| handle `{service, handle}` | multi | `normalization.normalize` for `HANDLE_SERVICE_MAP[service]` | iff `MERGE_TIER` is `hard` |
| url | multi | lowercase scheme and host, strip a trailing `/` | — |
| address | multi | casefold of the joined components | — |
| birthday, anniversary | single | `YYYY-MM-DD` or `--MM-DD` | — |
| relationship `{label, related_person_id?, related_name?}` | multi | label plus the redirect-resolved ID, or the casefolded name | — |

**`HANDLE_SERVICE_MAP`** is the one authoritative table from a service string to an
`IdentifierType`:
- `linkedin` → `linkedin_url`, `twitter` → `twitter_handle`, `instagram` → `instagram_handle`,
  `github` → `github_handle`, `facebook` → `facebook_url`;
- `whatsapp` → `whatsapp_jid`, `slack` → `slack_uid` (`issuer_scoped`), `imessage` →
  `imessage_handle`;
- an unknown service is stored with `IdentifierType.url` semantics and is not hard.

**`is_linkable_key(identifier_type, normalized)`** lives in `normalization.py`. It extends
`is_usable_key` and is the single ingest-boundary predicate for every path that could open a
tenure. A key is **not** linkable when:
- it fails `is_usable_key`;
- its email local part satisfies `is_role_address`;
- it is a `linkedin_url` that is not `/in/<slug>` with a non-empty slug, or is a `/pub/`,
  `/groups`, `/company`, `/school` or `/profile/view` URL;
- it is a `facebook_url` that is a bare host, `profile.php` without an id, or `/groups` or
  `/pages`;
- it is a handle that is empty after stripping `@`, or one of the placeholder keys.

A non-linkable value that is otherwise valid is still stored as a Claim with
`params.linkable = false` and shown on the card. It is evidence only: it never opens a tenure,
never locates a person, and never merges. Placing this check at the ingest boundary rather than
in `agent-identity-api` means no path can bypass it. Sharing, contest and issuer scope are §4.

### 3. Survivorship and point-in-time reads

For a person P at `(as_of, known_at)`, with `known_at` defaulting to now and `as_of` defaulting
to now:

1. **Visible statements.** Claims with `recorded_at ≤ known_at`, minus those with
   `retracted_at ≤ known_at`.
2. **Lineage at `known_at`.** Claims whose owner at `known_at` (§1) is P or a `person_id`
   merged into P by `merge_log` events with `merged_at ≤ known_at`, minus merges undone by
   `known_at`.
3. **Applicable at `as_of`.** Each statement whose `[valid_from, valid_to)` contains `as_of`,
   with `NULL` treated as open.
4. **Supersession, after applicability.** A statement is hidden by `supersedes` only when the
   superseding statement is itself visible and applicable at `as_of`. A newer statement with a
   disjoint interval therefore never hides an older tenure of the same value.
5. **Per `(field, value_normalized)`:**
   - take the best tier present (owner 0, source 1, agent 2, inferred 3);
   - within it, the best `trust_rank` (adapter manifest, overridable by the owner);
   - then the latest `recorded_at`, then `claim_id`.
   That statement governs. A governing `deny` means the value is not current. A `deny` masks
   every lower tier, and an equal tier is decided by latest record.
6. **Retirement.** A retirement is an `assert` whose `valid_to` closes the writer's interval
   **plus** a `deny` from `valid_to` onward. Lower-tier assertions of the value are therefore
   masked from the retirement date, while history before that date stays visible.
7. **Multi-valued fields.** All current values. `preferred` is chosen by `(tier, trust_rank)`,
   then `params.pref`, then recency, so a source's `PREF` cannot beat the owner's choice.
8. **Single-valued fields.** The first current value in the same order. The others are
   `alternatives`. `persons.preferred_name` is written only from the card's `name`.

**Conflicts** are derived, never stored. A conflict is any of:
- two current single-valued values whose governing statements share a tier;
- a lower-tier assertion masked by a higher `deny`;
- a lower-tier retirement or retraction aimed at a value governed above it.

Masked source statements stay visible in `field_history` and `list_conflicts`; nothing is ever
stored already-retracted.

### 4. Holder rule: claimants, contest, sharing, issuer scope

This is the one rule for every hard, linkable value. `agent-identity-api` (blocking, scoring,
D6) and `lookup_identifier` import it; none restates it.

**Link key.** `link_key(claim) -> LinkKey | None` returns `(identifier_type, scoped_value)`:
- for a global type (email, phone, `imessage_handle`, `whatsapp_jid`, public profile URLs),
  `scoped_value` is the normalized value;
- for a **tenant-scoped** type (flag `issuer_scoped` in `HANDLE_SERVICE_MAP`: `slack_uid`, Teams
  and other workspace account IDs), `scoped_value` is `<issuer>/<normalized>`, where the issuer
  is the workspace or tenant ID the source supplied in `params.issuer`;
- `None` when `is_linkable_key` fails or a tenant-scoped claim has **no issuer** (fails
  closed: stored with `params.linkable = false`, reason `issuer_missing`).
`identifiers.normalized_value` stores `scoped_value`, so the existing one-open-holder index is
already issuer-scoped. Linking, lookup and scoring all compare `LinkKey`s, never raw values.

**Claimants, counted before any tenure.** For a key k at instant t, the claimants are the
distinct live lineages whose governing statement for k at `(as_of = t, known_at)` is an
`owner` or `source` `assert` (§3). Agent and inferred claims are never claimants.

**`key_status(conn, k, t, known_at)`** is computed from the claimants, in this order:
1. **shared**: an owner `identifier_shared` statement governs k at t, or there are three or
   more claimants. A role mailbox never gets here: it is not linkable (§2). No one holds k; it locates no one, is no blocking key, and scores
   `shared_identifier` (weight 0). An owner `identifier_personal` statement removes the
   three-claimant trigger.
2. **held(P)**: exactly one claimant P, or exactly one claimant whose governing statement is
   `owner` while the others are `source` (the owner has decided).
3. **contested(A, B)**: two claimants at the same best tier. No one holds k; the pair is
   queued once (`producer = "contested_identifier"`) under the roadmap's bridge-hold rule, and
   it reads `different / conflict` until the owner decides.
4. **unheld**: no claimant.

**Tenure.** A person's tenure for k is the maximal run of instants where `key_status` is
`held(P)`. `identifiers` materializes `held` runs only. Shared, contested and unheld instants
have no row, so a shared or contested value coexists with the single-holder index: the index
constrains holders, and those instants have none. Sequential ownership (a transferred number)
is a run of `held` for each holder, never a contest.

**Reconciliation.** `reconcile_tenure(conn, k)` recomputes `identifiers` rows and the review
item for k from `key_status`. It runs in the same transaction as every transition that can
change the claimant set:
- assert, replace, retire, deny and retract;
- source withdrawal and card retirement;
- promotion and owner `identifier_shared` / `identifier_personal`;
- merge, undo and split (the claimant count is over lineages, so a merge can turn a contest
  into `held`);
- forget, through the `vault-security` cascade.

**Release and successor.**
- A released value can be acquired by a new holder only from the previous holder's
  `valid_to`, denial or withdrawal boundary.
- A Claim starting in the future opens its tenure at its `valid_from`.
- A stale re-import of a denied value adds no claimant, because the denial governs.

**Replay.** It calls `reconcile_tenure` before the attachment step, never afterwards, so no
stale value is ever matchable mid-replay. The staged rebuild belongs to `stable-person-ids`.

**Lookups.** `lookup_identifier(value, issuer?, as_of)` builds the `LinkKey` and returns the
`key_status` at `as_of`: a holder for `held`, `contested` or `shared` with no holder otherwise.
A tenant-scoped lookup without an issuer returns `issuer_required`. A test drives the card,
`lookup_identifier`, scoring and replay over one timeline: correction, number transfer, a
second and third claimant, a split and a replay.

### 5. Authority

`asserted_by` is stamped where data enters, and kept through replay and migration:

| Ingestion path | `asserted_by` |
|---|---|
| Owner CLI | `owner` |
| Apple Contacts, file import, vdir snapshot | `source` |
| `observe`, agent JSONL push, msgvault, MCP `update` | `agent` |
| Rules (e.g. name variants) | `inferred` |

- **Locating.** Agent paths may use an existing linkable key held in `identifiers` to locate a
  person. Every new value they bring is an `agent` Claim with no tenure.
- **Promotion.** `promote_claim(claim_id)` is owner-only, through the CLI and the `admin`
  family. It appends an owner Claim for the same value and keeps the agent Claim as
  provenance.
- **Records that bridge two people.** A source record whose linkable keys reach two distinct
  live persons is held for owner review by the ingest path, as the roadmap's Authority rule
  requires. Its Claims are written only after the owner decides.

### 6. `update_contact`

Request:
`(reference, changes[{op, field, value, replaces?, params?, valid_from?, valid_to?}],
source_note, expected_revision?, idempotency_key, dry_run=false)`.

| op | Effect |
|---|---|
| add | Append an `assert`. If the writer already asserts the same value and interval, the op is `no_op`. |
| replace | Retire `replaces` (§3.6) at the new `valid_from` (default now), then add the new value. |
| retire | §3.6 at `valid_to` (default now). |
| retract | Set `retracted_at` on the writer's own visible Claims for the value. A retraction withdraws the writer's statement, and only the writer can retract it. To say a value is false, use `deny`, through the owner's CLI `update --deny`. |

**Atomicity.** A request applies inside one `BEGIN IMMEDIATE`. Any refused op means nothing is
applied. Each op reports `applied`, `no_op`, `outranked` (stored but not governing) or
`conflict`.

**Hard-identifier conflicts.**
- When a value is held by another live person: `conflict: identifier_held` with the holder's
  `person_id`. A scored `contact_claim` review candidate is committed in its own transaction.
  A dry run reports `would_queue_review` instead.
- When `key_status` is `contested` or `shared`, the value is stored as an `agent` Claim and the
  op reports `conflict: identifier_contested` or `outranked` (shared values link no one), never
  naming a holder.
- When the value is held by a forgotten person (the `vault-security` tombstone):
  `identifier_unavailable`. No one is named and nothing is queued.
- Nothing ever merges.

**Revision.** The ETag is `"<person_id>:<contact_revision>"`. `expected_revision` is required
when the request contains `replace`, `retire` or `retract`. A mismatch returns
`revision_conflict` and nothing is applied.

**Idempotency.** Receipts live in `vault-security`'s `operation_receipts` (D7), with
`operation = "update_contact"` and the principal that table defines. This change adds no receipt
table and does not rebuild `correction_idempotency_keys`. The order on retry is vault's:
authority is re-checked; a matching receipt (same digest) is returned **before** any revision
or freshness check; a different digest returns `idempotency_key_reused`. The receipt is stored
in the same transaction as the Claims.

**Dry run.** It runs in a savepoint that is rolled back. It returns the card diff and the
per-op results, and writes nothing.

**Uncertain outcome.** `operation_may_have_completed` is `false` before `BEGIN`. It is `true`
when the commit was issued but its result was not observed; the caller then replays the key.

**References.** `reference` resolves through `resolve_reference`.
- A redirected reference carries `redirected_from`.
- A forgotten or unknown reference returns `person_not_found`.
- An ambiguous reference returns `reference_ambiguous`.

**Audit and feed.**
- One `corrections` row per applied request, of type `claim_update`, holding claim IDs only and
  no values.
- One `claim_changed` event per applied request: `person_id`, field names, `contact_revision`;
  no values.
- The MCP wrapping is `agent-mcp-surface-v1`'s `contacts_update`, which carries the full batch
  and CAS contract. History is exposed through `contacts_history`.

### 7. Forget contribution

`vault-security` owns the single forget cascade. This change adds its own stores to it:
- delete every Claim of the forgotten lineage;
- delete every **inbound** `relationship` Claim whose `related_person_id` resolves into that
  lineage;
- delete the `claim_allocations` rows of those Claims;
- receipts naming the lineage are erased by the cascade's own `operation_receipts` step;
- the registry row, with its `contact_revision`, is kept by `stable-person-ids`;
- pass the lineage's own hard keys from Claims, including agent-only ones never in
  `identifiers`, to the tombstone step, scoped by Claim interval so that a later holder of a
  transferred or shared value is untouched.

Claim writes refuse a forgotten lineage. Unforget restores nothing.

### 8. Source Claims

`DirectoryCard` and `IdentitySignal` gain an optional `contact_fields: ContactFields`, which
`directory_cards.fields_json` persists.

When a card activates or changes, its fields become `source` Claims with
`source_record_id = card_id`. A value that disappears from the card is retired at the read's
`observed_at`, but only after a **complete** read (the source-ingest rule). A deleted card
retires all of its Claims.

### 9. Backfill

A one-time, idempotent backfill runs under the `vault-security` maintenance lock (which lands
earlier in the ROADMAP order). It never raises authority: each row's tier comes from evidence
of its original principal, and a row without that evidence becomes non-linking evidence.

| Evidence for an `identifiers` row or owner correction | Claim |
|---|---|
| A `corrections` row with `source` in the owner CLI set (`cli`, `owner`) wrote it | `owner` |
| The same key is on a `directory_identifiers` row of a card activated into the lineage (only the Apple Contacts connector writes `directory_cards`, and MCP cannot drive it) | `source`, `source = apple_contacts`, `source_record_id = card_id` |
| `identifiers.source = 'mcp'`, or a `corrections` row with `source = 'mcp'` (legacy MCP `add_contact`, `add_identifier`, `assert_fact`) | `agent` |
| Anything else (`file_import`, which both the CLI and MCP `import` used; caller-chosen labels; signal sources) | `agent` with `params.linkable = false`, `params.migrated_origin = "unknown"` |

- Intervals come from the row (the epoch maps to `NULL`); `params.migrated_from` records each
  origin row.
- Owner `identity` name corrections become owner `name` Claims chained by `supersedes`;
  `owner_fact` aliases and relationships become owner `nickname` and `relationship` Claims.
  `mcp`-sourced ones become `agent` Claims.
- Rows whose key fails `link_key` keep `linkable = false`.
- `reconcile_tenure` then runs for every migrated key, so tenures held only by legacy agent or
  unknown-origin rows close. Existing merges are untouched (lineage is not re-derived).
- **Owner review.** Unknown-origin Claims are grouped by their original `source` label into one
  `migration_origin` review item per label, with aggregate counts only. The owner previews and
  commits through the CLI: `ucontacts decide migration-origin <label> --as source:<adapter>`
  appends a `source` Claim per row with the original interval (`params.migrated_from` kept);
  `--as agent` keeps them as evidence. MCP can preview the item but cannot commit it.
- The run reports counts per tier and per label, never values.

### 10. Export

**vCard 4.0** is written and read by the in-house `vcard4.py` (about 250 lines: escaping,
line folding and unfolding, parameter quoting per RFC 6350). `source-adapters-v1` routes every
`VERSION:4.0` input through `vcard4.parse`; vobject reads 3.0 only. Writing:
- `UID:urn:uuid:<person_id>`;
- `PREF=1` on each preferred value;
- `provenance=none|pid|full`, with `CLIENTPIDMAP` per source, `PID` per property, and
  `X-UC-ASSERTED-BY` in `full`.

**Round-trip proof.** For each `provenance` mode, `parse(write(card))` yields the same values,
`params` (type, label, pref), `PID`s and `CLIENTPIDMAP` URIs, property by property. A golden
corpus of synthetic 4.0 cards with folded lines, escaped `,;\\` and multi-PID properties also
checks `write(parse(text))` up to folding. A file import of an exported 4.0 card maps each `PID`
back to its `CLIENTPIDMAP` source in `params`, and never takes `X-UC-ASSERTED-BY` as authority:
the import's own tier applies.

**JSContact 2.0** is produced by `jscontact.py`: map keys are a stable digest of
`(field, value_normalized)`, and provenance goes under the project's vendor prefix.

Card reads mark contact text with `content_warning`.

## Review responses

| Finding | Response |
|---|---|
| Codex 1, agy 4 — agent observations gain merge authority | Fixed: §5. Agent paths only locate; agent Claims are never claimants. Backfill no longer promotes (Codex verify 8, §9). |
| Codex 2 — one record fuses two people | §5 holds bridging records before writing Claims. The ingest-path holds are owned by `agent-identity-api` and `stable-person-ids`. |
| Codex 4, 5; agy 8 — forget leaks or over-erases | §7: lineage-only deletion, inbound relationships, allocations, interval-scoped keys; the cascade and its receipt step are `vault-security`'s. |
| Codex 6, agy 2 — FK to `persons` breaks rebuild | Fixed: §1 FK to `person_id_registry`. |
| Codex verify 7, Codex 9 — two revision owners; split moves immutable claims | Fixed: `contact_revisions` dropped; the registry's `contact_revision` is the only one (§1). Splits append `claim_allocations` rows read by `known_at` (§1, §3.2); no Claim changes. |
| Codex verify 8 — backfill turns legacy agent evidence into linking authority | Fixed: §9 recovers the principal from `corrections` and `directory_identifiers`; legacy MCP rows are `agent`; unknown-origin rows are non-linkable evidence pending a CLI `decide`. |
| Codex verify 9, 11 — contest and sharing have incompatible holder rules | Fixed: §4 counts claimants before any tenure; `key_status` (shared → held → contested → unheld) is the one rule; `identifiers` materializes `held` only, so shared and contested coexist with the single-holder index; `link_key` scopes by issuer and fails closed without one. |
| Codex verify 10 (partial) — supersession hides a disjoint interval | Fixed: §3.4 applies supersession only among statements applicable at `as_of`. |
| Codex 12, agy 15 — two receipt tables | Fixed: §6 uses `vault-security`'s `operation_receipts`; the `correction_idempotency_keys` rebuild is removed. |
| Codex 13, agy 5 — MCP batch mismatch | The engine contract is §6. `agent-mcp-surface-v1` maps `contacts_update` to it; promotion is CLI-only. |
| agy 17 — vobject and vCard 4.0 input | Fixed: §10 in-house 4.0 reader and writer with a property-level provenance round-trip proof; vobject reads 3.0 only. |
| agy 20 — table categories | Fixed: §1. |
| agy 27 (b, c) — handle map, related IDs | Fixed: §2 `HANDLE_SERVICE_MAP`; relationships resolve through redirects and are purged on forget. |
| Coordinator — placeholder and role values | Fixed: §2 `is_linkable_key` at the ingest boundary. |

## Risks / Trade-offs

- **`reconcile_tenure` cost.** It runs per changed hard value, not per person. That keeps it
  bounded, at the price of one indexed read across Claims for that value.
- **Agent-supplied numbers stay unlinkable until promoted.** This is deliberate: it trades
  recall for never guessing a merge.
- **Backfill closes tenures** held only by legacy MCP or unknown-origin rows, so some exact
  lookups stop resolving until the owner decides the origin review. Loud and correct beats a
  silent authority raise.

## Migration Plan

1. Additive DDL: `claims`, `claim_allocations`, `fields_json`. Requires `stable-person-ids`
   (registry) and `vault-security` (lock, `operation_receipts`) on `main`.
2. The backfill (§9), under the maintenance lock.
3. Switch the readers to the card.
4. Re-express `correct_person`, `add_identifier` and `assert_fact` (alias, relationship) as
   Claim writes.
