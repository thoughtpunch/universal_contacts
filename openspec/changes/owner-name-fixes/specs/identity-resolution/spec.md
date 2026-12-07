## ADDED Requirements

### Requirement: Merge chooses the display name inside the merge transaction
Every merge SHALL choose the survivor's display name inside the merge transaction with one deterministic rule and SHALL record it in the snapshot as `name_effect` (`before`, `after`, `basis`). Precedence: an explicit owner name; then a standing owner assertion in either lineage; then a corroborated full name over a fragment, nickname or run-together handle of it. Conflicting owner assertions, or token-inconsistent full names, SHALL be a conflict that is never silently resolved.

#### Scenario: First name loses to the full name
- **WHEN** the owner merges a record named "Alex" (older, so kept) with a record named "Alex Rivera" observed from Apple Contacts
- **THEN** the survivor is named "Alex Rivera" and the merge snapshot records `name_effect = {before: "Alex", after: "Alex Rivera", basis: "corroborated_full"}`

#### Scenario: Run-together handle loses to the spaced name
- **WHEN** the kept record is named "Alexrivera" and the absorbed record is named "Alex Rivera"
- **THEN** the survivor is named "Alex Rivera"

#### Scenario: Conflicting full names are asked
- **WHEN** the owner runs `same-person` with `--yes` and no `--name` for records named "Jordan Lee" and "Jordan Park"
- **THEN** nothing is merged and the command fails with `NameChoiceRequiredError` whose `user_action` names `--name` and both choices

#### Scenario: Owner choice is part of the merge
- **WHEN** the owner runs `merge <candidate> --name "Jordan Park" --yes`
- **THEN** one transaction merges the pair, sets the name, records an owner correction, and the merge event's `name_effect.basis` is `owner_choice`

#### Scenario: Automatic merge never guesses a name
- **WHEN** a merge with no owner in the loop meets two token-inconsistent full names
- **THEN** the survivor keeps its current name and an open name-choice question naming both choices appears in `review`

#### Scenario: Owner assertion on the absorbed side
- **WHEN** the owner had corrected the absorbed person's name to "Sam Taylor" and the survivor is named "Sammy"
- **THEN** the survivor is named "Sam Taylor" with basis `owner`

#### Scenario: Deterministic choice
- **WHEN** the same two records are merged in two fresh stores
- **THEN** both choose the same name and basis

### Requirement: Merge preview shows the name it will keep
`preview_merge` and the review-queue preview SHALL show the name the merge will keep and its basis, or, on a conflict, every choice with its source and when it was last observed. The confirmation token SHALL cover the chosen name and any owner-supplied name.

#### Scenario: Preview names the outcome
- **WHEN** the owner previews a merge of "Alex" and "Alex Rivera"
- **THEN** the preview says the merged person keeps the name "Alex Rivera" and why

#### Scenario: Name changed after the preview
- **WHEN** a sync promotes a new name on one record between the preview and the confirmation
- **THEN** the confirmation is refused because the token no longer matches and nothing is merged

### Requirement: Undo restores a merge-induced name and keeps later owner edits
Undoing a merge SHALL restore the survivor's pre-merge name when the merge changed it and the survivor still carries the merge's name, and no owner name assertion on the survivor is newer than the merge other than the one the merge wrote. A name the owner set after the merge SHALL be kept. A merge event without `name_effect` SHALL undo exactly as before.

#### Scenario: Undo reverts the merge's name
- **WHEN** a merge renamed "Alex" to "Alex Rivera" and the owner undoes it
- **THEN** the restored survivor is named "Alex" and the merge's own owner-choice correction is retracted by a compensating row

#### Scenario: Later rename survives undo
- **WHEN** after the merge the owner ran `rename <person> "Alexandra Rivera"` and then undoes the merge
- **THEN** the survivor keeps "Alexandra Rivera"

### Requirement: Accepting a review candidate inherits owner assertions
`accept_merge` SHALL apply inherited owner assertions (display name and entity kind) inside the same transaction as the merge, exactly as owner merges and syncs do.

#### Scenario: Review-queue merge keeps the owner's name
- **WHEN** the owner accepts a review candidate whose absorbed person carries an owner name correction and the survivor has none
- **THEN** immediately after the accept, before any sync, the survivor shows the owner's corrected name

### Requirement: Owner rename keeps the old name
`ucontacts rename PERSON NEW_NAME` SHALL record an owner `preferred_name` correction and SHALL keep the previous display name as a name variant with source `owner_rename`, in one transaction, so resolve and search still find the person by the old name.

#### Scenario: Rename keeps the old name searchable
- **WHEN** the owner renames "Alexrivera" to "Alex Rivera"
- **THEN** `show` displays "Alex Rivera", `resolve "Alexrivera"` still returns the person, and the correction appears in `corrections`

### Requirement: Owner-hidden names are never displayed
The owner SHALL be able to mark a recorded name of a person as hidden (`rename --hide-old`, `rename PERSON --hide NAME`) and clear it (`--unhide`). A hidden name SHALL never be chosen as a display name by merge, promotion, owner-assertion inheritance or export, SHALL survive merge, undo and projection rebuild, and SHALL remain retrieval evidence returned with `name_hidden: true`. Hiding the current display name without a replacement SHALL be refused.

#### Scenario: Former name hidden
- **WHEN** the owner runs `rename <person> "Jordan Park" --hide-old` on a person displayed as "Jordan Lee", and a later sync observes "Jordan Lee" five more times
- **THEN** the person is still displayed as "Jordan Park", and a search for "Jordan Lee" returns them labelled as a hidden name

#### Scenario: Hidden name never wins a merge
- **WHEN** a person with hidden name "Jordan Lee" is merged with a record named "Jordan Lee"
- **THEN** the survivor's display name is not "Jordan Lee"

#### Scenario: Hiding the only name is refused
- **WHEN** the owner runs `rename <person> --hide <current display name>`
- **THEN** the command refuses with a `user_action` naming `rename PERSON NEW_NAME --hide-old`
