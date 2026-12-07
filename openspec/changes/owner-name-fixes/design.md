# Design: Merges keep the right name

## Context

`execute_merge` is the one merge primitive. It keeps the survivor's `preferred_name` untouched;
the survivor is the owner or the older record (`pick_survivor`). Owner names live in
`corrections` (`correction_type = identity`, `field = preferred_name`) and are read through the
lineage by `effective_owner_preferred_name`, which returns `(name, inherited, held)`.
`_apply_inherited_owner_assertions` applies an unopposed inherited name and withdraws it on undo;
it runs after sync, rebuild and owner merges, but not after `engine.accept_merge`.
`--name` on `merge` and `same-person` renames in a second transaction after the merge commits.

## Decisions

### D1. One pure name rule, `choose_merge_name(survivor, absorbed) -> NameChoice`

Input, per side: the current `preferred_name`, the standing owner assertion through the lineage,
the `name_variants` rows with their sources and counts, and the owner-hidden set.
Output: `NameChoice{name, basis, choices}` where `basis` is one of
`owner`, `corroborated_full`, `full`, `kept` (both names equal or both weak), `conflict`.

Classification of a candidate name `n` against the other side's name `m`:

| Class | Test (after `name_normalization` folding and `nameparser` token split) |
|---|---|
| `hidden` | the owner hid `n` on either person (D5) |
| `handle` | `n` has no whitespace and folds to the concatenation of `m`'s tokens, or `n` is opaque / an email local part (`is_opaque_identity_name`, `email_local_part` source) |
| `fragment` | `n`'s tokens are a proper prefix-subset of `m`'s tokens, or `n` is a nickname (`nicknames`) of `m`'s first token and `m` has a surname |
| `full` | two or more tokens, not a handle |
| `single` | one token, not a fragment of `m` |

A `full` name is `corroborated` when a `name_variants` row for it has a trusted address-book source
(`apple_contacts`, a file import) or the name was observed on two or more records of the lineage.

Rule, first match wins:

1. Owner assertions: if exactly one distinct owner-asserted name exists across both lineages and it
   is not hidden → that name, basis `owner`. Two different owner-asserted names → `conflict`
   (this is the existing "held" case, now surfaced in the preview instead of after the fact).
2. Drop `hidden` names. If both current names are equal → `kept`.
3. If one side is `full` and the other is `fragment` or `handle` of it → the full name, basis
   `corroborated_full` or `full`.
4. If both are `full`: token-consistent (one's tokens contain the other's, e.g. a middle name) →
   the one with more tokens, corroborated first; otherwise → `conflict`, `choices` = both names
   with their sources and the date each was last observed (a former name usually has an older
   last-observed date, which the preview shows but does not act on).
5. Otherwise → `kept` (the survivor's current name).

The rule is pure, deterministic, no model call, and has a determinism test.

### D2. Chosen inside the merge transaction

`execute_merge` gains `name: str | None` (an owner choice) and `name_policy: "owner" | "auto"`.
Inside the transaction, after the capture step:

- an explicit owner `name` → applied, basis `owner_choice`, and recorded as an owner correction
  on the survivor (same row shape as `correct_person`) so it stands against later promotion;
- else `choose_merge_name` → on `conflict` with `name_policy = owner`, the merge refuses before
  mutating (`NameChoiceRequiredError`, `user_action` names `--name`); with `name_policy = auto` the
  survivor keeps its name and a `name_choice` question is recorded (D6);
- else the chosen name is written to the survivor.

The snapshot gains `name_effect = {before, after, basis}` (`after == before` when nothing changed).
The snapshot model adds the field as optional; events without it read as "no name effect".

### D3. Preview binds the name

`preview_merge` and the review-queue preview (`review.py`, `cli review`) call `choose_merge_name`
and show `keeps name: <name> (<basis>)` or, on a conflict, the choices. `result_name` comes from
the rule, not from the kept record. The confirmation token's payload includes `name_choice` and the
owner's `--name`, so a name that changed between preview and confirm refuses the merge.
`merge --name` and `same-person --name` pass `name` to the merge; the post-merge
`correct_person` call is removed. `accept_candidate(preferred_name=...)` does the same.

### D4. Undo restores a merge-induced name

`_survivor_name_after_undo` generalizes from import effects to `name_effect`:

- the merge changed the name (`after != before`), and
- the survivor's current name equals `after`, and
- no owner correction or rename on the survivor is newer than the merge event, other than the one
  the merge itself wrote under `owner_choice`

→ restore `before`, and retract the merge's own `owner_choice` correction with a compensating
correction row (append-only). Otherwise keep the current name. The import-effects path keeps
working (an import rename is a `name_effect` with basis `import`). The undo token covers the
decision.

### D5. Rename and hidden names

- `PeopleEngine.rename_person(person, new_name, *, hide_old, reason, source)`:
  in one transaction, `correct_person` semantics (owner correction row), then
  `upsert_name_variant(old, source="owner_rename")`, then, with `hide_old`, `hide_name(old)`.
- `hide_name(person, name)` / `unhide_name(...)` set or clear
  `name_variants.hidden_by_owner_at` and write a `corrections` row
  (`correction_type = name_hidden` / `name_unhidden`). Hiding the current display name is refused
  unless a replacement is given in the same call (`rename --hide-old`).
- Hidden names are skipped by `_record_name_variant` promotion, by `choose_merge_name`, by
  `_apply_inherited_owner_assertions` (an inherited owner name the owner later hid on the survivor
  does not apply), and by every display surface. They stay in FTS and in resolve/search retrieval,
  with `name_hidden: true` on the hit so the CLI can label it.
- Hidden flags carry through `carry_name_variants` and are restored by undo
  (`restore_name_variants` round-trips the column).
- CLI: `ucontacts rename PERSON NEW_NAME [--hide-old] [--reason TEXT] [--json]`,
  `ucontacts rename PERSON --hide NAME`, `ucontacts rename PERSON --unhide NAME`.
  `correct` stays as is; `rename` is the owner-facing wrapper.

### D6. `name_choice` questions

Storing an automatic-path conflict as a `merge_candidates` row would overload the pair queue, so
it is stored as a `corrections` row of type `name_choice_open` naming the person and the
two choices (no new table). `ucontacts review` lists open name choices after pairs; answering is a
`rename`. The question closes when any owner name assertion lands on that person.

### D7. `accept_merge` inherits owner assertions

`engine.accept_merge` calls `_apply_inherited_owner_assertions(conn, now)` inside its
`BEGIN IMMEDIATE` transaction after `merge_ops.accept_merge`, matching `merge_persons` and the
sync paths. D1 rule 1 already uses the inherited assertion for the name; this call keeps
entity-kind inheritance and the held-count consistent too.

## Risks / Trade-offs

- **Two genuine full names with no conflict signal** (a married name on one card, a maiden name on
  the other) are asked, which costs the owner one choice per merge. That is the point.
- **Token tests on non-Latin names** may classify a full name as `single`. Then rule 5 keeps the
  survivor's name, which is today's behaviour, so nothing regresses; `name-folding-and-scorer-v3`
  improves folding later.
- **Hidden names still match.** A former name the owner hid still resolves to the person; that is
  intended (old messages use it), and the hit says so.

## Migration Plan

1. `add_column_if_missing(name_variants, hidden_by_owner_at TEXT)`; idempotent; a projection reset
   keeps owner hides by re-applying `name_hidden` corrections on rebuild.
2. Snapshot model: optional `name_effect`; no data migration.
3. No backfill of past merges.
