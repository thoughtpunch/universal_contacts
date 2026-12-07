## ADDED Requirements

### Requirement: Claim-backed vCard 4.0 export
The vCard exporter SHALL emit `VERSION:4.0` cards from the survivorship card with `UID:urn:uuid:<person_id>` and `PREF=1` on preferred values. A `provenance` option SHALL select `none`, `pid` (default: `CLIENTPIDMAP` per source and `PID` per property), or `full` (`pid` plus `X-UC-SOURCE` and `X-UC-ASSERTED-BY`). Forgotten people SHALL never be exported.

#### Scenario: Property coverage
- **WHEN** a card with every field is exported
- **THEN** it carries `REV`, `FN`/`N`, `NICKNAME`, `EMAIL`, `TEL`, `IMPP` or `SOCIALPROFILE`, `URL`, `ORG`, `TITLE`, `ADR`, `BDAY`, `ANNIVERSARY`, and `RELATED` (`urn:uuid:` when the related person is known)

#### Scenario: Per-property provenance
- **WHEN** an email is asserted by Apple Contacts and by the owner, and exported with `provenance = full`
- **THEN** the `EMAIL` property carries a `PID` that maps through `CLIENTPIDMAP` to both sources and `X-UC-ASSERTED-BY=owner`

#### Scenario: Round trip
- **WHEN** an exported card is parsed back with vobject
- **THEN** every current card value and its preference is recovered

#### Scenario: Excluding agent-only values
- **WHEN** export runs with `exclude_asserted_by = [agent, inferred]`
- **THEN** values whose only current Claims are agent or inferred are omitted

### Requirement: JSContact 2.0 export
The engine SHALL export the survivorship card as a JSContact Card (`version: "2.0"`, RFC 9553 as updated by RFC 9982) with `uid: urn:uuid:<person_id>`, per-value map keys derived from a stable digest of `(field, value_normalized)`, `pref: 1` on preferred values, and provenance under the project's vendor-extension property prefix.

#### Scenario: Stable keys across exports
- **WHEN** a person is exported twice with an unrelated value added in between
- **THEN** the map keys of the unchanged values are identical in both exports
