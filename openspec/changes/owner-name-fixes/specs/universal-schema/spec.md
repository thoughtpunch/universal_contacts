## ADDED Requirements

### Requirement: Owner-hidden name variants and merge name effects
`name_variants` SHALL carry a nullable `hidden_by_owner_at` column, added idempotently, set and cleared only by owner hide and unhide operations that each write a `corrections` row (`name_hidden`, `name_unhidden`). A projection reset SHALL re-apply standing hides from `corrections`. The merge snapshot SHALL carry an optional `name_effect` object (`before`, `after`, `basis`); a snapshot without it means the merge changed no name.

#### Scenario: Migration is idempotent
- **WHEN** the store is opened twice on a database created before this change
- **THEN** `hidden_by_owner_at` exists once and every existing variant has it NULL

#### Scenario: Hide survives a projection reset
- **WHEN** the owner hides a name and the identity projection is reset and rebuilt
- **THEN** the rebuilt variant row has `hidden_by_owner_at` set
