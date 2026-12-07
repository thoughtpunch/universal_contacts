# Design: Card review items for bridging cards

## Context

After 0b, `process_signal` routes a signal whose hard identifiers are held by two or more live
people to `_resolve_blocked_hard`, which merges nobody, attaches the signal to its own card's
person or a new stand-alone person, adds only values nobody else holds, and queues every person
pair as an `ambiguous_hard_link` candidate. For a card-ambiguous claimant it first quarantines the
disputed value onto a stub. The owner then sees "are A and B the same?" for people who are not.

## Decisions

### D1. When an item is raised

An item is raised when an ingested **card** (a signal with an `apple_contact_id`, a file-import
record key, or another trusted card source) has hard identifiers held by **two or more** live
people other than the card's own person, or by one other person when the hold rule blocked the
link (veto, card-ambiguous, contested key). One item per `(source, card_id, content_digest)`.
Signals without a card (agent evidence, messages) keep today's behaviour; they are out of scope.

### D2. Tables (additive, encrypted store once `vault-encryption-and-lock` lands)

| Table | Category | Columns |
|---|---|---|
| `card_review_items` | `STATE_META` | `item_id` (UUID v7), `source`, `card_id`, `card_revision` (= `directory_cards.content_digest`), `held_person_id`, `status` (`open`, `deferred`, `attached`, `separated`, `superseded`), `decision_target_person_id`, `merge_event_id`, `decided_by`, `decided_at`, `created_at`, `updated_at`; unique open item per `(source, card_id)` |
| `card_review_values` | `STATE_META` | `item_id`, `identifier_type`, `normalized_value`, `holder_person_id` (NULL = nobody), `role` (`linked_to_held`, `points_to_other`, `disputed`) |
| `card_decisions` | `LOG_APPEND` | `source`, `card_id`, `card_revision`, `decision`, `target_person_id`, `item_id`, `decided_by`, `decided_at` |

`card_review_values` holds contact values and is purged by forget for any person it names; when the
held person is forgotten the item is closed `superseded`.

### D3. What the hold does with values

- Values nobody holds → attached to the held person, as today.
- Values held by another person → **not** moved, **not** quarantined. Recorded on the item as
  `points_to_other` (one holder) or `disputed` (two or more holders) with their holders.
- The arrival-time `_quarantine_disputed_identifiers` call is removed. If no caller remains, the
  function and its tests are deleted (no dead code); existing stubs and their correction trail stay.

### D4. Actions

All actions are owner decisions: preview (CLI or MCP) returns a token over
`{item_id, card_revision, held_person state, each holder's identifier rows for the item values}`;
commit is CLI (`ucontacts card attach|separate|defer <item> [--to <person>] --token <t>`, or
interactive in `ucontacts review`). A stale token refuses.

- **attach `<person>`** (must be one of the item's holders): `execute_merge(survivor=<person>,
  absorbed=held_person, merge_type="card_attach", source="cli")` when the held person was created
  for this card and holds nothing else; when the held person is an established person (the card's
  own earlier record), attach instead binds only the card's record key and its non-disputed values
  — implemented as a split of the card's values off the held person followed by a merge into the
  target, both undoable. `points_to_other` values for a third person stay with that person. A
  `card_decisions` row records the decision; the item becomes `attached` with the merge event ID.
- **separate**: no identity change; `card_decisions` row; item `separated`. A re-ingest of the same
  `card_revision` raises nothing; a new revision whose values still bridge raises a new item that
  shows the previous decision.
- **defer**: item `deferred`; still answerable; listed after `open`.
- **undo**: `undo-merge` of the attach event reopens the item (`open`) and appends a
  `card_decisions` row with `decision = undone`.

No action inserts a person–person veto or an identifier-level suppression.

### D5. Revision binding

On every ingest of a card with an open or deferred item, if `content_digest` differs from
`card_revision`, the item is closed `superseded` and D1 re-evaluates the new revision. A decided
item's `card_decisions` row is matched by `(source, card_id, card_revision)`.

### D6. Review surfaces

- `ucontacts review` shows card items before person pairs:
  `Card "Pat Example" (Apple Contacts, iCloud) — email pat@example.com → Jamie Example; phone +1 555-0142 → Pat Example. Whose card is this?  [a] Jamie Example  [b] Pat Example  [s] its own person  [d] later`.
- `ucontacts review cards [--json]` lists items; `card show <item>` prints the value table.
- MCP: items appear in the review listing with `kind: card` and can be previewed; no commit.
- Logs: counts and item IDs only.

### D7. Migrating existing pairs

`ucontacts maintenance migrate-bridge-pairs [--dry-run]` (also run once by the migration runner,
idempotent):

1. For every stored card in `directory_cards`, evaluate D1 against current holders using
   `directory_identifiers` (read-only; no identity change, no quarantine) and raise items.
2. For every open (`pending`, `asked`) `merge_candidates` row with `source = ambiguous_hard_link`:
   if one card item names both of its people (as held person or holders) → set status `superseded`,
   reason `card_review`, and write a `corrections` audit row.
3. Remaining such pairs stay open; `review` words them "these two share an identifier" and offers
   the existing pair actions. The report gives counts: items raised, pairs superseded, pairs left.

Earlier quarantine stubs are not reversed automatically; each is listed in the report by count and
remains undoable through the existing correction trail.

## Risks / Trade-offs

- **Attach of an established held person** needs a split then a merge; both are undoable, but the
  preview must show both steps. Kept explicit rather than inventing a new primitive before 1a.
- **Dropping arrival quarantine** means a shared household email stays with its first holder until
  the owner decides. That is the honest state: no review has happened yet, and the item says so.

## Migration Plan

1. Additive DDL for the three tables; idempotency test; reset keeps `card_decisions` (owner
   decisions) and recomputes items.
2. Run D7 once; report counts.
