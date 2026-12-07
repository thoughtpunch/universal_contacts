## ADDED Requirements

### Requirement: Native-card inventory
`ucontacts push inventory` SHALL list every per-container, non-unified card with its account and one state: `mapped`, `unactivated`, `unmapped`, `stale`, `held` or `protected`. It SHALL key every card by native ID, and SHALL report per account what deleting the marked cards would lose.

#### Scenario: Unactivated card is visible
- **WHEN** a card was indexed as a directory card but never activated into a person
- **THEN** the inventory lists it as `unactivated` with its account and a card ref the owner can mark

#### Scenario: Me card protected
- **WHEN** the inventory includes the Me card
- **THEN** it is listed as `protected`

### Requirement: Owner removal decisions on people and cards
`push remove` and `push keep` SHALL be owner-only CLI decisions on a person or a single card, each appended with a new global policy revision and an audit row. `--from-file` SHALL apply a list in one step and report matched, unmatched, protected and already-decided counts. Marking the owner or the Me card SHALL be refused.

#### Scenario: Importing the reviewed list
- **WHEN** the owner runs `push remove --from-file` with 480 refs of which 3 are unknown and 1 is the Me card
- **THEN** 476 marks are recorded, the report shows 3 unmatched and 1 protected, and the Me card is not marked

#### Scenario: Only the owner removes a card
- **WHEN** an agent's evidence suggests a contact is dead and the owner has not marked it
- **THEN** no delete is planned for that card

### Requirement: Delete-only plan bound to its inputs
`push plan` SHALL produce only `delete` items, one per native card covered by a current `remove` mark and not protected or held. Each item SHALL bind the card digest, the history token, the person and its `contact_revision` when mapped, the policy revision, the forget epoch and its mode. `plan_digest` SHALL cover options, items, bindings and loss decisions. Plans SHALL expire after 7 days.

#### Scenario: Removal revoked after planning
- **WHEN** the owner runs `push remove`, `push plan`, then `push keep` for the same person, then applies
- **THEN** that person's items are skipped `policy_changed` and no card is deleted

#### Scenario: Loss accepted after the digest was copied
- **WHEN** the owner copies the digest, records `push accept-loss`, then applies with the copied digest
- **THEN** apply refuses with `plan_changed` and nothing is written

### Requirement: Loss report and owner acceptance
Each delete item SHALL classify every property of the card as `kept_elsewhere` or `lost` (`modelled_unique`, `photo`, `note`, `unmodelled`, `unreadable`). An item with a lost entry SHALL be `blocked_loss` until the owner accepts it per item or per class and account, which bumps the plan revision.

#### Scenario: Unreadable notes accepted in bulk
- **WHEN** 300 planned deletes list `note: unreadable` and the owner runs `push accept-loss <plan> --class unreadable`
- **THEN** none of the 300 is blocked for that class and the plan digest changes

### Requirement: Approved, crash-safe, idempotent apply
`push apply <plan> --commit --approve <digest>` SHALL be the only way to delete, run by the owner on the CLI under the writer lock. Without `--commit` it SHALL write nothing. Per item it SHALL re-validate, archive with a history token, commit a journal intent keyed by item, attempt and phase, save with an author tag, verify and prove, then write the outcome. A repeated apply of the same revision SHALL replay its receipt.

#### Scenario: Dry run by default
- **WHEN** the owner runs `push apply <plan>` without `--commit`
- **THEN** each item is reported with the outcome it would have, and the store, journal and archives are unchanged

#### Scenario: Card edited after planning
- **WHEN** a card's digest changed between plan and apply
- **THEN** that item is skipped `stale_remote` and other items proceed

#### Scenario: Archive precedes the delete
- **WHEN** a fault is injected right after an item's archive transaction
- **THEN** the archive exists, the card exists, and no journal intent exists for the item

#### Scenario: Idempotent apply
- **WHEN** `push apply --commit` is repeated with the same plan revision
- **THEN** the stored receipt is replayed and no card is deleted twice

### Requirement: Deletes are proven against change history or held
An automated delete SHALL become terminal only after change history from the archive token through our tagged transaction is read: `applied` when no foreign transaction touched the card, `conflict_preserved` with the foreign payload archived when one did, and `held_no_conditional` when history cannot be read with full payloads.

#### Scenario: Edit between check and delete
- **WHEN** a foreign update lands after the digest check and before our delete
- **THEN** the outcome is `conflict_preserved`, the archive holds the foreign payload, and `push undo --item` restores that state

#### Scenario: History unavailable
- **WHEN** the history token has expired at proof time
- **THEN** the item ends `held_no_conditional` and the owner is shown how to restore or accept it

### Requirement: Automated deletes only where feasibility is proven
Each item SHALL carry mode `automated` or `owner_operated` from the recorded feasibility verdict for its container type and the running macOS major. Apply SHALL never delete an `owner_operated` card. For those, `push export-checklist` SHALL write the list and archives, and reconcile SHALL mark a reviewed card that has disappeared `removed_by_owner`.

#### Scenario: Owner deletes by hand
- **WHEN** a Google container is `owner_operated`, the owner exports the checklist, deletes the listed cards in Contacts.app, and syncs
- **THEN** those items are `removed_by_owner`, their archives are restorable, and apply deleted none of them

### Requirement: One address-book writer lock and reconcile first
Every push command and every Apple Contacts sync SHALL hold one exclusive address-book lock for its whole run and SHALL reconcile journal intents without an outcome first. A second holder SHALL wait a bounded time, then fail with `AddressBookBusyError`. An unresolved native card SHALL be neither ingested nor retracted and SHALL report `operation_may_have_completed: true`.

#### Scenario: Crash after the delete
- **WHEN** the process dies after the delete is saved and before its outcome, and the owner syncs
- **THEN** reconcile proves and records the outcome before the sync reads any card

#### Scenario: Crash before the delete
- **WHEN** the process dies after the intent and before the save
- **THEN** reconcile marks the attempt `not_applied` and the next apply runs attempt 2 with its own author tag

#### Scenario: Sync racing an apply
- **WHEN** a sync starts while an apply holds the lock
- **THEN** the sync waits or fails with `AddressBookBusyError` and never reads a card between an intent and its outcome

### Requirement: Undo restores cards to their original person
`push undo <plan>` SHALL re-create each removed card in its original container from its latest archived state through the same lock, approval, journal and proofs. The new native ID SHALL come only from exactly one tagged add event; zero means `not_applied`, more than one or one without payload means `ambiguous_create` (held). The restored record key SHALL be bound to the item's original `person_id` through the explicit-target rebind.

#### Scenario: Restoring a removed card
- **WHEN** the owner undoes a plan that removed a card with a photo and a note
- **THEN** a card with the archived values, photo and note exists in the same container and its record is a member of the original person

#### Scenario: Crash after a restore
- **WHEN** the process dies after a restore's save and before its outcome
- **THEN** reconcile takes the new native ID from the tagged add event, marks the item `applied`, and binds the record to the original person

### Requirement: Per-account sync verification
`push verify` SHALL record, per removed or restored card and account, `verified` when an owner-supplied read-only snapshot of that account confirms it, `attested` when the owner confirms from another device, and `unverified` otherwise. Verification SHALL never write to the address book, and a status SHALL never report a removal as verified without one of these.

#### Scenario: iCloud snapshot confirms
- **WHEN** the owner verifies an iCloud plan against a snapshot in which none of the removed cards appear
- **THEN** each of those items is `verified` for iCloud

#### Scenario: No evidence
- **WHEN** the owner runs `push status` for a Google plan with no snapshot and no attestation
- **THEN** its removals are reported `removed_local` and `unverified`, not verified

### Requirement: Resumable removal tally
`push status --removals` SHALL report, per account, how many cards of the reviewed removal set are removed and verified, attested, local only, removed by the owner, pending, owner-operated, held, blocked, skipped by reason, protected or kept after review, derived from durable rows so it survives restarts and spans plans.

#### Scenario: Across batches and a restart
- **WHEN** the owner applied 25 of 60 deletes, the machine restarted, and the owner applied 25 more
- **THEN** the tally shows 50 removed and 10 pending for that account

### Requirement: Batch limits and account note
One apply SHALL delete at most 25 cards by default, raisable to 500 with `--max-deletes`; the rest stay pending. When planned deletes reach 50% of a container and 25 cards, per-card deletes SHALL be withheld with an account note unless the owner passes `--per-card-in` for it.

#### Scenario: Mostly-unwanted account
- **WHEN** 900 of a Google container's 1,000 cards are marked
- **THEN** no delete is planned for that container and the plan carries an account note

### Requirement: Forgotten people are never planned
A forgotten person's cards SHALL never be planned by this change, an item whose person is forgotten after planning SHALL be skipped `forgotten`, and forget SHALL purge that person's items, archives and inventory rows.

#### Scenario: Forgotten between plan and apply
- **WHEN** a person is forgotten after a plan that removes their card
- **THEN** apply skips the item `forgotten` and no push table holds their values

### Requirement: CLI-only target, permission and aggregate reporting
The target SHALL be the macOS Contacts framework through `ContactStore`. Push SHALL check Contacts authorization without prompting and prompt only from `push doctor --request`. No MCP tool, preview or resource SHALL expose push. Logs and audit rows SHALL hold counts, plan and item IDs, container types and outcomes only.

#### Scenario: Not authorized
- **WHEN** Contacts authorization is denied or not determined
- **THEN** `push plan` raises `ProviderAuthError` whose `user_action` names `push doctor --request`, and reads nothing

#### Scenario: Logs after an apply
- **WHEN** a test applies a plan built from synthetic `example.com` contacts
- **THEN** no log or audit row contains a synthetic name, value, account name or digest
