## ADDED Requirements

### Requirement: Owner-only, CLI-only plan and apply
The CLI SHALL compute address-book changes as a stored plan (`ucontacts push plan`) and SHALL write to the address book only through `push apply <plan-id> --commit --approve <plan_digest>` run by the owner on the CLI. Without `--commit`, apply SHALL write nothing. In 1.0 no MCP tool, preview, or resource SHALL expose push plans.

#### Scenario: Dry run by default
- **WHEN** the owner runs `push apply <plan-id>` without `--commit`
- **THEN** every item is re-validated and reported with the outcome it would have, and the contact store, journal, write ledger, and archives are unchanged

#### Scenario: No MCP surface
- **WHEN** an MCP server starts with every write family enabled
- **THEN** no tool, resource, or prompt names a push plan, and the authorization matrix has no MCP row allowing any `push.*` operation

#### Scenario: Expired plan
- **WHEN** `push apply` names a plan older than 7 days
- **THEN** it refuses with a typed error whose `user_action` is `push plan`, and writes nothing

#### Scenario: Idempotent apply
- **WHEN** `push apply --commit` is repeated with the same plan revision
- **THEN** the stored `operation_receipts` row for `push.apply` is replayed and no item is written twice

### Requirement: Approval binds the exact plan digest
`plan_digest` SHALL cover the plan options, every item and its binding, and every loss decision. Loss decisions SHALL be recorded on the plan with `push accept-loss` or `push carry`, each bumping `plan_revision`. Apply SHALL refuse with `plan_changed` and write nothing when the approved digest differs from the current one.

#### Scenario: Loss accepted after approval was copied
- **WHEN** the owner copies the digest from `push show`, then records `push accept-loss` on an item, then applies with the copied digest
- **THEN** apply refuses with `plan_changed` and nothing is written

### Requirement: One address-book writer lock
Push plan, apply, undo, reconcile, and every Apple Contacts sync SHALL hold one exclusive address-book lock for their whole run. A second holder SHALL wait a bounded time and then fail with `AddressBookBusyError`.

#### Scenario: Sync racing a save
- **WHEN** a sync starts while an apply holds the lock between an intent and its save
- **THEN** the sync waits or fails with `AddressBookBusyError`, and it never reads the card between the intent and the terminal outcome

### Requirement: Plan item kinds
A plan SHALL contain only `update`, `delete`, and `forget_delete` items. Deletes SHALL be planned only for cards of people whose current owner policy is `remove`, for absorbed cards of a merge, and, as `forget_delete`, for cards matching a record tombstone. A retire SHALL be planned only for a value whose governing owner Claim is retired or denied.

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
For a lineage with two or more cards in one container, the plan SHALL update one surviving card with the absorbed cards' values and SHALL delete each absorbed card only after that update is applied. The survivor is the owner's `--survivor`, else the card with the most modelled values, else the lowest native ID, and the Me card always survives. Cards in different containers SHALL NOT be deleted without `--home`, and the plan MUST NOT link contacts.

#### Scenario: Same-container duplicate
- **WHEN** a person has two cards in the iCloud container and one has an email the other lacks
- **THEN** the plan updates the survivor with the email and deletes the other card after the update is applied

#### Scenario: Survivor update skipped
- **WHEN** the survivor's update is skipped as stale during apply
- **THEN** every delete depending on it is skipped with `dependency_skipped`

#### Scenario: Cross-container duplicate without a home
- **WHEN** a person has one card in iCloud and one in a Google account and no `--home` is given
- **THEN** no card is deleted and each card is enriched only with values allowed into its own container

### Requirement: Items re-validate their binding at apply
Each item SHALL be bound to the card's digest, the person's `person_id`, `contact_revision`, lineage sequence, governing Claim IDs, the forget epoch, and, for a removal, the owner policy's `policy_revision`. Apply SHALL re-check every binding immediately before the item. It SHALL skip, never retry, a stale item, reporting `stale_remote`, `stale_local`, `policy_changed`, or `forgotten`.

#### Scenario: Removal revoked after planning
- **WHEN** the owner runs `push remove`, then `push plan`, then `push keep` for the same person, then applies the plan
- **THEN** that person's deletes are skipped `policy_changed` and none of their cards is deleted

#### Scenario: Card edited on a phone after planning
- **WHEN** a card's digest changed between plan and apply
- **THEN** that item is skipped `stale_remote` and the other items proceed

#### Scenario: Vault changed after planning
- **WHEN** the owner splits a person after planning
- **THEN** that person's items are skipped `stale_local`

### Requirement: Archive before every change
Before an item changes or deletes a card, apply SHALL store a vCard and a full snapshot of every fetched key of that card in the encrypted store, including photo bytes and the note. It SHALL record the store's history token in the same transaction.

#### Scenario: Archive precedes the write
- **WHEN** a fault is injected immediately after the archive transaction of a delete
- **THEN** the archive row exists, the card still exists, and no journal intent exists for the item

### Requirement: Destructive writes are proven safe or held
A destructive item (retire, delete, `forget_delete`) SHALL reach a terminal outcome only after the store's change history from the archive token through our tagged transaction is read. The outcome is `applied` when no foreign transaction touched the card, and `conflict_preserved` when one did; in that case the foreign payload is appended to the archive. When history cannot return full payloads, destructive items SHALL be held as `held_no_conditional`.

#### Scenario: Edit between check and save
- **WHEN** a foreign update to a card lands after its digest check and before our delete
- **THEN** the item's terminal outcome is `conflict_preserved`, the archive contains the foreign update's full payload, and `push undo --item` restores that latest state

#### Scenario: Crash between check and save
- **WHEN** the process dies after the digest check of a delete and before any terminal outcome
- **THEN** reconcile runs the same history proof before writing an outcome

#### Scenario: Target cannot prove a destructive write
- **WHEN** change history cannot return full payloads for every archived key
- **THEN** every destructive item is planned `held_no_conditional` and never runs, while `add` items still apply

### Requirement: Write-ahead journal keyed by attempt
Apply SHALL commit a journal intent keyed by plan, item, attempt, and phase before each store write, and SHALL save with an author tag naming that attempt. It SHALL write the terminal outcome and one write-ledger row per written value in one transaction after verification. A retry after `not_applied` SHALL be a new attempt.

#### Scenario: Intent precedes the write
- **WHEN** the fake store records the order of operations for one update
- **THEN** the intent commit precedes the save, the save carries the attempt's author tag, and the outcome and write-ledger rows commit after it

#### Scenario: Retry is a new attempt
- **WHEN** an item's first attempt is reconciled `not_applied` and the owner applies again
- **THEN** a second intent with `attempt = 2` and its own author tag is written, and the first attempt's rows are unchanged

### Requirement: Reconcile before every push and sync
Every push command and every Apple Contacts sync SHALL first reconcile intents that lack an outcome, under the writer lock. Outcomes are `applied`, `not_applied`, `applied_then_changed`, `conflict_preserved`, `ambiguous_create`, or `unresolved`. A held native card (`unresolved`, `ambiguous_create`) SHALL be neither ingested nor retracted, and its status SHALL report `operation_may_have_completed: true`.

#### Scenario: Crash after the save
- **WHEN** the process dies after `CNSaveRequest` succeeds and before the outcome commits, and the owner later runs a sync
- **THEN** reconcile marks the item `applied` and writes its write-ledger rows, and the sync records no source Claim for the written values

#### Scenario: Crash before the save
- **WHEN** the process dies after the intent commits and before the save
- **THEN** reconcile marks the attempt `not_applied` and the next apply runs a new attempt

#### Scenario: Unresolvable state is held
- **WHEN** an intent has no outcome, the card matches neither the planned state nor the pre-state, and history shows no tagged transaction
- **THEN** sync skips the card, no Claim is recorded from it, and `push status` names `push reconcile --accept-current` and `push undo --item`

### Requirement: Read-back is filtered before unification
The Apple Contacts sync SHALL drop held native cards and SHALL tag values that match a write-ledger row for the same native card before it unifies cards, forms record keys, or stamps Claims. A tagged `owner`, `agent`, or `inferred` value SHALL record no Claim. A tagged `source` value SHALL record a source Claim whose params name the original Claim IDs (`carried_from`) and the plan item (`carried_by`).

#### Scenario: Opted-in agent value round-trips
- **WHEN** an opted-in agent email is written to a card and read back by the next sync
- **THEN** its governing Claim is still the agent Claim and no source Claim exists for it

#### Scenario: Unified ID changes between push and sync
- **WHEN** Apple re-keys the unified contact that holds a native card we wrote, before the next sync
- **THEN** the written values still match their write-ledger rows by native ID and no new source, owner, or agent Claim is recorded for them

#### Scenario: Value carried off a deleted absorbed card
- **WHEN** a source email from an absorbed card is written to the survivor and the absorbed card is deleted
- **THEN** after the next sync the email is governed by a source Claim whose `carried_from` lists the absorbed card's original Claim IDs

### Requirement: Zero authority increase
After any push and the sync that follows it, no value's governing tier SHALL be higher than it was when the plan was made, and every write-ledger row for a `source` value SHALL name its original Claim IDs.

#### Scenario: Crash matrix keeps authority
- **WHEN** a fault is injected at each apply step and a sync follows each
- **THEN** every written value's governing tier is at most its plan-time tier

### Requirement: Loss accounting
For every delete and every value removal, the plan SHALL classify each property of the card as `carried`, `present`, `retired`, or `lost`. `lost` covers unmodelled properties such as photo, note and custom fields, values excluded by tier or account rules, values the survivor's container cannot hold, and keys the store would not return.

#### Scenario: Unreadable key counts as lost
- **WHEN** the store will not return a card's note
- **THEN** a delete of that card lists `note: unreadable` as lost

### Requirement: Blocked loss needs a recorded owner decision
An item with any `lost` entry SHALL be `blocked_loss` until the owner records, on the plan, `push accept-loss` for it or `push carry` to copy a photo or note verbatim into an empty slot on the survivor.

#### Scenario: Absorbed card holds a photo
- **WHEN** an absorbed card has a photo and the survivor has none
- **THEN** the delete is `blocked_loss` listing `photo`, and after `push carry` the photo is copied verbatim to the survivor before the delete

#### Scenario: Survivor's container cannot hold a value
- **WHEN** a merge would carry a value the survivor's container type cannot store
- **THEN** the absorbed card's delete is blocked, the value is listed as `unrepresentable`, and the vault's Claim is unchanged

### Requirement: Per-container reporting and value flow
The plan SHALL report counts per container, with type and display name on the owner's terminal and type and ordinal in logs. By default a `source` value SHALL NOT be written into a container unless a card of that person in the same container supports it or the owner passes `--cross-account`.

#### Scenario: Per-account summary
- **WHEN** the plan covers an iCloud container, two Google containers, and On My Mac
- **THEN** the summary shows updates, deletes, merges, values added and retired, skips, blocked losses, and held items for each of the four

#### Scenario: Personal value stays out of a work account
- **WHEN** a phone number is supported only by an iCloud card and the person also has a card in a Google container
- **THEN** without `--cross-account` the number is not written to the Google card

### Requirement: Account-level note instead of mass deletion
When planned deletes reach both 50% of a container's cards and 25 cards, the plan SHALL withhold per-card deletes for that container and SHALL carry an `account_note` recommending turning off that account's contacts, unless the owner passes `--per-card-in` for it.

#### Scenario: Mostly-unwanted account
- **WHEN** 900 of a Google container's 1,000 cards would be deleted
- **THEN** no per-card delete is planned for it and the plan carries an `account_note` for that container

### Requirement: Forgotten people are never written
Push SHALL never write a value of a forgotten person and SHALL skip items of a person forgotten after planning. Forget SHALL purge that person's plan item values, archives, and write-ledger rows.

#### Scenario: Forgotten between plan and apply
- **WHEN** a person is forgotten after a plan that updates their card
- **THEN** apply skips the item `forgotten`, and the plan, archive, and write-ledger tables hold none of their values

### Requirement: Owner-approved cleanup of a forgotten person's cards
With `--include-forgotten`, the plan SHALL offer a delete-only `forget_delete` item for a native card whose record key matches a record tombstone. The item SHALL be bound to the card digest and forget epoch. It SHALL be withheld as `live_holder` when the record key is a current member of a live person or the card carries a hard key a live person holds under a current tenure. Its archive SHALL be erased when the item reaches a terminal outcome, and it SHALL NOT be undoable.

#### Scenario: Identifier match alone does not qualify
- **WHEN** a card shares a forgotten person's email but its record key matches no record tombstone
- **THEN** no `forget_delete` is planned for it

#### Scenario: Shared number is not deleted
- **WHEN** a card's record key matches a record tombstone and the card also holds a phone a live person currently holds
- **THEN** it is withheld as `live_holder`

#### Scenario: Archive erased at the outcome
- **WHEN** a `forget_delete` item reaches `applied`
- **THEN** its archive row is erased in the same transaction and `push undo` reports it as not undoable

### Requirement: Batch limits
A single apply SHALL perform at most 25 destructive items and 100 writes by default; `--max-deletes` MAY raise the destructive limit up to 500. Items beyond the limit SHALL stay pending for the next apply of the same plan.

#### Scenario: Large plan in batches
- **WHEN** a plan has 60 deletes and the owner applies with defaults
- **THEN** 25 deletes are applied, 35 stay pending, and a second apply continues after re-validation

### Requirement: Undo from the archive
`push undo <plan-id>` SHALL build an undo plan, applied through the same lock, approval, journal, and proofs. The undo SHALL re-create each deleted card in its original container from its latest archived state. It SHALL revert an updated card only while its digest equals the recorded post-write digest, and otherwise skip it as `changed_since_push`.

#### Scenario: Restoring a deleted duplicate
- **WHEN** the owner undoes a plan that deleted an absorbed card with a photo and a note
- **THEN** a card with the archived values, photo, and note is created in the same container

#### Scenario: Card changed after the push
- **WHEN** an updated card was edited on a phone after the push
- **THEN** undo skips it as `changed_since_push` and names `push archive export`

### Requirement: A restored card is recovered and bound, never guessed
After a crash during a restore, reconcile SHALL take the new native ID only from exactly one tagged add event in change history since the archive token. Zero tagged events SHALL mean `not_applied`. More than one, or an event without a payload, SHALL mean `ambiguous_create`, which is held. The restored card's record key SHALL be bound to the original `person_id` through the membership ledger as a recorded operation.

#### Scenario: Crash after a restore save
- **WHEN** the process dies after a restore's save and before its outcome
- **THEN** reconcile reads the new native ID from the tagged add event, marks the item `applied`, and the membership ledger binds the new record key to the original `person_id`

#### Scenario: Ambiguous create
- **WHEN** history shows two add events tagged with the same attempt
- **THEN** the item is `ambiguous_create`, neither card is ingested, and no further create is attempted

### Requirement: Apple Contacts framework target and its permission
The 1.0 push target SHALL be the macOS Contacts framework, reached through a `ContactStore` protocol that reads per-container non-unified cards and saves with `CNSaveRequest`. Push SHALL check Contacts authorization without prompting, and SHALL prompt only from `push doctor --request`. Applied items SHALL be reported as committed to the local store. Direct CardDAV, Google People API, and Microsoft Graph targets are not part of 1.0.

#### Scenario: Not authorized
- **WHEN** Contacts authorization is denied or not determined
- **THEN** `push plan` raises `ProviderAuthError` whose `user_action` names `push doctor --request` and the System Settings pane, and reads nothing

#### Scenario: Doctor explains the grant
- **WHEN** the owner runs `push doctor`
- **THEN** it reports authorization status, the containers visible, and that the grant belongs to the app that launched the CLI

### Requirement: Aggregate-only reporting
Logs and audit rows for push SHALL record counts, plan and item IDs, container types, and outcomes only. They MUST NOT contain names, contact values, account names, or card digests. Each committed apply, undo, `remove`, and `keep` SHALL append one audit row with actor `owner` and surface `cli`.

#### Scenario: Logs after an apply
- **WHEN** a test applies a plan built from synthetic `example.com` contacts and reads the log and audit rows
- **THEN** none contains any synthetic name, address, number, account name, or digest
