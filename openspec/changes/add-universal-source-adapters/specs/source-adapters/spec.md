## ADDED Requirements

### Requirement: Common SourceAdapter and WritableSourceAdapter protocols
Every source adapter SHALL implement the runtime-checkable `SourceAdapter` protocol (exposing `manifest()`, `check_health()`, and `sync()`) and adapters supporting remote or file export SHALL additionally implement `WritableSourceAdapter` (`plan_write_back()` and `apply_write_back()`).

#### Scenario: Adapter manifest and lazy optional-dependency registration
- **WHEN** an adapter is registered in `providers.REGISTRY`
- **THEN** its frozen `AdapterManifest` declares `source_name`, `provider_type`, `access_tier`, `supports_incremental`, `supports_directory_mode`, `supports_write_back`, `default_owner_priority`, `required_credentials`, `required_scopes`, `record_identifier_type`, and `extra_dependency`
- **AND** optional SDK imports occur lazily inside the adapter module, raising `ProviderUnavailableError` with the exact `uv sync --extra <name>` command when absent

#### Scenario: Injected sinks without direct engine coupling
- **WHEN** `adapter.sync(context)` executes
- **THEN** it communicates exclusively through injected protocols (`IdentitySink`, optional `DirectoryCardSink`, `SourceRecordRetractor`, `EvidenceSink`, `PhoneEnrichmentSink`, `SecretStore`) and injected `now` timestamp, returning a PII-free `SyncResult`

### Requirement: Data-driven identifier registry compatible with fixed SQLite schema
The engine SHALL register adapter-specific source-record identifier types and owner priorities declaratively without requiring any DDL modifications to `storage.py`.

#### Scenario: Adding a new source record identifier type
- **WHEN** an adapter registers a source-record identifier type (such as `google_contact_id`, `carddav_uid`, `salesforce_id`, or `msgvault_participant_id`)
- **THEN** the registry specifies its `merge_tier` (`hard` or `soft`), normalization strategy, `email_family` membership, and `is_source_record_id` flag
- **AND** rows persist directly in existing `identifiers`, `directory_cards(source, card_id)`, `directory_identifiers`, `merge_veto`, and `sync_state` tables with zero schema migrations

#### Scenario: Multi-account source qualification
- **WHEN** a user configures multiple accounts for the same adapter type (such as two Google or CardDAV accounts)
- **THEN** the source key qualifies the account (`<adapter>:<account_slug>`) across `identifiers.source`, `directory_cards.source`, and `sync_state.source` so record IDs and watermarks never collide

### Requirement: Field-mapping conventions and configurable default phone region
Adapters SHALL map external contact records to `IdentitySignal` or `DirectoryCard` using uniform normalization, authority-tiered display-name confidence, UTC ISO-8601 timestamps, and a configurable default phone region.

#### Scenario: Configurable phone region threading
- **WHEN** an adapter parses a national phone number without an explicit country calling code
- **THEN** it passes `context.default_phone_region` (default `"US"`, configurable per workspace or per source such as `"CR"` for Costa Rica) into `normalize_phone_e164()`
- **AND** numbers that fail `is_possible_number()` are never coerced into `phone_e164` (3-6 digit codes map to `service_shortcode`)

#### Scenario: Authority-tiered display names and soft organizational context
- **WHEN** an adapter constructs `IdentityName` and organizational identifiers from a source record
- **THEN** curated address books emit `display_name` at confidence `0.95`, structured CRMs and enterprise directories at `0.85-0.90`, mail/calendar headers at `0.60-0.75`, and self-reported push names or extracted signatures as `IdentityNameKind.candidate` at `0.40-0.50`
- **AND** organization, job title, and department fields emit as soft `org`, `job_title`, and `department` identifiers while URLs and social profiles pass through the shared URL classifier

### Requirement: Hard versus soft identifier discipline across adapters
Adapters SHALL emit only globally unique or source-unique keys as hard identifiers and SHALL exclude non-person containers and automated service addresses from human identity minting.

#### Scenario: Hard and soft identifier separation
- **WHEN** an adapter builds `RawIdentifier` items for a contact or participant
- **THEN** verified emails (`email`, `calendar_email`, `slack_email`), E.164 phones (`phone_e164`), platform account IDs (`slack_uid`, `whatsapp_jid`, `github_handle`, social profile URLs/handles), and source-record IDs carry `hard` merge tier
- **AND** `org`, `job_title`, `department`, generic `url`, `imessage_handle`, `service_shortcode`, and `owner_self` carry `soft` merge tier and never trigger unilateral merges

#### Scenario: Non-person containers excluded from person minting
- **WHEN** an adapter encounters a chat group container (`@g.us`, `status@broadcast`), calendar room resource (`CUTYPE=ROOM`/`RESOURCE`, `@resource.calendar.google.com`), or bot/automated account
- **THEN** containers are skipped without minting a person, and automated mailboxes or shortcodes are classified as `EntityKind.service` while business-only CRM accounts are classified as `EntityKind.organization`

### Requirement: Incremental sync cursors and fail-closed deletion retraction
Adapters SHALL persist opaque or JSON sync cursors in `sync_state.watermark` only after batch commit, SHALL fall back to full resync on expired cursors, and SHALL retract deletions only from complete reads or explicit tombstones.

#### Scenario: Incremental cursor persistence and expiry reset
- **WHEN** an incremental adapter finishes committing all pages to `IdentitySink` or `DirectoryCardSink`
- **THEN** it persists `new_watermark` and `last_sync_at` to `sync_state` via `record_provider_sync()`
- **AND** if a remote API rejects a stored cursor (`410 Gone` or expired `historyId`), the adapter clears the cursor, executes a full resync, sets `SyncResult.cursor_reset = True`, and emits complete-read retractions

#### Scenario: Empty complete read guards against mass retraction
- **WHEN** a complete-read adapter receives zero records from its source
- **THEN** it skips `retract_absent_source_records()` and `retract_absent_directory_cards()` so an empty read caused by permission loss or outage cannot wipe existing source pointers

### Requirement: User-owned credentials via SecretStore and Privacy Cascade
Adapters SHALL read all tokens, API keys, app passwords, and OAuth client secrets exclusively from an injected `SecretStore`, preferring lower-tier local access when equivalent signal is available.

#### Scenario: Missing credentials or insufficient scopes fail fast
- **WHEN** `check_health()` or `sync()` detects a missing key in `SecretStore`, an expired OAuth token, missing OAuth scopes, or tenant admin-consent rejection
- **THEN** it raises `ProviderAuthError` or returns `ProviderHealth(status=unauthorized)` with a `ProviderAuthIncomplete` naming only symbolic credential/scope names and remediation steps, never logging or returning secret values

#### Scenario: No plaintext credential files or background TCC prompts
- **WHEN** an adapter initializes credentials or macOS local permissions
- **THEN** it never reads plaintext credential files from disk and local macOS adapters perform status-only permission checks without triggering background TCC prompts

### Requirement: Safe opt-in bidirectional write-back contract
Writable adapters SHALL require explicit two-phase confirmation (plan then apply), SHALL enforce optimistic concurrency and non-destructive patching, and SHALL exclude forgotten persons and respect owner vetoes.

#### Scenario: Dry-run WriteBackPlan before remote mutation
- **WHEN** a caller runs write-back against a `WritableSourceAdapter`
- **THEN** `plan_write_back()` computes exact creates, field-level patches, conflicts, and skipped entries without performing remote writes
- **AND** `apply_write_back()` refuses to mutate remote state unless `confirm=True` is explicitly provided

#### Scenario: Optimistic concurrency, survivorship, and forgotten suppression
- **WHEN** `apply_write_back()` updates an existing remote record
- **THEN** it applies per-field survivorship (`owner correction > curated directory > CRM > observational`), sends the record's stored concurrency token (`ETag`/`If-Match`, `changeKey`, or `LastModifiedDate`), patches only managed fields while preserving unknown remote fields, skips conflicts cleanly without force-overwriting, and excludes any person where `is_forgotten(canonical_id)` is true

### Requirement: Rate limiting, bounded pagination, and privacy-safe resilience
Network adapters SHALL enforce per-adapter rate limits and `Retry-After` backoff, SHALL commit paginated results in bounded chunks outside open SQLite transactions, and SHALL never log PII or retain message bodies.

#### Scenario: Rate-limit handling and transaction boundaries
- **WHEN** a remote API responds with `429 Too Many Requests` or `503 Service Unavailable`
- **THEN** the adapter honors `Retry-After` with exponential backoff and jitter up to `HTTPConfig.max_retries` and raises `ProviderUnavailableError` or returns `ProviderStatus.rate_limited` when exhausted
- **AND** network requests never execute inside an open SQLite write transaction; signals commit in `PROJECTION_COMMIT_BATCH` chunks and logs contain only counts, status codes, and identifier types

#### Scenario: License hygiene for third-party libraries and external tools
- **WHEN** adapters integrate with external tools or servers licensed under GPL or AGPL (such as `imessage-exporter`, `slackdump`, `Radicale`, `Twenty`, or `Monica`)
- **THEN** Python package imports use only permissive-licensed libraries (MIT, Apache-2.0, BSD, PSF, Unlicense), and GPL/AGPL components are accessed exclusively as optional external CLI processes or over documented HTTP APIs

### Requirement: Extensibility for future Signal and Telegram adapters
The adapter architecture SHALL accommodate future Signal and Telegram adapters under the same `SourceAdapter` contract without engine or schema changes.

#### Scenario: Future Signal and Telegram adapter mapping
- **WHEN** future Signal or Telegram adapters are added
- **THEN** Signal ingests via external `signal-cli` or user-decrypted export (`phone_e164` and `signal_aci` hard keys, provisional profile names, read-only)
- **AND** Telegram ingests via `Telethon` (MIT) or Telegram Desktop JSON export (`telegram_uid` and `phone_e164` hard keys, reassignable `@username` as soft/time-sliced key, read-only initially)
