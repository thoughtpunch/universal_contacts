## ADDED Requirements

### Requirement: Stated location and phone location are separate fields
The engine SHALL keep a stated location and the location suggested by phones in two claim fields. `location` SHALL hold only `owner` or `source` Claims with `basis` `owner`, `card_address` or `source_field`. `phone_location` SHALL hold only `inferred` Claims with `basis` `phone_prefix`, one per active phone Claim, naming that phone Claim and carrying a confidence and `rule_version`. A `phone_location` SHALL never be written to, promoted into, or ranked against `location`.

#### Scenario: Guess never overrides a stated location
- **WHEN** a person has a source `location` with locality Springfield and a phone whose area code suggests Denver
- **THEN** `location` still holds only Springfield, and a `phone_location` Claim for that phone holds Denver with basis `phone_prefix` and `asserted_by = inferred`

#### Scenario: Agent cannot write a location
- **WHEN** an agent calls `update_contact` to add a `location`
- **THEN** the request is refused with a typed error naming the owner CLI, and no Claim is recorded

### Requirement: Phone location is always computed
The engine SHALL compute a `phone_location` for every derivable active phone whether or not the person has a `location`, because it describes the number, not the person.

#### Scenario: Stated location present
- **WHEN** a person has an owner `location` and a geographic phone
- **THEN** a `phone_location` Claim exists for that phone and `best_location` returns the owner `location`

### Requirement: Display rule
Every surface that shows a single location for a person SHALL show the surviving `location` when one exists, and otherwise the person's `phone_location` summary labelled "area code suggests …". A country-only phone result SHALL be labelled as country only. No surface SHALL present a `phone_location` as a stated fact or call its confidence a probability.

#### Scenario: Fallback label
- **WHEN** a person has no `location` and one phone whose area code maps to Denver, CO
- **THEN** `best_location` returns `kind = phone_location` with label "area code suggests Denver, CO" and the phone count

#### Scenario: Country-only label
- **WHEN** a person's only phone is a non-geographic mobile number
- **THEN** the label reads "area code suggests <country> (country only)" and `precision = country`

### Requirement: Phone derivation rule table
The engine SHALL derive `phone_location` offline from the number's country, number type, geocoder description and time zones. Geographic fixed-line or fixed-or-mobile numbers MAY yield a locality and region. Non-geographic mobile and VoIP numbers SHALL yield a country only. Toll-free, premium-rate, shared-cost, UAN, personal, pager, voicemail, unknown and invalid numbers SHALL yield no Claim and SHALL be counted by reason.

#### Scenario: VoIP gets a country only
- **WHEN** a person's only phone is a VoIP number
- **THEN** its `phone_location` has a country code, `precision = country`, and no region or locality

#### Scenario: Toll-free gets nothing
- **WHEN** a person's only phone is a toll-free number
- **THEN** no `phone_location` Claim exists and the run reports one `no_basis: toll_free`

### Requirement: Derivation is deterministic and idempotent
The same phone Claims and `rule_version` SHALL produce identical `phone_location` Claims regardless of input order. A run that changes nothing SHALL write nothing and SHALL NOT bump `contact_revision`. A phone change SHALL re-derive that person in the same transaction, and a `rule_version` change SHALL make the person eligible for re-derivation.

#### Scenario: Idempotent rerun
- **WHEN** `ucontacts enrich location --yes` runs twice on an unchanged store
- **THEN** the second run reports zero additions and zero retirements and no person's `contact_revision` changes

#### Scenario: Phone change re-derives
- **WHEN** a source sync retires a phone with area code 303 and adds one with area code 212
- **THEN** in the same transaction the old phone's `phone_location` is retired and a new one for the new phone is recorded

#### Scenario: Rule version change
- **WHEN** the phonenumbers version in `rule_version` differs from the stored Claims' version
- **THEN** `ucontacts enrich location` plans a re-derivation for those people, and applies it only with `--yes`

### Requirement: Conflicting phones are listed, never resolved silently
When a person's phone locations disagree at a level (country, region or locality), the engine SHALL lower the confidence of each conflicting `phone_location`, record the other Claim IDs in its `conflicts`, and give the person-level summary no single value at that level, listing every distinct value instead.

#### Scenario: Two phones, two cities
- **WHEN** a person has one phone that suggests Denver, CO and one that suggests Austin, TX
- **THEN** both Claims carry halved confidence and name each other in `conflicts`, and the summary label lists both places without choosing one

### Requirement: Enrich command is a dry run by default
`ucontacts enrich location` SHALL print a plan of counts (to add, to retire, unchanged, no-basis by reason, conflicts) and write nothing unless `--yes` is given; `--json` SHALL emit the same plan as structured data; `--person` SHALL restrict the plan to one `person_id`. Forgotten and merged-away people SHALL be skipped.

#### Scenario: Dry run writes nothing
- **WHEN** the owner runs `ucontacts enrich location` without `--yes`
- **THEN** the plan is printed and the claims table is byte-identical afterwards

### Requirement: Locations in agent reads
The engine read model returned by `get` and `resolve` SHALL include `location`, `phone_location` and `best_location`, each value with `basis`, `confidence` and `asserted_by`; the MCP tools SHALL carry them through the engine-imported wire schemas without a new tool.

#### Scenario: contacts_get shows basis
- **WHEN** an agent calls `contacts_get` with `fields: ["location", "phone_location"]`
- **THEN** each returned value names its basis, confidence and tier, and every `phone_location` names the phone Claim it came from

### Requirement: Location values are never pushed to an address book
Neither `location` nor `phone_location` SHALL have an address-book mapping, and `contacts-writeback` SHALL never plan or write either field, including under `--include inferred`.

#### Scenario: Inferred opt-in does not reach phone location
- **WHEN** the owner plans a push with `--include inferred` for a person who has a `phone_location`
- **THEN** the plan contains no location item

### Requirement: Forget and logging cover locations
A forget SHALL erase every `location` and `phone_location` Claim of the forgotten lineage through the claims purger, and derivation SHALL never run for a forgotten lineage, including after re-import. Location logs SHALL contain aggregate counts only, never a place, a postal code or a phone number.

#### Scenario: Forgotten person stays unlocated
- **WHEN** a person with both fields is forgotten and the same source is imported again
- **THEN** no `location` or `phone_location` Claim exists for any lineage ID

#### Scenario: Aggregate-only log
- **WHEN** a derivation run logs its result
- **THEN** the log line carries counts by precision, reason and conflict and no locality, region, postal code or number
