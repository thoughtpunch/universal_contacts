## ADDED Requirements

### Requirement: Owner-only plan and apply
The CLI SHALL compute address-book changes as a stored plan (`ucontacts push plan`) with a `plan_id`, and SHALL write to the address book only through `push apply <plan-id> --commit` run by the owner on the CLI. `push apply` without `--commit` SHALL be a dry run that writes nothing. No MCP tool SHALL create, apply, or undo a plan; MCP MAY return a read-only preview of a stored plan with `content_warning`.

#### Scenario: Dry run by default
- **WHEN** the owner runs `push apply <plan-id>` without `--commit`
- **THEN** every item is re-validated and reported with the outcome it would have, and the contact store, journal, receipts, and archives are unchanged

#### Scenario: MCP cannot apply
- **WHEN** an MCP client with every write family enabled lists tools
- **THEN** no tool creates, applies, or undoes a push plan, and the only push tool, if any, returns a stored plan's summary marked `content_warning`

#### Scenario: Expired plan
- **WHEN** `push apply` names a plan older than 7 days
- **THEN** it refuses with a typed error whose `user_action` is `push plan`, and writes nothing

### Requirement: Plan item kinds
A plan SHALL contain `update` and `delete` items only: deletes of cards of people the owner marked `remove` with `push remove`, merges expressed as an update of the surviving card followed by deletes of the absorbed cards, and field adds and retires. A retire SHALL be planned only for a value whose governing owner Claim is retired or denied.

#### Scenario: Only the owner removes a card
- **WHEN** an agent's evidence suggests a contact is dead but the owner has not run `push remove`
- **THEN** no delete is planned for that person's cards

#### Scenario: Owner retire
- **WHEN** the owner retired a phone number that is still on a card
- **THEN** the plan updates that card to remove the number

### Requirement: Written values follow assertion tiers
Values written SHALL come from `owner` and `source` Claims. `agent` and `inferred` values SHALL be excluded unless the owner opts in for that plan with `--include`, and each included value SHALL be listed with its tier.

#### Scenario: Agent value excluded by default
- **WHEN** a person's only Claim for a phone number is an `agent` Claim and the plan has no `--include agent`
- **THEN** the number is not written and the plan reports it under `excluded_by_tier`

#### Scenario: Opted-in inferred value is listed
- **WHEN** the owner plans with `--include inferred`
- **THEN** every inferred value the plan would write appears in `push show` with `asserted_by = inferred`

### Requirement: Merges per container
For a person whose lineage has two or more cards in one container, the plan SHALL pick one surviving card (the owner's `--survivor`, else the card with most modelled values, else the lowest native ID; the Me card always survives), plan one update carrying the absorbed cards' values, and plan one delete per absorbed card that depends on that update. Cards in different containers SHALL NOT be deleted unless the owner names a `--home` container. The plan MUST NOT attempt to link contacts.

#### Scenario: Same-container duplicate
- **WHEN** a person has two cards in the iCloud container and one has an email the other lacks
- **THEN** the plan updates the survivor with the email and deletes the other card, and the delete runs only after the update is applied

#### Scenario: Survivor update skipped
- **WHEN** the survivor's update is skipped as stale during apply
- **THEN** every delete depending on it is skipped with `dependency_skipped`

#### Scenario: Cross-container duplicate without a home
- **WHEN** a person has one card in iCloud and one in a Google account and no `--home` is given
- **THEN** no card is deleted and each card is enriched only with values allowed into its own container

### Requirement: Plans bind to card and vault state and items re-validate
Each item SHALL be bound to the card's content digest, the person's `person_id`, `contact_revision`, lineage sequence, governing Claim IDs, and the forget epoch. Apply SHALL re-validate every item immediately before writing it and SHALL skip, never retry, an item whose binding no longer holds, reporting `stale_remote`, `stale_local`, or `forgotten`.

#### Scenario: Card edited on a phone after planning
- **WHEN** a card's digest changed between plan and apply
- **THEN** that item is skipped `stale_remote` and the other items proceed

#### Scenario: Vault changed after planning
- **WHEN** the owner splits a person after planning
- **THEN** that person's items are skipped `stale_local`

### Requirement: Archive before every change
Before an item changes or deletes a card, apply SHALL store in the encrypted store a vCard and a full snapshot of every fetched key of that card, including photo bytes and note.

#### Scenario: Archive precedes the write
- **WHEN** a fault is injected immediately after the archive transaction of a delete
- **THEN** the archive row exists, the card still exists, and no journal intent exists for the item

### Requirement: Write-ahead journal and receipts
Apply SHALL commit a local journal intent carrying an author tag before each store write, SHALL save with that tag as the transaction author, and SHALL write the outcome and one receipt per written value, with its governing tier and Claim IDs, after verifying the card.

#### Scenario: Intent precedes the write
- **WHEN** the fake store records the order of operations for one update
- **THEN** the journal intent commit precedes the save, the save carries the author tag, and the outcome and receipts commit after it

#### Scenario: Re-running apply
- **WHEN** `push apply --commit` is run twice for the same plan
- **THEN** applied items are not written again and pending items resume

### Requirement: Reconcile before every push and sync
Every `push plan`, `push apply`, `push undo`, and Apple Contacts sync SHALL first reconcile journal intents that lack an outcome as `applied`, `not_applied`, `applied_then_changed`, or `unresolved`. A card with an `unresolved` intent SHALL be held from ingest, and its status SHALL report `operation_may_have_completed: true`.

#### Scenario: Crash after the remote save
- **WHEN** the process dies after `CNSaveRequest` succeeds and before the outcome is committed, and the owner later runs a sync
- **THEN** reconcile marks the item `applied`, writes its receipts, and the sync records no source Claim for the written values

#### Scenario: Crash before the remote save
- **WHEN** the process dies after the intent commits and before the save
- **THEN** reconcile marks the item `not_applied` and the next apply can run it

#### Scenario: Unresolvable state is held
- **WHEN** an intent has no outcome and the card matches neither the planned state nor the pre-state and history shows no tagged transaction
- **THEN** the card is skipped by sync, no Claim is recorded from it, and `push status` names `push reconcile --accept-current` and `push undo` as the fixes

### Requirement: Read-back keeps planned authority
When a sync reads a value that matches a receipt for the same card, the engine SHALL record no new Claim if the receipt's governing tier is `owner`, `agent`, or `inferred`, and SHALL record a `source` Claim carrying `params.carried_by` if the governing tier is `source`.

#### Scenario: Opted-in agent value round-trips
- **WHEN** an opted-in agent email is written to a card and read back by the next sync
- **THEN** its governing Claim is still the agent Claim, and no source Claim exists for it

#### Scenario: Value carried off a deleted absorbed card
- **WHEN** a source email from an absorbed card is written to the survivor and the absorbed card is deleted
- **THEN** after the next sync the email is governed by a source Claim from the survivor card with `params.carried_by` set

### Requirement: Loss accounting
For every delete and every value removal, the plan SHALL classify each property of the card as `carried`, `present`, `retired`, or `lost`. `lost` SHALL include unmodelled properties such as photo, note and custom fields, values excluded by tier or account rules, values the survivor's container cannot hold, and keys the store would not return.

#### Scenario: Unreadable key counts as lost
- **WHEN** the store will not return a card's note
- **THEN** a delete of that card lists `note: unreadable` as lost

### Requirement: Blocked loss needs owner acceptance
An item with any `lost` entry SHALL be `blocked_loss` and listed in the plan until the owner passes `--accept-loss` for it, or `--carry` to copy a photo or note verbatim into an empty slot on the survivor.

#### Scenario: Absorbed card holds a photo
- **WHEN** an absorbed card has a photo and the survivor has none
- **THEN** the delete is `blocked_loss` listing `photo`, and with `--carry` the photo is copied verbatim to the survivor before the delete

#### Scenario: Survivor's container cannot hold a value
- **WHEN** a merge would carry a value the survivor's container type cannot store
- **THEN** the absorbed card's delete is blocked and the value is listed as `unrepresentable`, and the vault's Claim is unchanged

### Requirement: Per-container reporting and value flow
The plan SHALL report counts per container, with type and display name on the owner's terminal and type and ordinal in logs. By default a `source` value SHALL NOT be written into a container unless a card of that person in the same container supports it or the owner passes `--cross-account`.

#### Scenario: Per-account summary
- **WHEN** the plan covers an iCloud container, two Google containers, and On My Mac
- **THEN** the summary shows updates, deletes, merges, values added and retired, skips, and blocked losses for each of the four

#### Scenario: Personal value stays out of a work account
- **WHEN** a phone number is supported only by an iCloud card and the person also has a card in a Google container
- **THEN** without `--cross-account` the number is not written to the Google card

### Requirement: Account-level note instead of mass deletion
When planned deletes reach both 50% of a container's cards and 25 cards, the plan SHALL withhold per-card deletes for that container and SHALL carry an `account_note` recommending turning off that account's contacts, unless the owner passes `--per-card-in` for it.

#### Scenario: Mostly-unwanted account
- **WHEN** 900 of a Google container's 1,000 cards would be deleted
- **THEN** no per-card delete is planned for it and the plan carries an `account_note` for that container

### Requirement: Forget is respected
Push SHALL never write a value of a forgotten person, SHALL skip items of a person forgotten after planning, and forget SHALL purge that person's plan item values, archives, and value receipts. Cards in the address book that hold forgotten identifiers SHALL be deleted only when the owner plans with `--include-forgotten` and only when every hard identifier on the card is forgotten.

#### Scenario: Forgotten between plan and apply
- **WHEN** a person is forgotten after a plan that updates their card
- **THEN** apply skips the item `forgotten`, and the plan, archive, and receipt tables hold none of their values

#### Scenario: Shared number is not deleted
- **WHEN** a card holds a forgotten person's email and a live person's phone
- **THEN** `--include-forgotten` does not plan its deletion and the plan lists it

### Requirement: Batch limits
A single apply SHALL perform at most 25 deletes and 100 writes by default; `--max-deletes` MAY raise the delete limit up to 500. Items beyond the limit SHALL stay pending for the next apply of the same plan.

#### Scenario: Large plan in batches
- **WHEN** a plan has 60 deletes and the owner applies with defaults
- **THEN** 25 deletes are applied, 35 stay pending, and a second apply continues after re-validation

### Requirement: Undo from the archive
`push undo <plan-id>` SHALL build an undo plan that re-creates each deleted card in its original container from its archive and reverts each updated card whose digest still equals its receipt's post-write digest, applied through the same journal and dry-run by default. An updated card changed since the push SHALL be skipped as `changed_since_push`, and its archived vCard SHALL remain exportable.

#### Scenario: Restoring a deleted duplicate
- **WHEN** the owner undoes a plan that deleted an absorbed card with a photo and a note
- **THEN** a card with the archived values, photo, and note is created in the same container, and a `_card` receipt maps the old native ID to the new one

#### Scenario: Card changed after the push
- **WHEN** an updated card was edited on a phone after the push
- **THEN** undo skips it as `changed_since_push` and names `push archive export`

### Requirement: Apple Contacts framework target and its permission
The 1.0 push target SHALL be the macOS Contacts framework through a `ContactStore` protocol, reading per-container non-unified cards and saving with `CNSaveRequest`. Push SHALL check Contacts authorization status without prompting, and SHALL prompt only from `push doctor --request` run in the foreground. Applied items SHALL be reported as committed to the local store, never as present on a server. Direct CardDAV, Google People API, and Microsoft Graph targets are not part of 1.0.

#### Scenario: Not authorized
- **WHEN** Contacts authorization is denied or not determined
- **THEN** `push plan` raises `ProviderAuthError` whose `user_action` names `push doctor --request` and the System Settings pane, and reads nothing

#### Scenario: Doctor explains the grant
- **WHEN** the owner runs `push doctor`
- **THEN** it reports authorization status, the containers visible, and that the grant belongs to the app that launched the CLI

### Requirement: Aggregate-only reporting
Logs and audit rows for push SHALL record counts, plan and item IDs, container types, and outcomes only, and MUST NOT contain names, contact values, account names, or card digests. Each committed apply and undo SHALL append one audit row with actor `owner` and surface `cli`.

#### Scenario: Logs after an apply
- **WHEN** a test applies a plan built from synthetic `example.com` contacts and reads the log and audit rows
- **THEN** none contains any synthetic name, address, number, account name, or digest
