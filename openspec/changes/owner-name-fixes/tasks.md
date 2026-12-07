# Tasks: Merges keep the right name

## 1. Name rule
- [ ] 1.1 Write failing behavioural tests first (CLI and engine, synthetic names only): first-name fragment loses to full name; run-together handle loses to spaced full name; nickname fragment loses; two token-inconsistent full names (one a former name) refuse an owner merge without `--name`; owner assertion on the absorbed side wins
- [ ] 1.2 `merge.choose_merge_name` (pure) with the classification table and rule in design D1; determinism test

## 2. Merge transaction and preview
- [ ] 2.1 `execute_merge(name=..., name_policy=...)`; snapshot `name_effect`; `NameChoiceRequiredError` with `user_action`
- [ ] 2.2 `preview_merge` and the review preview show the chosen name and basis or the choices; token covers the name
- [ ] 2.3 `merge --name`, `same-person --name`, `accept_candidate(preferred_name=)` pass the name into the merge; remove the post-merge `correct_person` calls
- [ ] 2.4 Automatic-path conflict keeps the survivor's name and records `name_choice_open`; `review` lists and closes it

## 3. Undo and inheritance
- [ ] 3.1 `_survivor_name_after_undo` reads `name_effect`; compensating correction for a merge's `owner_choice`; import path unchanged
- [ ] 3.2 Tests: undo restores a merge-induced name; a rename after the merge survives undo; an older event without `name_effect` undoes unchanged
- [ ] 3.3 `engine.accept_merge` calls `_apply_inherited_owner_assertions` in its transaction; test that an absorbed person's owner-corrected name is on the survivor right after a review-queue merge

## 4. Rename and hidden names
- [ ] 4.1 Additive `name_variants.hidden_by_owner_at`; migration idempotency test; reset re-applies hides
- [ ] 4.2 `rename_person`, `hide_name`, `unhide_name`; old name kept as `owner_rename` variant
- [ ] 4.3 Hidden names skipped by promotion, merge choice, inheritance and display; still retrieved with `name_hidden: true`; carried and restored through merge and undo
- [ ] 4.4 CLI `rename` (`--hide-old`, `--hide`, `--unhide`, `--json`); refusing to hide the current name without a replacement

## 5. Prove
- [ ] 5.1 A test for every scenario in the spec deltas
- [ ] 5.2 100% line and branch coverage on changed code (`pytest --cov --cov-branch`), hermetic
- [ ] 5.3 Owner smoke, aggregates only: `merges --json` on the owner's store counts survivors whose name is a fragment or handle of an absorbed name (reported, not changed)
- [ ] 5.4 README: `rename` and hidden names; `openspec validate --all --strict`; `uv run ruff check` on touched files; quote the commit measured at
