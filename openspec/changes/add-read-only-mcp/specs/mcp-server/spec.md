## ADDED Requirements

### Requirement: Read-only MCP mode
`universal-contacts mcp --read-only` SHALL register only read tools, and write tools SHALL be neither listed nor callable.

#### Scenario: Tools listed in read-only mode
- **WHEN** a client lists tools from a server started with `--read-only`
- **THEN** search_people, get_person, whois, list_identifiers, list_candidates and explain_match are listed and merge, split, veto, assert_fact, set_owner and import are not

#### Scenario: Write attempt
- **WHEN** a client calls merge on a read-only server
- **THEN** the call fails as an unknown tool and the database is unchanged

### Requirement: whois returns searchable identifiers
`whois` SHALL return the person's names, nicknames and every identifier with its kind and normalized value, phone numbers in E.164.

#### Scenario: Nickname lookup
- **WHEN** a caller asks whois for a known nickname
- **THEN** the result lists the person's canonical name and all their phone numbers and email addresses

#### Scenario: Case- and accent-insensitive lookup
- **WHEN** a caller supplies a canonical name, first name, observed name variant, nickname, or identifier that uniquely matches a live person after ignoring case and accents
- **THEN** whois returns that person's profile

#### Scenario: Ambiguous lookup
- **WHEN** a name or nickname matches several live people
- **THEN** whois returns up to five candidates with canonical IDs and names

#### Scenario: Default region for local phone input
- **WHEN** the caller sets `UNIVERSAL_CONTACTS_PHONE_REGION` and looks up a local phone number
- **THEN** whois normalizes the number using that region, with `--phone-region` taking precedence when supplied
