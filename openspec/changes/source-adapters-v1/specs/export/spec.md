## ADDED Requirements

### Requirement: File exports are keyed by person_id
Every file export SHALL identify each person by `person_id`: vCard 4.0 and JSContact as `uid` = `urn:uuid:<person_id>`, CSV and JSON as a leading `person_id` column or key. Exports SHALL be local files written by the CLI and SHALL never include a forgotten person.

#### Scenario: CSV carries person_id
- **WHEN** the owner runs `ucontacts export --format csv`
- **THEN** the first column is `person_id` and each row's value resolves back to that person

#### Scenario: Merged person in a later export
- **WHEN** a person exported yesterday has since been merged into another
- **THEN** today's export carries the survivor's `person_id`, and resolving yesterday's `person_id` redirects to it

### Requirement: No remote write-back in 1.0
The package SHALL NOT write to any remote address book or to msgvault in 1.0.

#### Scenario: No write-back commands
- **WHEN** the owner lists CLI commands and MCP tools
- **THEN** none writes to CardDAV, Google, or msgvault

## REMOVED Requirements

### Requirement: Baseline file and remote export boundary
**Reason**: Out of date. `file_contacts.py` already exports vCard, CSV, and JSON; this change and `contact-facts-ledger` define those exports. Remote write-back stays out of 1.0 under the new requirement above.
**Migration**: Use `ucontacts export --format vcard|jscontact|csv|json`.
