## ADDED Requirements

### Requirement: Claim-backed vCard 4.0 export
The exporter SHALL write RFC 6350 `VERSION:4.0` cards from the survivorship card through the in-house `vcard4.py`, whose module also parses every 4.0 input, with `UID:urn:uuid:<person_id>`, `PREF=1` on preferred values, and a `provenance` option of `none`, `pid` (default: `CLIENTPIDMAP` per source, `PID` per property), or `full` (adds `X-UC-ASSERTED-BY`).

#### Scenario: Property coverage and escaping
- **WHEN** a card with every exportable field and values containing commas, semicolons, and long lines is exported
- **THEN** it carries `FN`/`N`, `NICKNAME`, `EMAIL`, `TEL`, `IMPP` or `SOCIALPROFILE`, `URL`, `ORG`, `TITLE`, `ADR` (with its `TYPE`/label), `BDAY`, `ANNIVERSARY`, and `RELATED`, escaped and folded per RFC 6350

#### Scenario: Per-property provenance
- **WHEN** an email asserted by Apple Contacts and the owner is exported with `provenance = full`
- **THEN** its `PID` maps through `CLIENTPIDMAP` to both sources and it carries `X-UC-ASSERTED-BY=owner`

#### Scenario: vCard 4.0 provenance round-trip
- **WHEN** a card with multi-source values is written with each `provenance` mode and parsed back by the same module
- **THEN** every property's value, type, label, pref, `PID` list and `CLIENTPIDMAP` URI are identical to the original, including folded lines and escaped `,` `;` `\`

#### Scenario: Re-importing an exported card keeps provenance but not authority
- **WHEN** an exported `provenance = full` card is imported as a file
- **THEN** each value's `PID` maps to its `CLIENTPIDMAP` source in `params`, and the Claims carry the file import's tier, never `X-UC-ASSERTED-BY`

#### Scenario: Excluding agent-only values
- **WHEN** export runs with `exclude_asserted_by = [agent, inferred]`
- **THEN** values whose only current Claims are agent or inferred are omitted

### Requirement: JSContact 2.0 export
The engine SHALL export the card as a JSContact Card (`version: "2.0"`) with `uid: urn:uuid:<person_id>`, per-value keys from a stable digest of `(field, value_normalized)`, and provenance under the project's vendor-extension prefix.

#### Scenario: Stable keys
- **WHEN** a person is exported twice with an unrelated value added in between
- **THEN** the keys of unchanged values are identical

### Requirement: File exports are keyed by person_id
Every file export SHALL identify each person by `person_id`: vCard 4.0 and JSContact as `uid` = `urn:uuid:<person_id>`, CSV and JSON as a leading `person_id` column or key. Exports SHALL be local files written by the CLI and SHALL never include a forgotten person.

#### Scenario: CSV carries person_id
- **WHEN** the owner runs `ucontacts export --format csv`
- **THEN** the first column is `person_id` and each row's value resolves back to that person

#### Scenario: Merged person in a later export
- **WHEN** a person exported yesterday has since been merged into another
- **THEN** today's export carries the survivor's `person_id`, and resolving yesterday's `person_id` redirects to it

#### Scenario: Forgotten person is never exported
- **WHEN** the owner exports after forgetting a person
- **THEN** no format contains that person's values or `person_id`

## MODIFIED Requirements

### Requirement: Baseline file and remote export boundary
The package SHALL provide local file exports (vCard 4.0, JSContact, CSV, JSON) keyed by `person_id`, SHALL NOT write directly to CardDAV, the Google People API, Microsoft Graph, a CRM, or msgvault, and SHALL write to an address book only through the local Contacts framework write-back path of the `contacts-writeback-*` changes.

#### Scenario: No built-in contact file or remote write-back exporters in baseline
- **WHEN** a user inspects the `ucontacts` CLI and `PeopleEngine` public API
- **THEN** `ucontacts export --format vcard|jscontact|csv|json` writes local files, no command or MCP tool writes to CardDAV, Google, Microsoft, a CRM, or msgvault, and the only address-book write commands are the `ucontacts push` family of the `contacts-writeback-*` changes
