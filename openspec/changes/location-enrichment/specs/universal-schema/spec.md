## ADDED Requirements

### Requirement: Location claim fields are enabled with a tier guard
The `location` and `phone_location` fields declared in the closed claim field set SHALL be enabled without rebuilding `claims`. A trigger SHALL reject a `location` Claim whose `asserted_by` is not `owner` or `source`, and a `phone_location` Claim whose `asserted_by` is not `inferred`. Both SHALL store their structured value as JSON with a lowercase `country_code|region|locality` key in `value_normalized`, and SHALL carry `basis`, `confidence` and `rule_version` in params.

#### Scenario: Tier guard
- **WHEN** a writer inserts a `phone_location` Claim with `asserted_by = source`
- **THEN** the insert fails on the trigger

#### Scenario: Enabling needs no rebuild
- **WHEN** the migration enabling the fields runs on a store with existing Claims
- **THEN** `claims` is not recreated, every existing Claim is unchanged, and a rerun is a no-op
