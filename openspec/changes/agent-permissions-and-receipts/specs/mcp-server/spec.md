## MODIFIED Requirements

### Requirement: Read-only MCP mode
`ucontacts mcp` SHALL register only tools that have a row in the authorization matrix and whose family is enabled; at this release that is the seven `read` tools, with or without `--read-only`, and write tools SHALL be neither listed nor callable. Combining `--read-only` with any `--allow-*` or `--delegate-*` flag SHALL be a usage error.

#### Scenario: Tools listed in read-only mode
- **WHEN** a client lists tools from a server started with or without `--read-only`
- **THEN** get_status, search_people, get_person, whois, list_identifiers, list_candidates and explain_match are listed and merge, split, veto, assert_fact, set_owner and import are not

#### Scenario: Write attempt
- **WHEN** a client calls merge on the server
- **THEN** the call fails as an unknown tool and the database is unchanged

#### Scenario: Conflicting flags
- **WHEN** the owner runs `ucontacts mcp --read-only --allow-merge`
- **THEN** the command exits with a usage error before serving
