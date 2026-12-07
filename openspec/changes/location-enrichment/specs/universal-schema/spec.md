## ADDED Requirements

### Requirement: Location claim fields
The `claims` field set SHALL include `location` and `phone_location`. The schema SHALL reject a `location` Claim whose `asserted_by` is not `owner` or `source`, and a `phone_location` Claim whose `asserted_by` is not `inferred`. Both SHALL store their structured value as JSON with a lowercase `country_code|region|locality` key in `value_normalized`, and SHALL carry `basis`, `confidence` and `rule_version` in params.

#### Scenario: Tier guard
- **WHEN** a writer inserts a `phone_location` Claim with `asserted_by = source`
- **THEN** the insert fails on the schema constraint
