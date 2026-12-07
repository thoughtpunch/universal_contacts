## ADDED Requirements

### Requirement: SourceAdapter contract and manifest
Every source SHALL implement `SourceAdapter` (`manifest`, `check_health`, `sync`) and MAY implement `WritableSourceAdapter` (`plan_write_back`, `apply_write_back`). `AdapterManifest` SHALL declare `source_name`, `trust_rank`, `supports_incremental`, `supports_write_back`, `required_credentials` (SecretStore keys only), and `extra_dependency`. Adapters SHALL reach the engine only through injected sinks.

#### Scenario: Missing optional extra
- **WHEN** the owner runs a CardDAV sync without the `vcard` extra installed
- **THEN** the registry raises `ProviderUnavailableError` whose `user_action` names `uv sync --extra vcard`, and no network request is made

#### Scenario: Cursor persistence
- **WHEN** an incremental adapter finishes a sync
- **THEN** its JSON cursor is stored in `sync_state.watermark` for its `source`, and `SyncResult` reports only aggregate counts and `cursor_reset`

#### Scenario: Missing credentials fail before any read
- **WHEN** a required SecretStore key is absent
- **THEN** `check_health` returns `ProviderHealth(status=unauthorized)` with `user_action` naming the `UNIVERSAL_CONTACTS_SECRET_<KEY>` variable, and `sync` makes no request

### Requirement: Generic CardDAV read
The CardDAV adapter SHALL discover address books (RFC 6764), read them with `sync-collection` (RFC 6578) or a `getetag` listing plus `addressbook-multiget`, and store the sync token per book. It SHALL cover iCloud, Fastmail, Nextcloud, and Google with basic (app-specific password) or bearer authentication.

#### Scenario: Incremental sync and deletions
- **WHEN** a stored token is valid and the server reports one changed card and one 404 member
- **THEN** the changed card is upserted through `DirectoryCardSink` and the deleted href is retracted

#### Scenario: Expired sync token
- **WHEN** the server answers a `valid-sync-token` precondition failure
- **THEN** the adapter clears the token, runs a full read, and reports `cursor_reset = true`

#### Scenario: Empty full read does not retract
- **WHEN** a full read returns zero cards
- **THEN** no card is retracted and the sync reports degraded health

#### Scenario: One malformed card
- **WHEN** one vCard in a book fails to parse
- **THEN** the other cards are ingested, the failure is counted by href, and that card is not retracted

### Requirement: Google is covered by CardDAV in 1.0
Google contacts SHALL be read and written through the CardDAV adapter with a bearer token; there SHALL be no Google People API adapter in 1.0.

#### Scenario: Google card creation
- **WHEN** a confirmed write-back plan creates a card on a Google CardDAV book
- **THEN** the adapter creates it with `POST` to the collection and records the returned href and ETag

### Requirement: Full contact fields from Apple Contacts and files
Apple Contacts and file imports SHALL populate `ContactFields` for every Claim field they carry. vCard import SHALL accept versions 2.1, 3.0, and 4.0, including Apple `itemN.X-ABLabel` groups and `X-ABRELATEDNAMES`; CSV and JSON SHALL accept optional columns for nicknames, organization, title, birthday, URLs, and addresses.

#### Scenario: Apple Contacts year-less birthday and address
- **WHEN** a card has a birthday without a year and a postal address
- **THEN** its `ContactFields` carry `birthday = --04-02` and a structured `address`

#### Scenario: Apple-style vCard 3.0 file
- **WHEN** a vCard 3.0 file with `item1.EMAIL` and `item1.X-ABLabel:Work` is imported
- **THEN** the email is imported with `params.label = Work`

### Requirement: msgvault as a source
The msgvault adapter SHALL read curated profiles and participants through msgvault's HTTP API after checking `api_schema_version` against a pinned minimum. Profiles SHALL become directory cards keyed by vCard UID; participants SHALL become `IdentitySignal`s whose display names are candidates only. The adapter MUST NOT open msgvault's database.

#### Scenario: Version gate
- **WHEN** msgvault reports an `api_schema_version` below the pinned minimum
- **THEN** the sync fails with `ProviderUnavailableError` whose `user_action` says to upgrade msgvault, and nothing is ingested

#### Scenario: Names alone never combine people
- **WHEN** two participants share a display name but no hard identifier
- **THEN** they do not resolve to one person

### Requirement: JSONL identity-signal push format
The engine SHALL accept `uc.identity-signal/1` JSON Lines from any tool via `import --format signals-jsonl`, previewing by default and applying only with `--apply`. Each line SHALL carry `schema`, a `push:`-prefixed `source`, a timezone-aware `observed_at`, `identifiers` typed by `IdentifierType`, optional `display_name`, `context`, and `is_self`.

#### Scenario: Per-line errors without values
- **WHEN** line 7 has an unknown identifier type
- **THEN** the preview reports line 7 and the field name, never the value, and other lines are still previewed

#### Scenario: Self lines are held
- **WHEN** a line has `is_self: true` and the import lacks `--trust-self` for that source
- **THEN** the line is held and reported, and the owner is not changed

#### Scenario: Idempotent re-push
- **WHEN** the same file is applied twice
- **THEN** the second apply creates no person and no Claim

## MODIFIED Requirements

### Requirement: Built-in Apple Contacts connector and current connector boundary
The package SHALL provide `AppleContactsProvider` as a read-only `SourceAdapter` that fails closed on permission or partial-container errors, and the registry SHALL contain exactly the 1.0 adapters: `apple_contacts`, `file`, `carddav`, `msgvault`, and `signals_jsonl`.

#### Scenario: Apple Contacts status-only TCC check and fail-closed complete read
- **WHEN** `AppleContactsProvider.sync()` runs on macOS with `pyobjc-framework-Contacts` installed
- **THEN** it checks `CNContactStore` authorization status without issuing a background TCC prompt (raising `ProviderAuthError` if not authorized or `ProviderUnavailableError` if pyobjc is absent)
- **AND** it fetches unified contacts across every container (failing closed if any container fails), coalesces duplicate card IDs into a union card, maps identifiers and the full `ContactFields`, emits the Me card with `is_self = True`, supports directory mode and naive mode, and retracts absent cards only when at least one card was read

#### Scenario: Current baseline connector inventory
- **WHEN** inspecting `providers.REGISTRY`
- **THEN** it lists `apple_contacts`, `file`, `carddav`, `msgvault`, and `signals_jsonl`, and no CRM, Microsoft Graph, Google People API, Slack, Signal, Telegram, LinkedIn, WhatsApp, or iMessage adapter is registered
