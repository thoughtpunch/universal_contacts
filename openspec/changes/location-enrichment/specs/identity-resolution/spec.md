## ADDED Requirements

### Requirement: City retrieval uses stated locations
The attribute index SHALL build city keys only from surviving `location` localities. Phone localities SHALL join retrieval only when the caller sets `include_phone_location`, and then as a separate `phone_city` matched field that never contributes a `CITY` token to `match_key`.

#### Scenario: Area code does not find Bob in Denver
- **WHEN** the query is `{names: ["Bob"], city: "Denver"}` and the only Bob linked to Denver has it only as a `phone_location`
- **THEN** that Bob is not a candidate, and with `include_phone_location: true` he is a candidate with matched field `phone_city`
