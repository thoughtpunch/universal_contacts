## MODIFIED Requirements

### Requirement: Hard-identifier auto-merge and ambiguity fail-closed
The engine SHALL auto-merge records only on exact matches of hard-tier identifiers defined in `MERGE_TIER`, SHALL treat email-family types as equivalent for matching, and SHALL fail closed on ambiguous, bridging or vetoed hard links. A record whose hard identifiers are held by two or more distinct live people SHALL merge nobody.

#### Scenario: Hard-key match absorbs or merges oldest-first
- **WHEN** `process_signal()` matches exactly one canonical person on a hard identifier (`email`, `phone_e164`, `slack_uid`, `slack_email`, `github_handle`, `apple_contact_id`, `whatsapp_phone`, `whatsapp_user_jid`, `whatsapp_jid`, `imessage_id`, `teams_uid`, `notion_uid`, `zoom_email`, `calendar_email`, `linkedin_url`, `facebook_url`, `twitter_handle`, `instagram_handle`) and nothing blocks the link
- **THEN** the signal's identifiers are added to that canonical
- **AND** a merge of several holders on a hard key happens only through an owner decision (`execute_merge`), which keeps the oldest canonical (`created_at ASC, rowid ASC`) unless the owner is one of them

#### Scenario: Several holders never merge
- **WHEN** a signal's hard identifiers are held by two or more distinct live people
- **THEN** no merge happens, the signal attaches to the person of its own contact card or to a new stand-alone person, and only values nobody else holds are attached

#### Scenario: Email-family equivalence and read ambiguity fail-closed
- **WHEN** an identifier of type `email`, `calendar_email`, `zoom_email`, or `slack_email` is looked up via `lookup_identifier()` at `as_of`
- **THEN** it matches stored rows across all four email-family types without retyping stored provenance
- **AND** if multiple distinct canonicals hold that normalized email at `as_of`, `lookup_identifier()` fails closed by returning `None` rather than picking an arbitrary winner

#### Scenario: Card-ambiguous hard link quarantine
- **WHEN** a contact card's hard identifiers are held by two or more other live people, or by one other person whose link is blocked (veto, card-ambiguous, contested key)
- **THEN** `_resolve_blocked_hard()` performs no merge, moves no existing holder's value, creates no quarantine stub, queues no `ambiguous_hard_link` person pair, and raises one card review item for that card revision
- **AND** quarantine stubs created before this change are kept, with their vetoes and correction trail

#### Scenario: Time-sliced ownership restricts merge authority
- **WHEN** a hard identifier has closed historical intervals (`value_has_sliced_ownership()` is true)
- **THEN** `process_signal()` resolves the identifier at `as_of = signal.observed_at` for attribution only and does NOT exercise merge authority across prior and successor holders

#### Scenario: Opaque provider-handle stub collapse
- **WHEN** a hard identifier value matches `is_opaque_identity_name()` (such as a raw Slack `U0…` or AAD UUID handle) and an active non-owner stub person has that exact value as `preferred_name`
- **THEN** `process_signal()` includes that stub in the hard-match set so the resolved real person absorbs it

## ADDED Requirements

### Requirement: One card review item per bridging card
A bridging card SHALL be held as exactly one card review item per card revision. The item SHALL list every identifier on the card with the person who currently holds it, or none, and SHALL keep the card's copies of values held by other people as evidence that does not link.

#### Scenario: Card touching two people
- **WHEN** an Apple Contacts card carries an email held by Jamie Example and a phone held by Pat Example
- **THEN** one card item is open, it shows the email pointing to Jamie Example and the phone pointing to Pat Example, both people keep their values, and the review queue holds no pair of Jamie Example and Pat Example

#### Scenario: Re-ingest of the same card
- **WHEN** the same card revision is ingested again
- **THEN** no second item is raised

### Requirement: Owner decides whose card it is
The owner SHALL resolve a card item with exactly one of attach to a named holder, keep separate, or defer, through a preview whose token binds the item, the card revision and the holders' current identifier rows, committed on the CLI. MCP SHALL list and preview card items and SHALL NOT commit them. Attach SHALL be an undoable merge; undoing it SHALL reopen the item.

#### Scenario: Attach to one person
- **WHEN** the owner attaches the card item to Jamie Example
- **THEN** the card's held person is merged into Jamie Example by one recorded merge, the phone held by Pat Example stays with Pat Example and stays on the item as evidence, and the item is `attached`

#### Scenario: Undo an attach
- **WHEN** the owner undoes the attach merge
- **THEN** the card's held person is restored and the item is `open` again

#### Scenario: Stale preview
- **WHEN** the card changes on a phone and syncs after the owner previewed the item
- **THEN** the commit is refused, the old item is `superseded`, and a new item for the new revision is open

#### Scenario: Agent cannot commit
- **WHEN** an MCP client previews a card item and calls a commit
- **THEN** no identity change happens and the response names the owner's CLI command

### Requirement: A card rejection is scoped to the card
Keeping a card separate SHALL record a decision for that card and revision only. It SHALL NOT veto any pair of existing people and SHALL NOT suppress any identifier. A later revision whose identifiers still bridge SHALL raise a new item that shows the earlier decision.

#### Scenario: Separate does not veto the people
- **WHEN** the owner keeps a card separate that touched Jamie Example and Pat Example
- **THEN** no veto exists between Jamie Example and Pat Example, no identifier is suppressed, and re-ingesting that revision raises nothing

### Requirement: Existing bridge pairs migrate to card items
A one-time, idempotent migration SHALL raise card items from stored directory cards without changing any identity, SHALL close each open `ambiguous_hard_link` pair whose two people are both named by one card item as `superseded` with reason `card_review`, and SHALL leave other such pairs open with neutral wording. It SHALL report counts only.

#### Scenario: Eleven misleading pairs
- **WHEN** the store has 11 open `ambiguous_hard_link` pairs, each explained by one stored bridging card
- **THEN** after the migration 11 card items are open, the 11 pairs are `superseded`, and running it again changes nothing

#### Scenario: Pair no card explains
- **WHEN** an open `ambiguous_hard_link` pair is not explained by any stored card
- **THEN** it stays open and review describes it as two people sharing an identifier, not as a same-person question
