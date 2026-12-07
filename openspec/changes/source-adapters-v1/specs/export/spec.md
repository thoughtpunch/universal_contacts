## ADDED Requirements

### Requirement: Planned CardDAV write-back of the survivorship card
CardDAV write-back SHALL run as a dry-run plan followed by an apply bound to the plan's digest token. It SHALL write current survivorship values only, SHALL never write a forgotten person, and SHALL send every update with `If-Match` and every non-Google create with `If-None-Match: *`.

#### Scenario: Plan before apply
- **WHEN** the owner runs `writeback plan` for a CardDAV book
- **THEN** the plan lists `update`, `create`, `delete`, and `skip` items with reasons and counts, and no remote request other than reads is made

#### Scenario: Stale plan token
- **WHEN** `writeback apply` receives a token whose items or ETags no longer match
- **THEN** it refuses with a typed error and writes nothing

#### Scenario: Remote edit between plan and apply
- **WHEN** the server answers 412 to an update
- **THEN** that item is reported `conflict_remote_changed`, it is not retried, and the other items proceed

#### Scenario: Unmodelled properties preserved
- **WHEN** a remote card carries `NOTE`, `PHOTO`, and `X-` properties
- **THEN** the written card keeps them byte-for-byte and keeps its remote `UID`

### Requirement: Agent and inferred values are not written to external books by default
A value whose governing Claims are all `agent` or `inferred` SHALL be excluded from write-back unless the target's configuration lists that tier in `write_back.include_asserted_by`.

#### Scenario: Agent-only phone
- **WHEN** a person's only claim for a phone number is an agent claim and the target has no opt-in
- **THEN** the plan omits the number with reason `asserted_by_agent`

### Requirement: Write-back receipts prevent provenance laundering
Each applied write SHALL append a `write_back_receipts` row, and a later sync that reads back a value matching a receipt for the same `(source, card_id)` SHALL NOT record a new source Claim for it.

#### Scenario: Agent value round-trips through iCloud
- **WHEN** an opted-in agent value is written to an iCloud book and read back by the next sync
- **THEN** the value's governing Claim is still the agent Claim, not a source Claim

### Requirement: Forgotten people on external books
Write-back SHALL NEVER create or update a card for a forgotten person, and SHALL plan a `delete` only for a card that carries a receipt showing Universal Contacts created it.

#### Scenario: Forgotten person's created card
- **WHEN** a person whose card was created by write-back is forgotten
- **THEN** the next plan lists that card as a `delete` that applies only with the confirmed plan token, and cards UC did not create are left untouched

### Requirement: msgvault export target
`export --format vcard --target msgvault` SHALL write vCard 4.0 cards with `UID:urn:uuid:<person_id>` to a file or to a CardDAV collection msgvault subscribes to, and SHALL NOT write to msgvault's database or write API.

#### Scenario: UID round trip
- **WHEN** msgvault has subscribed to the exported collection
- **THEN** the verification step resolves each exported `person_id` through msgvault's `GET /api/v1/people/by-uid` and reports how many profiles mapped

## REMOVED Requirements

### Requirement: Baseline file and remote export boundary
**Reason**: Out of date. `file_contacts.py` already exports vCard, CSV, and JSON, and this change adds CardDAV write-back and the msgvault export target.
**Migration**: Use `export --format vcard|csv|json` for files, `writeback plan|apply` for CardDAV, and `export --target msgvault` for msgvault.
