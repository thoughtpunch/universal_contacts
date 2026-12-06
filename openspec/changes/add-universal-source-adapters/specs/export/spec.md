## ADDED Requirements

### Requirement: Portable file export in vCard, CSV, and JSON Lines formats
The engine and CLI SHALL export resolved canonical persons to vCard (4.0 default, 3.0 compatibility), CSV (generic, Google Contacts, and Outlook layouts), and JSON Lines (`.jsonl`) files using deterministic per-field survivorship.

#### Scenario: vCard and CSV file export with forgotten suppression
- **WHEN** a user exports canonical persons to `.vcf`, `.csv`, or `.jsonl`
- **THEN** each active non-forgotten `EntityKind.person` record (or explicitly selected `entity_kind` filter) is projected using survivorship precedence (`owner correction > curated directory > CRM > observational`)
- **AND** vCard export uses `vobject` (Apache-2.0) writing stable `UID:urn:uuid:<canonical_id>` and `REV` timestamps, CSV export writes UTF-8 with selected column profile, and JSONL writes one `PersonSummary`-compatible JSON object per line

#### Scenario: Filtering automated services and forgotten tombstones from exports
- **WHEN** an export runs with default options
- **THEN** forgotten persons (`is_forgotten(canonical_id) == True`), inactive merged-away rows, and `EntityKind.service` records are excluded so suppressed identities never leak into exported files

### Requirement: Orchestrated remote write-back across writable adapters
The package SHALL provide a `WriteBackEngine` and CLI command (`universal-contacts write-back`) that projects canonical person updates back to any `WritableSourceAdapter` with mandatory dry-run preview and explicit confirmation.

#### Scenario: Two-phase write-back preview and apply
- **WHEN** a user invokes write-back targeting a writable adapter (Apple Contacts, iCloud/generic CardDAV, Google Contacts, Microsoft Graph Contacts, Salesforce, HubSpot, Pipedrive, Twenty CRM, or Monica)
- **THEN** the default mode outputs a `WriteBackPlan` diff (`creates`, `updates`, `conflicts`, `skipped`) in human or `--json` format without modifying remote data
- **AND** passing `--confirm` applies only non-conflicting managed-field patches using optimistic concurrency (`ETag`/`changeKey`/`LastModifiedDate`) and reports per-record outcomes without force-overwriting remote edits

#### Scenario: Respecting owner vetoes during write-back
- **WHEN** two remote source records belong to canonical persons separated by `veto_pairs` or `merge_veto`
- **THEN** write-back keeps them as distinct remote targets and never collapses or deletes either remote record

### Requirement: Bidirectional msgvault identity-link export
The package SHALL support exporting resolved canonical identity equivalences and preferred names back to `msgvault` through `msgvault`'s sanctioned identity-link import or API surface.

#### Scenario: Exporting canonical identity links to msgvault
- **WHEN** a user runs msgvault export (`universal-contacts export --format msgvault` or `write-back --target msgvault`)
- **THEN** the exporter emits canonical-to-participant link records (`canonical_id`, normalized `email`/`phone_e164`/chat handles, owner-winning `preferred_name`, and merge lineage) excluding forgotten persons and respecting owner vetoes
- **AND** it never writes directly to `msgvault`'s internal SQLite tables outside `msgvault`'s sanctioned write contract
