## ADDED Requirements

### Requirement: SourceAdapter contract with fixed authority
Every source SHALL implement `SourceAdapter` (`manifest`, `check_health`, `sync`). `AdapterManifest` SHALL declare `source_name`, `authority` (`source` or `agent`), `trust_rank`, `required_credentials` (SecretStore keys only), and `extra_dependency`. The manifest's `authority` SHALL be the `asserted_by` of every Claim the adapter produces, with no per-record override.

#### Scenario: Missing optional extra
- **WHEN** a vdir import runs without the `vcard` extra
- **THEN** the registry raises `ProviderUnavailableError` whose `user_action` names `uv sync --extra vcard`

#### Scenario: Missing credentials fail before any read
- **WHEN** msgvault's API key is configured as required and its `UNIVERSAL_CONTACTS_SECRET_<KEY>` is absent
- **THEN** `check_health` returns `unauthorized` with that variable in `user_action`, and no request is made

### Requirement: vdir snapshot import with complete-snapshot evidence
`ucontacts import vdir PATH --source vdir:<name>` SHALL ingest one card per `.vcf` file as trusted source records keyed by file name, and SHALL retire absent cards only with complete-snapshot evidence: every file parsed, no partial or temporary files, an unchanged listing and mtimes across the read, a non-empty read unless `--confirm-empty`, and a retirement count within max(5, 20%) of the last seen set unless `--confirm-deletions`.

#### Scenario: Snapshot changed during the read
- **WHEN** a file's mtime changes between the start and end of the import
- **THEN** read cards are upserted, nothing is retired, and the result reports `incomplete_snapshot`

#### Scenario: Confirmed empty address book
- **WHEN** the directory has no cards and the owner passes `--confirm-empty`
- **THEN** every card of that source is retired

#### Scenario: Large drop needs confirmation
- **WHEN** a complete snapshot would retire 40% of the source's cards without `--confirm-deletions`
- **THEN** nothing is retired and the result names the flag

#### Scenario: One malformed card
- **WHEN** one file fails to parse
- **THEN** the other cards are ingested and nothing is retired

### Requirement: Full contact fields from Apple Contacts and files
Apple Contacts and file imports SHALL populate `ContactFields` for every Claim field they carry. vCard 3.0 and 4.0 SHALL be accepted, including Apple `itemN.X-ABLabel` and `X-ABRELATEDNAMES`; vCard 2.1 SHALL be refused with a typed error. CSV and JSON SHALL accept optional `nicknames`, `organization`, `title`, `birthday`, `urls`, and `addresses`.

#### Scenario: Year-less birthday and address
- **WHEN** an Apple card has a birthday without a year and a postal address
- **THEN** its fields carry `birthday = --04-02` and a structured `address`

#### Scenario: One Apple mapping for read and write
- **WHEN** every modelled field is written to a mocked `CNMutableContact` through `apple_mapping.from_fields` and read back through `to_fields`
- **THEN** the fields are identical, and `contacts-writeback` imports the same module rather than defining its own mapping

#### Scenario: vCard 4.0 input uses the provenance-preserving reader
- **WHEN** a `VERSION:4.0` file with `PID` and `CLIENTPIDMAP` is imported
- **THEN** it is parsed by the ledger's `vcard4.parse`, not vobject, its provenance is kept in `params`, and its Claims carry the file import's tier

#### Scenario: Apple label group
- **WHEN** a vCard 3.0 file has `item1.EMAIL` with `item1.X-ABLabel:Work`
- **THEN** the email Claim has `params.label = Work`

### Requirement: msgvault is agent-authority evidence
The msgvault adapter SHALL read profiles and participants through msgvault's HTTP API after checking `api_schema_version` against a pinned minimum, and SHALL pass each record to `observe` with `source = msgvault`. It MUST NOT open msgvault's database or write to msgvault.

#### Scenario: New values carry no linking authority
- **WHEN** a participant carries a known email and a phone no one holds
- **THEN** the person is located by the email and the phone is stored as an `agent` Claim with no tenure

#### Scenario: Version gate
- **WHEN** msgvault reports a schema version below the minimum
- **THEN** the sync raises `ProviderUnavailableError` with an upgrade `user_action` and ingests nothing

#### Scenario: Names alone never combine people
- **WHEN** two participants share only a display name
- **THEN** they do not resolve to one person

### Requirement: JSONL identity-signal push format with agent authority
The engine SHALL accept `uc.identity-signal/1` JSON Lines through `ucontacts import signals-jsonl`, previewing by default and applying only with `--yes`, passing each valid line to `observe` with its `push:<tool>` source.

#### Scenario: Per-line errors without values
- **WHEN** line 7 has an unknown identifier type
- **THEN** the preview reports line 7 and the field name, never the value, and other lines are still previewed

#### Scenario: No owner claims from a push
- **WHEN** a line carries `is_self`
- **THEN** the line is refused as an unknown key and the owner is unchanged

#### Scenario: A pushed line that bridges two people
- **WHEN** a line carries emails held by two different people
- **THEN** no merge happens and the pair is held for owner review

#### Scenario: Idempotent re-push
- **WHEN** the same file is applied twice
- **THEN** the second apply creates no person and no Claim

## MODIFIED Requirements

### Requirement: Built-in Apple Contacts connector and current connector boundary
The package SHALL provide `AppleContactsProvider` as a read-only, `source`-authority `SourceAdapter` that fails closed on permission or partial-container errors, and the registry SHALL contain exactly the 1.0 adapters: `apple_contacts`, `file`, `vdir`, `msgvault`, and `signals_jsonl`.

#### Scenario: Apple Contacts status-only TCC check and fail-closed complete read
- **WHEN** `AppleContactsProvider.sync()` runs on macOS with `pyobjc-framework-Contacts` installed
- **THEN** it checks `CNContactStore` authorization status without issuing a background TCC prompt (raising `ProviderAuthError` if not authorized or `ProviderUnavailableError` if pyobjc is absent)
- **AND** it fetches unified contacts across every container (failing closed if any container fails), coalesces duplicate card IDs into a union card, maps identifiers and the full `ContactFields`, emits the Me card with `is_self = True`, supports directory mode and naive mode, and retracts absent cards only when at least one card was read

#### Scenario: Current baseline connector inventory
- **WHEN** inspecting `providers.REGISTRY`
- **THEN** it lists `apple_contacts`, `file`, `vdir`, `msgvault`, and `signals_jsonl`, and no CardDAV client, Google People API, CRM, Microsoft Graph, Slack, Signal, Telegram, LinkedIn, WhatsApp, or iMessage adapter is registered
