## ADDED Requirements

### Requirement: Forget records native card tombstones
When a person is forgotten, a record tombstone SHALL be written for each of that person's native cards, keyed by container and native card ID rather than the unified card ID, before the person's push inventory rows are purged. No contact value SHALL be kept.

#### Scenario: Unified ID changes after forget
- **WHEN** Apple re-keys the unified contact of a forgotten person's card after the forget
- **THEN** the card's native record key still matches its tombstone

### Requirement: Owner-approved cleanup of a forgotten person's cards
With `--include-forgotten`, the plan SHALL offer a delete-only `forget_delete` item for each native card whose native record key matches a record tombstone, bound to the card digest and forget epoch, and listed without names. Identifier matches alone SHALL NOT qualify.

#### Scenario: Identifier match alone does not qualify
- **WHEN** a card shares a forgotten person's email but its native record key matches no tombstone
- **THEN** no `forget_delete` is planned for it

### Requirement: Live holders protect a card
A `forget_delete` SHALL be withheld as `live_holder` when the card's record is a member of a live person or the card carries a hard identifier a live person currently holds, checked at plan and again at apply.

#### Scenario: Shared number is not deleted
- **WHEN** a tombstoned card also holds a phone a live person currently holds
- **THEN** it is withheld as `live_holder`

### Requirement: Forget-delete archives are erased and not undoable
A `forget_delete` item's archive SHALL be erased in the same transaction as its terminal outcome, or when its hold is resolved, and the item SHALL NOT be undoable.

#### Scenario: Archive erased at the outcome
- **WHEN** a `forget_delete` item reaches `applied`
- **THEN** its archive row is erased in the same transaction and `push undo` reports it as not undoable
