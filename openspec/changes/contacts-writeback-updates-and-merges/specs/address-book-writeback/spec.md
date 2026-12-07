## ADDED Requirements

### Requirement: Written values follow assertion tiers
Update items SHALL write values only from `owner` and `source` Claims, plus `agent` values when the owner passes `--include agent` for that plan, each listed with its tier. `inferred` values and `phone_location` values SHALL never be written. A retire SHALL be planned only for a value whose governing owner Claim is retired or denied.

#### Scenario: Agent value excluded by default
- **WHEN** a person's only Claim for a phone is an `agent` Claim and the plan has no `--include agent`
- **THEN** the number is not written and the plan reports it under `excluded_by_tier`

#### Scenario: Inferred value never written
- **WHEN** a person has an `inferred` email and a `phone_location`, and the owner plans with every option
- **THEN** neither appears in any plan item

#### Scenario: Owner retire
- **WHEN** the owner retired a phone number that is still on a card
- **THEN** the plan updates that card to remove the number

### Requirement: Merges per container
For a lineage with two or more cards in one container, the plan SHALL update one survivor card with the absorbed cards' values and SHALL delete each absorbed card only after that update is applied. The survivor is the owner's `--survivor`, else the card with most modelled values, else the lowest native ID; the Me card always survives. Cards in different containers SHALL NOT be deleted without `--home`.

#### Scenario: Same-container duplicate
- **WHEN** a person has two iCloud cards and one has an email the other lacks
- **THEN** the survivor is updated with the email and the other card is deleted after the update is applied

#### Scenario: Survivor update skipped
- **WHEN** the survivor's update is skipped as stale
- **THEN** every delete depending on it is skipped `dependency_skipped`

#### Scenario: Cross-container duplicate without a home
- **WHEN** a person has one iCloud card and one Google card and no `--home` is given
- **THEN** no card is deleted and each card is enriched only with values allowed into its own container

### Requirement: Values stay in their account by default
A `source` value SHALL NOT be written into a container unless a card of that person in that container supports it or the owner passes `--cross-account`.

#### Scenario: Personal value stays out of a work account
- **WHEN** a phone is supported only by an iCloud card and the person also has a Google card
- **THEN** without `--cross-account` the number is not written to the Google card

### Requirement: Write ledger and read-back filtering
Each written value SHALL get a write-ledger row with its native ID, governing tier and original Claim IDs in the outcome transaction. The Apple Contacts sync SHALL tag values matching a ledger row for the same native card before unification: an `owner` or `agent` value SHALL record no Claim; a `source` value SHALL record a source Claim naming `carried_from` and `carried_by`.

#### Scenario: Crash after the save
- **WHEN** the process dies after an update is saved and before its outcome, and the owner syncs
- **THEN** reconcile marks it `applied`, writes its ledger rows, and the sync records no new Claim for the written values

#### Scenario: Unified ID changes between push and sync
- **WHEN** Apple re-keys the unified contact holding a native card we wrote, before the next sync
- **THEN** the written values still match their ledger rows by native ID and no new Claim is recorded for them

#### Scenario: Value carried off a deleted absorbed card
- **WHEN** a source email from an absorbed card is written to the survivor and the absorbed card is deleted
- **THEN** after the next sync the email is governed by a source Claim whose `carried_from` lists the absorbed card's original Claim IDs

### Requirement: Zero authority increase
After any push and the sync that follows it, no value's governing tier SHALL be higher than at plan time, and every ledger row for a `source` value SHALL name its original Claim IDs.

#### Scenario: Crash matrix keeps authority
- **WHEN** a fault is injected at each update and merge step and a sync follows each
- **THEN** every written value's governing tier is at most its plan-time tier

### Requirement: Merge loss accounting and carrying
For every absorbed-card delete and value removal, the plan SHALL classify each property as `carried`, `present`, `retired` or `lost`, including values the survivor's container cannot hold. A lost entry SHALL block the item until the owner records `push accept-loss` or `push carry`.

#### Scenario: Absorbed card holds a photo
- **WHEN** an absorbed card has a photo and the survivor has none
- **THEN** the delete is `blocked_loss` listing `photo`, and after `push carry` the photo is copied verbatim to the survivor before the delete

#### Scenario: Survivor's container cannot hold a value
- **WHEN** a merge would carry a value the survivor's container type cannot store
- **THEN** the delete is blocked, the value is listed as `unrepresentable`, and the vault's Claim is unchanged

### Requirement: Multivalue updates only where feasibility is proven
An update that replaces a multivalue field SHALL run automatically only where the recorded `multivalue_update` verdict for its container type and macOS major is `proven`; elsewhere it SHALL be planned `owner_operated` and never applied by the tool.

#### Scenario: Not proven for the container
- **WHEN** the verdict marks On My Mac `multivalue_update` as `not_proven`
- **THEN** a planned phone-list update on an On My Mac card is `owner_operated` and apply does not write it

### Requirement: Update undo and write limits
`push undo` SHALL revert an updated card only while its digest equals the recorded post-write digest, else skip it `changed_since_push` and name `push archive export`. One apply SHALL perform at most 100 writes by default (`--max-writes`); the rest stay pending.

#### Scenario: Card changed after the push
- **WHEN** an updated card was edited on a phone after the push
- **THEN** undo skips it `changed_since_push` and names `push archive export`
