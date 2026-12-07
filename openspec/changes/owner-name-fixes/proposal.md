# Proposal: Merges keep the right name (`owner-name-fixes`)

Roadmap row **0a** (Phase 0, parallel with `writeback-feasibility-spike`). No dependencies.

## Prior Art

Repositories checked on 2026-12-07; nothing new is added.

**Reused, from this repository:**
- `merge.execute_merge` and its `MergeSnapshot` (the one merge primitive, `merge-provenance-undo`).
- `same_person.preview_merge` / `confirm_merge` and their state-bound confirmation token.
- `engine.correct_person(field="preferred_name")`, `storage.owner_asserted_preferred_name`,
  `storage.effective_owner_preferred_name` and `engine._apply_inherited_owner_assertions`
  (owner name assertions read through the merge lineage, held when the lineage disagrees).
- `name_variants`, `_record_name_variant` and its promotion hierarchy.
- `merge_undo._survivor_name_after_undo`.

**Reused libraries (already dependencies):** `nameparser` (token split of a display name),
the existing `unidecode` folding in `name_normalization` (to detect a run-together
handle such as `alexrivera` for "Alex Rivera"), `nicknames` (a nickname is a fragment, not a
conflict).

**Reused as ideas:** MDM survivorship (Reltio, Informatica): a per-field rule with a trust order,
and "ask a data steward" on a conflict instead of picking.

**Built here, and why:** the name rule itself (owner assertion > corroborated full source name >
fragment or handle; conflicts asked), its place inside the merge transaction, and the undo rule.
No library chooses a display name with owner-assertion precedence and reversible provenance.

## Why

During today's cleanup the owner merged duplicates and several survivors kept the poorer name:

- a bare first name ("Alex") won over the full name ("Alex Rivera") on the other record;
- a run-together handle ("Alexrivera") won over the spaced full name;
- once, a former name the person no longer uses won over their current name.

Root causes, from the code:

1. `pick_survivor` keeps the older record, and the survivor keeps **its own** name. Nothing
   compares the two names.
2. `merge --name` / `same-person --name` rename **after** the merge, in a second transaction, so
   the merge event does not know the chosen name and undo cannot restore it.
3. `merge_undo._survivor_name_after_undo` reverts only a name an *import* promoted; an
   owner-merge-induced name is never reverted.
4. `engine.accept_merge` does not call `_apply_inherited_owner_assertions`, so a review-queue
   merge drops the absorbed person's owner-corrected name until some later pass.
5. `correct … preferred_name` overwrites the name and does not keep the old one as a variant, and
   there is no way to say "never show this name" for a former name.

## What Changes

- **Name chosen inside the merge.** `execute_merge` computes the survivor's display name from both
  records with one deterministic rule and stores it, with its basis, in the merge snapshot:
  1. a standing owner assertion on either side of the lineage wins; two different ones are a
     conflict;
  2. else a **corroborated full name** (two or more name tokens, observed from an owner-configured
     address-book source or on at least two records) wins over a **fragment** (a name that is a
     token prefix of the other, such as a first name or a nickname of it) or a **handle** (a name
     with no spaces whose folded form equals the folded concatenation of the other name's
     tokens, or an opaque/email-local-part placeholder);
  3. two credible full names that are not token-consistent ("Jordan Lee" and "Jordan Park", which
     may be a former name) are a **conflict**: the owner is asked, never silently picked.
- **Preview shows it.** `preview_merge` and the review-queue preview show the name the merge will
  keep, its basis, and on a conflict the choices. The confirmation token covers the chosen name.
  An owner merge with a conflict requires `--name` (or an interactive choice); `--yes` without one
  refuses with `NameChoiceRequiredError`.
- **Automatic paths never guess.** A merge with no owner in the loop (if any remains after the
  stricter bridge rule in 0b) keeps the survivor's current name on a conflict and records an open
  `name_choice` question.
- **Undo restores a merge-induced name.** Undo restores the survivor's pre-merge name when the
  merge changed it and the survivor still carries the merge's name. A name the owner set after the
  merge (rename, correction, a later merge's owner choice) is kept.
- **`accept_merge` inherits owner assertions** in the same transaction, like every other merge
  path.
- **`ucontacts rename PERSON NEW_NAME`** wraps `correct PERSON preferred_name NEW_NAME`, keeps the
  old name as a `name_variants` row (source `owner_rename`) so search and resolve still find the
  person by it, and `--hide-old` marks the old name as one never to show. `rename PERSON --hide
  NAME` / `--unhide NAME` mark or clear any recorded variant.
- **Hidden names.** A hidden name stays retrieval evidence (resolve and search still find the
  person by it, labelled "a name you hid") but is never chosen as the display name by merge,
  promotion, inheritance or export.
- `merge --name` and `same-person --name` pass the name into the merge instead of renaming
  afterwards.

## Capabilities

### Modified Capabilities
- `identity-resolution`: merge name selection, undo of a merge-induced name, owner-assertion
  inheritance on `accept_merge`, owner rename and hidden names.
- `universal-schema`: hidden names and the merge snapshot's name effect.

## Impact

- `merge.py` (`choose_merge_name`, snapshot field), `same_person.py`, `review.py`,
  `merge_undo.py`, `engine.py` (`accept_merge`, `rename_person`, `hide_name`), `storage.py`
  (additive column), `cli.py` (`rename`, `merge`/`same-person --name`), `mcp_server.py` preview
  text only.
- One additive column (`name_variants.hidden_by_owner_at`) and an optional snapshot field
  (`name_effect`, snapshot version unchanged; absent on older events means "no name effect").
- No new dependency. No new MCP tool.

## Out of scope

- Re-scoring past merges or bulk-renaming existing people. The owner fixes those with `rename`.
- Locale-aware nickname folding (after 1.0) and name folding changes (`name-folding-and-scorer-v3`).
- Card-level bridge review (`owner-bridge-review`).
