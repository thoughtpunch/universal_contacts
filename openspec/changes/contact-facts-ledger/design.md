# Design: Contact facts ledger

## Context

`identifiers` is the exclusive, time-sliced linking index. `persons.preferred_name` is
overwritten in place. `corrections` logs owner actions. `directory_cards` keeps raw cards. A
rebuild deletes the projection tables (`persons`, `identifiers`), but `stable-person-ids` keeps
every `person_id` in the durable `person_id_registry`. This change adds a fact ledger that
survives rebuild and keeps the card, exact lookup and replay in agreement.

## Goals / Non-Goals

**Goals:**
- One Claim shape for every contact fact.
- Deterministic cards, including at any past `as_of` / `known_at`.
- Safe, retryable agent writes that never merge.
- One entitlement rule that drives the linking index.

**Non-Goals:**
- CRM data.
- Scorer changes.
- Write-back.
- Shared-value demotion by frequency, which `agent-identity-api` D7 owns.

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
CREATE TABLE contact_revisions (
  person_id TEXT PRIMARY KEY NOT NULL REFERENCES person_id_registry(person_id),
  contact_revision INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
```

- **Claims** reference the registry, never `persons`. `reset_identity_projection` touches
  neither table, so a rebuild with foreign keys on cannot fail on them.
- **Table categories.** `claims` is `LOG_APPEND`. `contact_revisions` is a state table.
- **Updates.** A trigger allows only setting `retracted_at` from `NULL`. Forget is the only
  delete.
- **Empty intervals.** An empty interval `[t, t)` is legal and is never current, so a value
  added and retired at the same injected `now` cannot abort.
- **Merges.** Claims stay on the `person_id` they were written to. The card reads the lineage
  (see §3).
- **Revisions.** `contact_revisions` is bumped in the same transaction as any Claim write, and
  by the merge, undo and split primitives for every `person_id` whose lineage changes. It lives
  outside the registry because `stable-person-ids` restricts which registry columns may change.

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
- `whatsapp` → `whatsapp_jid`, `slack` → `slack_uid`, `imessage` → `imessage_handle`;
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
in `agent-identity-api` means no path can bypass it. `agent-identity-api` D7 adds the
frequency-based "shared" demotion on top.

### 3. Survivorship and point-in-time reads

For a person P at `(as_of, known_at)`, with `known_at` defaulting to now and `as_of` defaulting
to now:

1. **Visible statements.** Claims with `recorded_at ≤ known_at`, minus those with
   `retracted_at ≤ known_at`, minus those superseded by a claim recorded `≤ known_at`.
2. **Lineage at `known_at`.** The `person_id`s merged into P by `merge_log` events with
   `merged_at ≤ known_at`, minus merges undone by `known_at`.
3. **Applicable at `as_of`.** Each statement whose `[valid_from, valid_to)` contains `as_of`,
   with `NULL` treated as open. This filter runs **before** ranking, so a newer statement
   cannot hide an older, disjoint tenure of the same value.
4. **Per `(field, value_normalized)`:**
   - take the best tier present (owner 0, source 1, agent 2, inferred 3);
   - within it, the best `trust_rank` (adapter manifest, overridable by the owner);
   - then the latest `recorded_at`, then `claim_id`.
   That statement governs. A governing `deny` means the value is not current. A `deny` masks
   every lower tier, and an equal tier is decided by latest record.
5. **Retirement.** A retirement is an `assert` whose `valid_to` closes the writer's interval
   **plus** a `deny` from `valid_to` onward. Lower-tier assertions of the value are therefore
   masked from the retirement date, while history before that date stays visible.
6. **Multi-valued fields.** All current values. `preferred` is chosen by `(tier, trust_rank)`,
   then `params.pref`, then recency, so a source's `PREF` cannot beat the owner's choice.
7. **Single-valued fields.** The first current value in the same order. The others are
   `alternatives`. `persons.preferred_name` is written only from the card's `name`.

**Conflicts** are derived, never stored. A conflict is any of:
- two current single-valued values whose governing statements share a tier;
- a lower-tier assertion masked by a higher `deny`;
- a lower-tier retirement or retraction aimed at a value governed above it.

Masked source statements stay visible in `field_history` and `list_conflicts`; nothing is ever
stored already-retracted.

### 4. Entitlement rule (card ↔ linking index)

The rule covers hard fields with linkable keys.

- **Holder.** At instant t, a person holds the value iff its governing statement at
  `(as_of = t, known_at = now)` is an `assert` from an `owner` Claim or a `source` Claim.
- **Tenure.** The person's tenure is the maximal run of such instants.
- **Reconciliation.** `reconcile_tenure(conn, type, value)` recomputes the `identifiers` rows
  for that value from this rule. It runs in the same transaction as every transition that can
  change it:
  - assert, replace, retire, deny and retract;
  - source withdrawal;
  - promotion;
  - merge, undo and split;
  - forget, through the `vault-security` cascade.
- **Overlap.** When two live persons would hold the value over overlapping instants, the value
  is **contested**. Neither gets a tenure for the overlap, and the pair is queued for owner
  review, applying the roadmap's bridge-hold rule.
- **Release and successor.**
  - A released value can be acquired by a new holder only from the previous holder's
    `valid_to`, denial or withdrawal boundary.
  - A Claim starting in the future opens its tenure at its `valid_from`.
  - A stale re-import of a denied value opens nothing, because the denial governs.
- **Replay.** It calls `reconcile_tenure` before the attachment step, never afterwards. That
  ordering ensures no stale value is ever matchable mid-replay. The staged rebuild itself
  belongs to `stable-person-ids`.
- **Lookups.** Every hard lookup reads `identifiers` as of the instant asked. A test drives the
  card, `lookup_identifier` and replay over one timeline: correction, number transfer, split,
  replay.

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
| replace | Retire `replaces` (§3.5) at the new `valid_from` (default now), then add the new value. |
| retire | §3.5 at `valid_to` (default now). |
| retract | Set `retracted_at` on the writer's own visible Claims for the value. A retraction withdraws the writer's statement, and only the writer can retract it. To say a value is false, use `deny`, through the owner's CLI `update --deny`. |

**Atomicity.** A request applies inside one `BEGIN IMMEDIATE`. Any refused op means nothing is
applied. Each op reports `applied`, `no_op`, `outranked` (stored but not governing) or
`conflict`.

**Hard-identifier conflicts.**
- When a value is held by another live person: `conflict: identifier_held` with the holder's
  `person_id`. A scored `contact_claim` review candidate is committed in its own transaction.
  A dry run reports `would_queue_review` instead.
- When the value is held by a forgotten person (the `vault-security` tombstone):
  `identifier_unavailable`. No one is named and nothing is queued.
- Nothing ever merges.

**Revision.** The ETag is `"<person_id>:<contact_revision>"`. `expected_revision` is required
when the request contains `replace`, `retire` or `retract`. A mismatch returns
`revision_conflict` and nothing is applied.

**Idempotency.**
- `correction_idempotency_keys` is rebuilt by an additive copy-migration with
  `PRIMARY KEY (endpoint, principal, idempotency_key)` and a new `request_digest` column. The
  principal is the token identity from `vault-security`, or `cli`.
- On retry, the order is:
  1. authority is re-checked;
  2. a matching committed receipt (same digest) is returned **before** any revision or
     freshness check;
  3. a different digest returns `idempotency_key_reused`.
- Receipts are pruned after 30 days.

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
- delete `correction_idempotency_keys` rows of the lineage, whose `response_json` holds
  values;
- keep the `contact_revisions` row, which holds no values;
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

A one-time, idempotent backfill:
- each `identifiers` row becomes a `source` Claim, or an `owner` Claim when its source is
  `owner`, with `valid_from`/`valid_to` from the row's interval (the epoch maps to `NULL`);
- owner `identity` name corrections become owner `name` Claims chained by `supersedes`;
- `owner_fact` aliases become owner `nickname` Claims; `owner_fact` relationships become owner
  `relationship` Claims;
- `params.migrated_from` records each origin.

Rows whose key fails `is_linkable_key` are migrated with `linkable = false`. Their tenures are
closed through `reconcile_tenure`, and the count is reported (aggregates only).

### 10. Export

**vCard 4.0** is produced by the in-house `vcard4.py` (about 150 lines: escaping and line
folding per RFC 6350):
- `UID:urn:uuid:<person_id>`;
- `PREF=1` on each preferred value;
- `provenance=none|pid|full`, with `CLIENTPIDMAP` per source, `PID` per property, and
  `X-UC-ASSERTED-BY` in `full`.

**JSContact 2.0** is produced by `jscontact.py`: map keys are a stable digest of
`(field, value_normalized)`, and provenance goes under the project's vendor prefix.

Card reads mark contact text with `content_warning`.

## Review responses

| Finding | Response |
|---|---|
| Codex 1, agy 4 — agent observations gain merge authority | Fixed: §5. Agent paths only locate; agent Claims never hold tenures. |
| Codex 2 — one record fuses two people | §5 holds bridging records before writing Claims. The ingest-path holds are owned by `agent-identity-api` and `stable-person-ids`. |
| Codex 4, 5; agy 8 — forget leaks or over-erases | §7: lineage-only deletion, inbound relationships, receipts, interval-scoped keys; the cascade is owned by `vault-security`. The earlier "identifiers stay bound to the tombstone" text is removed. |
| Codex 6, agy 2 — FK to `persons` breaks rebuild; revision reset | Fixed: §1 FK to `person_id_registry`; `contact_revisions` is durable. |
| Codex 9 — split claim allocation | Allocation of Claims on a partial split is owned by `stable-person-ids`. This change only bumps both revisions (§1). |
| Codex 10, agy 9 — bitemporal order, denial, `CHECK` | Fixed: §3 order; explicit `kind = 'deny'`; empty intervals legal; authority before `PREF`. |
| Codex 11 — card and linker disagree | Fixed: §4 single entitlement rule, reconciled transactionally, replay ordering. |
| Codex 12, agy 15 — idempotency scope | Fixed: §6 composite key with principal, request digest, receipt before freshness. |
| Codex 13, agy 5 — MCP batch mismatch | The engine contract is §6. `agent-mcp-surface-v1` maps `contacts_update` to it; promotion is CLI-only. |
| agy 17 — vobject and vCard 4.0 | Fixed: §10 in-house 4.0 serializer; vobject parses 3.0 only. |
| agy 20 — table categories | Fixed: §1. |
| agy 27 (b, c) — handle map, related IDs | Fixed: §2 `HANDLE_SERVICE_MAP`; relationships resolve through redirects and are purged on forget. |
| Coordinator — placeholder and role values | Fixed: §2 `is_linkable_key` at the ingest boundary. |

## Risks / Trade-offs

- **`reconcile_tenure` cost.** It runs per changed hard value, not per person. That keeps it
  bounded, at the price of one indexed read across Claims for that value.
- **Agent-supplied numbers stay unlinkable until promoted.** This is deliberate: it trades
  recall for never guessing a merge.

## Migration Plan

1. Additive DDL: `claims`, `contact_revisions`, `fields_json`, the idempotency rebuild.
2. The backfill, under the `vault-security` maintenance lock.
3. Switch the readers to the card.
4. Re-express `correct_person`, `add_identifier` and `assert_fact` (alias, relationship) as
   Claim writes.
