## ADDED Requirements

### Requirement: Claim-backed vCard 4.0 export
The exporter SHALL write RFC 6350 `VERSION:4.0` cards from the survivorship card through an in-house serializer whose module also parses every 4.0 input, with `UID:urn:uuid:<person_id>`, `PREF=1` on preferred values, and a `provenance` option of `none`, `pid` (default: `CLIENTPIDMAP` per source, `PID` per property), or `full` (adds `X-UC-ASSERTED-BY`). Forgotten people SHALL never be exported.

#### Scenario: Property coverage and escaping
- **WHEN** a card with every field and values containing commas, semicolons, and long lines is exported
- **THEN** it carries `FN`/`N`, `NICKNAME`, `EMAIL`, `TEL`, `IMPP` or `SOCIALPROFILE`, `URL`, `ORG`, `TITLE`, `ADR`, `BDAY`, `ANNIVERSARY`, and `RELATED`, escaped and folded per RFC 6350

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
