# Design: Linkable keys and the holder rule (row 3b)

## Context

After row 3a, Claims record every contact fact with its tier, but `identifiers` is still
written by the legacy tenure writer, card-ambiguous hard links still quarantine onto a stub
person (`_quarantine_disputed_identifiers`), and nothing validates that a value is a real key.
This row owns the identifier tenure and holder rule (ROADMAP "Single owners": contest,
sharing, issuer scoping).

## Goals / Non-Goals

**Goals:** one ingest-boundary validity predicate; one issuer-qualified key; one holder rule
that the card, lookup, scoring and replay all use.

**Non-Goals:** match levels and score weights (row 7b imports `key_status`); bridge-card review
UX (row 0c).

## Decisions

### 1. `is_linkable_key`

Lives in `normalization.py`, extends `is_usable_key`, and is called by every path that could
open a tenure or locate a person. A key is **not** linkable when:
- it fails `is_usable_key`;
- its email local part satisfies `is_role_address` (role mailboxes are evidence only);
- it is a `linkedin_url` that is not `/in/<slug>` with a non-empty slug, or is a `/pub/`,
  `/groups`, `/company`, `/school` or `/profile/view` URL;
- it is a `facebook_url` that is a bare host, `profile.php` without an id, or `/groups` or
  `/pages`;
- it is a handle that is empty after stripping `@`, or one of the placeholder keys.

An otherwise valid non-linkable value is a Claim with `params.linkable = false`: shown on the
card, never a tenure, never a locator, never a merge.

### 2. Link key

`link_key(claim) -> LinkKey | None` returns `(identifier_type, scoped_value)`:
- global types (email, phone, `imessage_handle`, `whatsapp_jid`, public profile URLs):
  `scoped_value` is the normalized value;
- tenant-scoped types (`issuer_scoped` in row 3a's `HANDLE_SERVICE_MAP`): `<issuer>/<normalized>`
  from `params.issuer`;
- `None` when `is_linkable_key` fails, or a tenant-scoped Claim has no issuer (stored
  `linkable = false`, reason `issuer_missing`).

`identifiers.normalized_value` stores `scoped_value`, so the existing one-open-holder index is
issuer-scoped without a schema change.

### 3. `key_status`

Claimants of key k at instant t: distinct live lineages whose governing statement for k at
`(as_of = t, known_at)` (row 3a survivorship) is an `owner` or `source` `assert`. Agent and
inferred Claims are never claimants. In order:

1. **shared**: an owner `identifier_shared` statement governs k at t, or three or more
   claimants. No holder, no locator, no blocking key, scores `shared_identifier` (weight 0). An
   owner `identifier_personal` statement removes the three-claimant trigger.
2. **held(P)**: exactly one claimant, or exactly one `owner` claimant over `source` ones.
3. **contested(A, B)**: two claimants at the same best tier. No holder; queued once
   (`producer = "contested_identifier"`); reads `different / conflict` until the owner decides.
4. **unheld**: no claimant.

### 4. Tenure and reconciliation

A tenure is a maximal run of `held(P)`. `identifiers` materializes `held` runs only, so shared,
contested and unheld instants have no row and coexist with the single-holder index. A
transferred number is consecutive `held` runs, never a contest.

`reconcile_tenure(conn, k)` is the **only** writer of `identifiers` and recomputes k's rows and
review item in the same transaction as: assert, replace, retire, deny, retract; source
withdrawal and card retirement; promotion; `identifier_shared` / `identifier_personal`;
`ucontacts migrate origin`; merge, undo and split (claimants are counted over lineages); and
forget (row 2c's cascade calls it). A released value is acquirable from the previous holder's
`valid_to`, denial or withdrawal boundary; a future-dated Claim opens its run at `valid_from`;
a stale re-import of a denied value adds no claimant.

**Replay** (row 1b's staged rebuild) calls `reconcile_tenure` before the attachment step, so no
stale value is matchable mid-replay. **`reset_identity_projection`** deletes `identifiers` as
before; the rebuild re-derives every row from Claims.

**Cutover.** On landing, under row 1a's maintenance lock, `reconcile_tenure` runs for every key
present in Claims or `identifiers`. Rows with non-linkable keys, agent-only backing or
contested claimants close; the run reports counts per outcome, never values.

### 5. Card-ambiguous links without stubs (MODIFIED baseline)

`_resolve_blocked_hard` no longer calls `_quarantine_disputed_identifiers`: no stub person and
no stub veto pairs are created. Two cards with contradicting names claiming the same hard
value over overlapping instants make the key `contested`; the `ambiguous_hard_link` review
candidate is queued whatever its score. Existing stubs are retired by the cutover: their
quarantined values re-derive from Claims, and the stub's veto pairs are kept as audit history
but no longer block anything. Bridge holds for a record whose keys reach two live people stay
row 0c's (one item per card).

### 6. Lookups and writes

`lookup_identifier(value, issuer?, as_of)` builds the `LinkKey` and returns `key_status` at
`as_of`: the holder for `held`, `contested` or `shared` with no holder otherwise;
`issuer_required` for a tenant-scoped value without an issuer. Email-family equivalence is kept.

`update_contact` (row 3a) gains: for `contested` or `shared`, the value is stored and the op
reports `conflict: identifier_contested` or `outranked`, never naming a holder.

A single-timeline test drives the card, `lookup_identifier`, scoring and replay through a
correction, a number transfer, a second and third claimant, a split and a replay.

## Review responses (condensed, carried from `contact-facts-ledger`)

| Finding | Response |
|---|---|
| Codex verify 9, 11 — contest and sharing have incompatible holder rules | §3 counts claimants before any tenure; §4 materializes `held` only. |
| Codex 2 — one record fuses two people | Contests never merge (§3); record-level bridge holds are row 0c's. |
| Coordinator — placeholder and role values | §1 at the ingest boundary. |
| **Order review 2026-12-07** — agy 13d: missing MODIFIED deltas for `identifiers` schema/reset and quarantine stubs | Both added here (universal-schema, identity-resolution). |
| agy 10 — ledger oversized | This row is the holder-rule half; Claims are row 3a. |

## Risks / Trade-offs

- **`reconcile_tenure` cost** is per changed key, one indexed read across Claims.
- **Cutover closes tenures** for agent-only and non-linkable keys, so some exact lookups stop
  resolving until the owner promotes or migrates them. Loud beats a silent authority raise.
- **Role mailboxes no longer link**, even where one person really uses `info@` alone. The
  value stays visible evidence by design; the person is still found by their other keys.
