## ADDED Requirements

### Requirement: The probe runs only in a throwaway account on synthetic contacts
The writeback probe SHALL refuse to write unless it was initialized in the running macOS user account, every card in every container carries the probe marker or the store was empty at initialization, and every email and phone is reserved test data. A refusal SHALL name the failed check and write nothing.

#### Scenario: Owner's account
- **WHEN** the probe is started in a user account without the probe marker file
- **THEN** it refuses before reading any container and names the missing marker

#### Scenario: A real-looking card is present
- **WHEN** one card in the store lacks the probe marker and has an email outside `example.com` and `example.org`
- **THEN** the probe refuses and writes nothing

### Requirement: Trials cover deletes and multivalue updates after a foreign edit
The probe SHALL run trials on the target macOS major for iCloud, Google and On My Mac containers in which a foreign edit (local, by another author, or synced from another device) lands after our read and before our save, for `delete`, `multivalue_update` and `restore_create`. Each trial SHALL record whether history returns the foreign edit with its full payload, plus order, authors, coalescing, unreadable keys, identity mapping and server sync.

#### Scenario: Foreign edit before a delete
- **WHEN** another author adds a phone to a probe card and our delete of that card is saved immediately after
- **THEN** the trial records whether `changes_since(T0)` returns the foreign update before our delete with a payload whose digest equals the foreign card state

#### Scenario: Stale multivalue replace
- **WHEN** our update replaces a card's phone list from a read taken before a foreign phone was added
- **THEN** the trial records whether the foreign phone can be recovered from history with full payload

### Requirement: A recorded per-cell verdict
The probe SHALL record a verdict per macOS major, container type and operation as `proven`, `not_proven` or `not_tested`, in a packaged data file that holds no contact data. A cell SHALL be `proven` only when at least 20 trials per foreign-edit source and window all recovered the foreign edit with full payload, correct order and author, and no coalescing lost a payload. `not_tested` SHALL be treated as `not_proven`.

#### Scenario: One failure
- **WHEN** 39 of 40 Google `delete` trials recover the foreign edit and one returns a coalesced delete without the update's payload
- **THEN** the Google `delete` cell is `not_proven`

#### Scenario: Unknown macOS version
- **WHEN** writeback asks for the mode of a macOS major that has no cell
- **THEN** the answer is `owner_operated`

### Requirement: Writeback obeys the verdict
Address-book writeback SHALL run automated deletes only on container types whose `delete` verdict is `proven` for the running macOS major, and automated multivalue updates only where `multivalue_update` is `proven`. Every other container type SHALL get the owner-operated workflow and no automated destructive write.

#### Scenario: Container not proven
- **WHEN** the verdict file marks Google `delete` as `not_proven` and the owner plans removals that include Google cards
- **THEN** the plan lists those cards as `owner_operated`, and `push apply` deletes none of them
