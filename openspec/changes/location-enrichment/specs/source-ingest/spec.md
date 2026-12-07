## ADDED Requirements

### Requirement: Postal addresses arrive as source location Claims
For each `address` source Claim written by a trusted importer (Apple through `apple_mapping.py`, vCard `ADR`), the same ingest transaction SHALL write one `location` Claim with basis `card_address` from its ISO country code, region, locality and postal code, never its street, naming the address Claim in params. Country text without an ISO code SHALL be mapped through the phonenumbers-derived name table, or kept as text with no code.

#### Scenario: Apple card with a postal address
- **WHEN** an Apple card carries a postal address with city, state, postal code and ISO country code
- **THEN** the sync records one `address` source Claim and one `location` source Claim with basis `card_address`, the address Claim ID in params, and no street in the location value

#### Scenario: Retiring an address retires its location
- **WHEN** a later complete read no longer carries that postal address
- **THEN** the `address` Claim and its `location` Claim are both retired at the read time

### Requirement: Source time zones arrive as location Claims
A vCard `TZ` holding a valid IANA zone SHALL set `location.timezone` with basis `source_field`; a UTC offset SHALL be stored as `utc_offset`; any other value SHALL be dropped and counted.

#### Scenario: vCard time zone
- **WHEN** a vCard carries `TZ:America/Denver`
- **THEN** the person's `location` source Claim has `timezone = America/Denver` and basis `source_field`
