## ADDED Requirements

### Requirement: Postal addresses arrive as source location Claims
Trusted address-book sources SHALL ingest postal addresses. Through `apple_mapping.py` (owned by `source-adapters-v1`), each Apple `CNPostalAddress` SHALL yield an `address` Claim and a `location` Claim with basis `card_address` from its ISO country code, state, city and postal code, never its street; vCard `ADR` SHALL be treated the same way. Country text without an ISO code SHALL be mapped through the phonenumbers-derived name table, or kept as text with no code.

#### Scenario: Apple card with a postal address
- **WHEN** an Apple card carries a postal address with city, state, postal code and ISO country code
- **THEN** the sync records one `address` source Claim and one `location` source Claim with basis `card_address`, the address Claim ID in params, and no street in the location value

### Requirement: Source time zones arrive as location Claims
A vCard `TZ` holding a valid IANA zone SHALL set `location.timezone` with basis `source_field`; a UTC offset SHALL be stored as `utc_offset`; any other value SHALL be dropped and counted.

#### Scenario: vCard time zone
- **WHEN** a vCard carries `TZ:America/Denver`
- **THEN** the person's `location` source Claim has `timezone = America/Denver` and basis `source_field`
