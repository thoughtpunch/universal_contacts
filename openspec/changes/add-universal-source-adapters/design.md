# Design: Universal Source Adapters

## Context

`universal_contacts` already implements a fixed SQLite identity-resolution store (`storage.py`), deterministic normalization and scoring (`normalization.py`, `scoring.py`, `resolution.py`), review queue and merge/split provenance (`merge.py`), owner corrections and forget tombstones (`engine.py`), and one macOS-only connector (`providers/apple_contacts.py`).

Two structural properties of the current schema already support multi-source adapters without any DDL changes:
1. `directory_cards` and `directory_identifiers` use composite primary keys `(source, card_id)` and `(source, card_id, identifier_type, normalized_value)`.
2. `identifiers.identifier_type` and `identifiers.source` are unconstrained non-empty `TEXT` columns, and `sync_state` stores arbitrary per-source `watermark` strings alongside `last_sync_at`.

To scale from 1 connector to 21 sources (plus future Signal and Telegram adapters) while keeping the core package lightweight, hermetic, and license-clean, adapters must share a single protocol, rely on established third-party SDKs/parsers rather than hand-rolled protocol clients, and treat write-back as explicit, optimistic, and non-destructive.

## Goals / Non-Goals

**Goals:**
- Provide one uniform `SourceAdapter` / `WritableSourceAdapter` interface and registry covering address books, DAV servers, cloud mail/calendar APIs, file formats, GDPR exports, CRMs, chat databases, and `msgvault`.
- Reuse well-maintained libraries and official APIs (preferring GitHub 500+ stars and permissive licenses) for every protocol and format.
- Keep the SQLite schema in `storage.py` completely unchanged.
- Enforce deterministic hard vs. soft identifier discipline, configurable default phone region (starting with `US` and `CR`), incremental cursor persistence, and safe write-back with dry-run planning and ETag/timestamp conflict detection.
- Keep all credentials user-owned via `SecretStore` and isolate GPL/AGPL projects outside Python import/link boundaries.

**Non-Goals:**
- Changing the SQLite schema DDL in `storage.py`.
- Building custom OAuth proxy servers, hosted multi-tenant credential vaults, or scraping unofficial/ToS-violating APIs (e.g., scraping LinkedIn web pages).
- Auto-syncing or auto-writing back to remote systems by default without explicit user invocation.
- Replacing the core deterministic scorer with probabilistic ML in this change (though optional `splink`/`dedupe` hooks are cited below as prior art for future scoring work).

## Prior-Art and Library Matrix

Standing order: do not reinvent protocol parsers, API clients, or format codecs. Prefer mature libraries (500+ GitHub stars where available) with permissive licenses. GPL/AGPL tools are NEVER imported or linked; they are used only as optional external CLI extractors, test servers, or remote HTTP API endpoints.

### Core Building Blocks and Optional Probabilistic Scorers

| Component | Recommended Library / API | Repository / Adoption | License | Role in `universal_contacts` |
|---|---|---|---|---|
| Phone parsing & E.164 | `phonenumbers` (`libphonenumber` port) | `daviddrysdale/python-phonenumbers` (~3.8k stars) | Apache-2.0 | Single E.164 normalizer, geo/carrier/line-type heuristics |
| Name parsing | `nameparser` (current); `probablepeople` (migration option) | `derek73/python-nameparser` (~721 stars); `datamade/probablepeople` (~623 stars) | LGPL-2.1+ (`nameparser`); MIT (`probablepeople`) | Component splitting; `probablepeople` also distinguishes person vs. org under MIT |
| Fuzzy string matching | `rapidfuzz` | `rapidfuzz/RapidFuzz` (~4.2k stars) | MIT | `token_sort_ratio` and distance metrics |
| Phonetic blocking | `metaphone` / `jellyfish` | `jamesturk/jellyfish` (~2.2k stars) | MIT | Double Metaphone / Soundex candidate generation |
| Email validation | `email-validator` | `JoshData/python-email-validator` (~1.5k stars) | Unlicense | RFC syntax check & IDNA domain normalization |
| HTTP/2 transport | `httpx` | `encode/httpx` (~13k+ stars) | BSD-3-Clause | REST, GraphQL, and CardDAV HTTP transport with timeouts & retries |
| Optional probabilistic scorer | `splink` (future scoring module) | `moj-analytical-services/splink` (~2.6k stars) | MIT | Fellegi-Sunter probabilistic linkage on DuckDB (optional, not required by core) |
| Optional active-learning scorer | `dedupe` (future scoring module) | `dedupeio/dedupe` (~4.5k stars) | MIT | Active-learning model reference for review-queue feedback |

### Per-Source Libraries and APIs (21 Target Sources + 2 Future)

| # | Source | Library / API | Repository / Adoption | License | Import | Export / Write-back |
|---|---|---|---|---|---|---|
| 1 | Apple Contacts (macOS) | `pyobjc-framework-Contacts` (`CNContactStore` / `CNSaveRequest`) | `ronaldoussoren/pyobjc` (~1k+ stars) | MIT | Yes (directory & direct) | Yes (`CNSaveRequest`) |
| 2 | iCloud CardDAV | `httpx` + `vobject` + `lxml` over `contacts.icloud.com` (RFC 6352/6578); optional `vdirsyncer` | `encode/httpx` (~13k+), `py-vobject/vobject` (maintained fork of `eventable/vobject`), `lxml/lxml` (~2.8k), `pimutils/vdirsyncer` (~1.9k) | BSD-3-Clause / Apache-2.0 | Yes | Yes (`PUT` + `If-Match`) |
| 3 | Google Contacts | Google People API v1 via `google-api-python-client` + `google-auth-oauthlib` | `googleapis/google-api-python-client` (~8k+), `googleapis/google-auth-library-python-oauthlib` (~600+) | Apache-2.0 | Yes (`connections` + `otherContacts`) | Yes (`createContact` / `updateContact`) |
| 4 | Gmail (headers + signatures) | Gmail API v1 via `google-api-python-client` + stdlib `email` + `email-reply-parser` (optional IMAP via stdlib `imaplib`) | `googleapis/google-api-python-client` (~8k+), `zapier/email-reply-parser` (~600+) | Apache-2.0 / MIT | Yes (read-only) | No |
| 5 | Google Calendar (attendees) | Google Calendar API v3 via `google-api-python-client` + `google-auth-oauthlib` | `googleapis/google-api-python-client` (~8k+) | Apache-2.0 | Yes (read-only) | No |
| 6 | Microsoft Outlook/Exchange contacts & mail headers | Microsoft Graph v1.0 via `msgraph-sdk` + `azure-identity` / `msal` | `microsoftgraph/msgraph-sdk-python` (~700+), `Azure/azure-sdk-for-python` (~4k+), `AzureAD/microsoft-authentication-library-for-python` (~800+) | MIT | Yes (`/me/contacts/delta`, `/me/messages/delta`) | Contacts Yes (`PATCH`/`POST`); Mail No |
| 7 | Outlook calendar attendees | Microsoft Graph v1.0 (`/me/calendarView/delta`) via `msgraph-sdk` + `azure-identity` / `msal` | `microsoftgraph/msgraph-sdk-python` (~700+) | MIT | Yes (read-only) | No |
| 8 | Generic CardDAV | `httpx` + `vobject` + `lxml` (RFC 6352/6578/6764); optional `vdirsyncer`; `Radicale` as external test server only | `encode/httpx` (~13k+), `py-vobject/vobject`, `lxml/lxml` (~2.8k), `Kozea/Radicale` (~5.3k test server) | BSD-3-Clause / Apache-2.0 (Radicale GPL-3.0 external only) | Yes | Yes (`PUT` + `If-Match`) |
| 9 | CalDAV attendees | `caldav` (`python-caldav`) + `icalendar` | `python-caldav/caldav` (~700+), `collective/icalendar` (~1.1k+) | Apache-2.0 (dual Apache-2.0/GPL-3.0) / BSD-2-Clause | Yes (read-only) | No |
| 10 | vCard files (2.1/3.0/4.0) | `vobject` (+ thin vCard 2.1 quoted-printable/bare-param pre-normalizer; `ez-vcard` as quirk reference) | `py-vobject/vobject` (maintained fork); `mangstadt/ez-vcard` (~437 stars, reference) | Apache-2.0 | Yes | Yes (vCard 4.0 default, 3.0 compat) |
| 11 | CSV / spreadsheet | Stdlib `csv` + `openpyxl` (`.xlsx`) + `charset-normalizer` | `jawah/charset_normalizer` (~2.8k), `openpyxl` (standard Python Excel library) | PSF / MIT | Yes (Google/Outlook/LinkedIn/custom) | Yes (generic/Google/Outlook CSV) |
| 12 | LinkedIn data export | Stdlib `zipfile` + `csv` over official GDPR data archive (`HPI` as design reference) | `karlicoss/HPI` (~1.7k, design ref) | PSF (HPI MIT) | Yes (read-only) | No |
| 13 | Salesforce (Contacts/Leads/Accounts) | `simple-salesforce` over Salesforce REST / Bulk 2.0 API | `simple-salesforce/simple-salesforce` (~1.8k+) | Apache-2.0 | Yes (`Contact`, `Lead`, `Account`) | Yes (`Contact` / `Lead` update/create) |
| 14 | HubSpot | `hubspot-api-client` (CRM v3 Contacts, Companies, Associations v4) | `HubSpot/hubspot-api-python` (~600+) | Apache-2.0 | Yes | Yes (`contacts` update/create) |
| 15 | Pipedrive | Pipedrive REST API v2 (`/api/v2/persons`, `/organizations`) via `httpx` (no 500+ star Python SDK exists) | `encode/httpx` (~13k+) | BSD-3-Clause | Yes | Yes (`PATCH`/`POST /api/v2/persons`) |
| 16 | Twenty CRM | Twenty REST (`/rest/people`, `/rest/companies`) or GraphQL API via `httpx` | `twentyhq/twenty` (~61.9k server), `encode/httpx` (~13k+) | BSD-3-Clause client (Twenty server AGPL-3.0 over HTTP only) | Yes | Yes (`PATCH`/`POST /rest/people`) |
| 17 | Monica | Monica REST API (`/api/contacts`, `/contactfields`, `/relationships`) via `httpx` | `monicahq/monica` (~25.9k server), `encode/httpx` (~13k+) | BSD-3-Clause client (Monica server AGPL-3.0 over HTTP only) | Yes | Yes (`PUT /api/contacts`, `/contactfields`) |
| 18 | WhatsApp (local DB / backup) | Stdlib `sqlite3` (`connect_readonly`) on `ContactsV2.sqlite` & `ChatStorage.sqlite`; optional external `WhatsApp-Chat-Exporter` | `KnugiHK/WhatsApp-Chat-Exporter` (~1.3k); `tulir/whatsmeow` (~8k, MPL-2.0, future bridge option) | PSF / MIT | Yes (read-only) | No |
| 19 | iMessage / SMS (`chat.db`) | Stdlib `sqlite3` (`connect_readonly`) on `chat.db`; optional external `imessage-exporter` CLI | `ReagentX/imessage-exporter` (~5.8k, external CLI only) | PSF (imessage-exporter GPL-3.0 external only) | Yes (read-only) | No |
| 20 | Slack (`users.list`) | `slack-sdk` (`WebClient`); optional external `slackdump` CLI for non-admin export | `slackapi/python-slack-sdk` (~4k+); `rusq/slackdump` (~2.9k, AGPL-3.0 external CLI only) | MIT | Yes (read-only) | No |
| 21 | msgvault | `msgvault` read-only SQLite (`connect_readonly`) / CLI / MCP tools (`participants`, `identity_links`) | `kenn-io/msgvault` (~2.2k) | MIT | Yes | Yes (identity links export via sanctioned CLI/API) |
| F1 | Signal *(future)* | External `signal-cli` JSON/DB export or `mautrix-signal` bridge output | `AsamK/signal-cli` (~4k+, GPL-3.0 external only) | External process only | Future | No |
| F2 | Telegram *(future)* | `Telethon` API client or Telegram Desktop JSON data export | `LonamiWebs/Telethon` (~10k+) | MIT | Future | No |

## Decisions

### 1. Adapter Interface and Registry

Every adapter implements a runtime-checkable `SourceAdapter` protocol (and optionally `WritableSourceAdapter` for bidirectional sources):

- **`AdapterManifest` (frozen Pydantic model)**: extends `ProviderManifest` metadata with `source_name` (canonical slug written to `identifiers.source` and `sync_state.source`), `provider_type`, `access_tier`, `supports_incremental: bool`, `supports_directory_mode: bool`, `supports_write_back: bool`, `default_owner_priority: int`, `required_credentials: tuple[str, ...]`, `required_scopes: tuple[str, ...]`, `record_identifier_type: str | None`, and `extra_dependency: str | None`.
- **`SourceAdapter` protocol**:
  - `manifest() -> AdapterManifest`
  - `check_health(secrets: SecretStore, now: datetime) -> ProviderHealth` (fail-fast preflight; never leaks secret values)
  - `sync(context: AdapterSyncContext) -> SyncResult` where `AdapterSyncContext` injects `identity_sink: IdentitySink`, `directory_sink: DirectoryCardSink | None`, `retractor: SourceRecordRetractor | None`, `evidence_sink: EvidenceSink | None`, `enrichment_sink: PhoneEnrichmentSink | None`, `secrets: SecretStore`, `watermark: str | None`, `default_phone_region: str`, `now: datetime`, and `http_config: HTTPConfig`.
  - Returns `SyncResult` containing `provider_health`, `signals_emitted`, `cards_upserted`, `retracted_count`, `new_watermark: str | None`, and `cursor_reset: bool` (PII-free aggregates).
- **`WritableSourceAdapter` protocol** (optional mixin):
  - `plan_write_back(persons: Sequence[ExportPersonRecord], context: WriteBackContext) -> WriteBackPlan` (pure diff preview: creates, updates, conflicts, skipped)
  - `apply_write_back(plan: WriteBackPlan, context: WriteBackContext) -> WriteBackResult` (applies approved plan only when `confirm=True`, honoring optimistic concurrency tokens).
- **Registry & Optional Extras**: `providers.REGISTRY` discovers built-in and optional adapters lazily (importing heavy SDKs inside the adapter module and raising `ProviderUnavailableError` with exact `uv sync --extra <name>` instructions when uninstalled).
- **Data-Driven Identifier & Source Metadata**: Replace hard-coded `_OWNER_SOURCE_PRIORITY` and closed `IdentifierType` switch tables with a data-driven `IdentifierTypeSpec` registry (declaring `name`, `merge_tier: "hard" | "soft"`, `normalizer_kind`, `email_family: bool`, `is_source_record_id: bool`). Existing `IdentifierType` enum values remain valid defaults, while new source-record IDs (`google_contact_id`, `msgraph_contact_id`, `carddav_uid`, `vcard_uid`, `salesforce_id`, `hubspot_id`, `pipedrive_id`, `twenty_id`, `monica_id`, `msgvault_participant_id`) register declaratively without touching `storage.py`.

### 2. Fixed Database Schema Compatibility

No table or column in `storage.py` changes:
- **`identifiers`**: stores every adapter's normalized identifiers (`source = "<adapter>"` or `"<adapter>:<account_id>"` for multi-account deployments; `identifier_type` accepts any registered type name).
- **`directory_cards` & `directory_identifiers`**: address-book and CRM adapters operating in directory mode write `(source, card_id)` rows with `content_digest` and typed `DirectoryRelation` pairs, avoiding premature person minting for thousands of dormant contacts.
- **`sync_state`**: persists `source -> (watermark, last_sync_at)` where `watermark` is either an opaque token string or compact JSON (e.g. `{"sync_token": "...", "other_sync_token": "..."}`).
- **`persons.entity_kind`**: CRM Accounts/Companies emit `entity_kind = "organization"` hints (via `org` / legal suffix or explicit classification hook) and automated senders/bots emit `service_shortcode` / role mailboxes classified as `service`.
- **`merge_veto` & `veto_pairs`**: source-record IDs from any adapter (not only `apple_contact_id`) participate in `merge_veto(a_source_item_id, b_source_item_id)` qualified by source when needed (`<source>:<record_id>`).

### 3. Field-Mapping Conventions and Configurable Phone Region

- **Phone normalization**: Thread `default_phone_region: str = "US"` through `Config` and `AdapterSyncContext` (with per-source/per-account override, e.g. `"CR"` for Costa Rica or `"US"` for United States) into `normalize_phone_e164(raw, default_region=region)`. Unparseable numbers are never coerced into `phone_e164`; 3-6 digit numeric codes map to `service_shortcode`.
- **Name fields**: Combine structured given/middle/family names when available (`display_name.kind = IdentityNameKind.display_name`); fall back to nickname or organization name only when personal name components are empty. Set `display_name.confidence` by authority tier:
  - Curated user address books (Apple Contacts, iCloud/Generic CardDAV, Google Contacts, Outlook Contacts, vCard): `0.95` (`display_name`)
  - Structured CRMs & personal CRMs (Salesforce, HubSpot, Pipedrive, Twenty, Monica, LinkedIn Profile/Connections): `0.85–0.90` (`display_name`)
  - Enterprise directory profiles (Slack `real_name`, msgvault confirmed links): `0.85` (`display_name`)
  - Observational headers & attendees (Gmail `From`/`To`/`Cc`, Google/Outlook/CalDAV attendees, CSV imports): `0.60–0.75` (`display_name`)
  - Self-reported or heuristic names (WhatsApp push names `~Name`, email signature extractions): `0.40–0.50` (`IdentityNameKind.candidate`, provisional — never overwrites curated names).
- **Email addresses**: Emit `IdentifierType.email` for primary contact/directory emails; emit `calendar_email` for calendar attendees and `slack_email` for Slack profiles (all participate in email-family matching while preserving source provenance).
- **Organization context**: Emit `org`, `job_title`, and `department` as soft identifiers (trimmed and lowercased) to aid soft-merge scoring and future relationship classification.
- **Social profiles & URLs**: Reuse the URL classifier (`linkedin_url`, `facebook_url`, `twitter_handle`, `instagram_handle`, `github_handle`, fallback `url`).
- **Relations**: Emit `DirectoryRelation(label, name)` on directory cards and `RelationshipEvidence(evidence_type=contact_relation)` when `evidence_sink` and `owner_id` are injected (Apple Contacts, vCard `RELATED`, Google People `relations`, Monica `relationships`).
- **Timestamps**: Convert all platform timestamps (RFC 5322 dates, Unix epoch, Apple Core Data 2001-epoch nanoseconds, ISO-8601 offsets) to timezone-aware UTC `datetime`.

### 4. Hard vs. Soft Identifier Rules

Consistent with Invariant #2 ("Only hard identifiers merge automatically"):
- **Hard identifiers (exact auto-merge eligible)**:
  - `email`, `calendar_email`, `slack_email`, `zoom_email` (email-family equivalent; role/no-reply addresses are flagged as `EntityKind.service` and never merged into human cards via name-only paths)
  - `phone_e164` (strictly `+E.164` via `phonenumbers`)
  - Platform-unique account IDs: `slack_uid` (scoped with team/enterprise prefix when multi-workspace), `teams_uid`, `whatsapp_jid` (`<id>@lid`), `imessage_id`, `github_handle`, `linkedin_url`, `facebook_url`, `twitter_handle`, `instagram_handle`
  - Source-native record pointers: `apple_contact_id` and adapter-registered source record IDs (`google_contact_id`, `msgraph_contact_id`, `carddav_uid`, `vcard_uid`, `salesforce_id`, `hubspot_id`, `pipedrive_id`, `twenty_id`, `monica_id`, `msgvault_participant_id`) — hard within their own source namespace so edits update the same canonical record.
- **Soft identifiers (scoring/context only — never merge unilaterally)**:
  - `org`, `job_title`, `department`, generic `url`, `imessage_handle`, `service_shortcode`, `system`, `owner_self`, display names, nicknames, and WhatsApp push names.
- **Excluded non-person containers (never minted as persons)**:
  - WhatsApp group JIDs (`@g.us`) and broadcast lists (`status@broadcast`), Calendar resource rooms (`@resource.calendar.google.com`, `CUTYPE=ROOM`/`RESOURCE`), mailing-list distribution addresses when detectable, Slack `USLACKBOT` and bots/app users (either skipped or tagged `EntityKind.service`).

### 5. Incremental Sync, Cursors, and Deletion Retraction

- **Incremental cursor storage**: Read `sync_state.watermark` before sync; persist the updated watermark via `record_provider_sync(source, now, new_watermark)` ONLY after the batch commits cleanly (never advance cursor on partial failure).
- **Cursor families**:
  - *Sync-token protocols*: Google People `syncToken`, Google Calendar `syncToken`, CardDAV/CalDAV RFC 6578 `sync-token`, Microsoft Graph `@odata.deltaLink`. On `410 Gone` / expired token, clear watermark, perform a complete resync, set `cursor_reset = True`, and run complete-read retraction.
  - *History/log cursors*: Gmail `historyId` (404 triggers full resync), iMessage `chat.db` max `ROWID`, WhatsApp `Z_PK` / `ZMESSAGEDATE`, msgvault change cursor.
  - *Timestamp watermarks*: Salesforce `SystemModstamp` (with `getDeleted()` window), HubSpot `hs_lastmodifieddate`, Pipedrive `updated_since` (plus `include_deleted`), Twenty `updatedAt[gte]`, Monica `sort=-updated_at` early-stop.
  - *Complete-read / snapshot sources*: Apple Contacts, vCard files, CSV files, LinkedIn ZIP export, Slack `users.list` (full diff).
- **Deletion retraction**: Only complete reads (or explicit delta tombstone flags like Google `metadata.deleted`, Graph `@odata.removed`, Salesforce `getDeleted`, CardDAV `404` in `sync-collection`) invoke `retract_absent_source_records()` / `retract_absent_directory_cards()`. Complete reads MUST skip retraction if zero records are returned to guard against silent auth/read failures.

### 6. Authentication and User-Owned Credentials

- **Privacy Cascade preference**: Prefer lower-tier offline/local adapters when equivalent data exists (Tier 0 OS framework → Tier 1 local SQLite → Tier 2 user export → Tier 3 API key/app password → Tier 4 user OAuth 2.0 PKCE → Tier 5 admin-consented OAuth).
- **`SecretStore` boundary**: Every credential (API token, OAuth client ID/secret, refresh token, CardDAV app-specific password) is retrieved by symbolic key name from the injected `SecretStore` (default `EnvSecretStore` reading `UNIVERSAL_CONTACTS_SECRET_<KEY>`, or a host-injected OS keychain backend). Adapters NEVER read plaintext config files or hard-code vendor app secrets.
- **Fail-fast auth reporting**: Missing credentials, expired tokens, missing scopes, or Microsoft admin-consent (`AADSTS65001`/consent required) produce `ProviderAuthError` / `ProviderHealth(status=unauthorized, auth_incomplete=ProviderAuthIncomplete(...))` naming only symbolic credential/scope names and remediation steps — never secret values.
- **macOS TCC discipline**: Local macOS adapters (`AppleContactsProvider`, iMessage `chat.db`, WhatsApp local DB) perform status/readability checks only and never trigger background TCC prompts.

### 7. Bidirectional Export, Write-Back, and Survivorship

- **Opt-in & two-phase safety**: Write-back is never automatic. Callers first build a `WriteBackPlan` (dry-run showing exact field diffs, creates, updates, and skipped/conflicted records) and apply only with explicit confirmation.
- **Per-field survivorship**: When projecting a canonical person outward, field selection follows deterministic precedence:
  1. Owner corrections (`corrections` table, latest wins)
  2. Curated address-book directory cards (by configurable source priority)
  3. Structured CRM records
  4. Observational mail/calendar/chat signals (lowest priority; provisional candidates never overwrite curated fields).
- **Non-destructive patch semantics**: Updates patch ONLY mapped fields managed by `universal_contacts` and preserve unknown/source-native fields (custom CRM fields, photos, Apple/vCard `X-` properties, labels, notes) untouched.
- **Optimistic concurrency**: Remote updates MUST supply the stored concurrency token (`ETag` / `If-Match` for CardDAV & Google People, `@odata.etag`/`changeKey` for Microsoft Graph, `LastModifiedDate` / `updatedAt` check for CRMs). On `412 Precondition Failed` / conflict, abort that record, report it in `WriteBackResult.conflicts`, and never force-overwrite remote edits.
- **Privacy & veto guardrails**: Forgotten persons (`is_forgotten(cid) == True`) are excluded from all file exports and remote write-backs by default. Owner vetoes (`veto_pairs`, `merge_veto`) and `entity_kind != 'person'` filters are respected (e.g., automated `service` records are not pushed into personal address books unless explicitly included).

### 8. Rate Limits, Pagination, and Resilience

- All network adapters share `schemas.http` (`HTTPConfig`: `timeout_seconds`, `max_retries`, `rate_limit_per_second`) or configure equivalent retry/throttle policies on official SDKs.
- Adapters MUST honor HTTP `429 Too Many Requests` / `503 Service Unavailable` `Retry-After` headers with exponential backoff and jitter, and respect platform quotas (e.g. Slack Tier 2 ~20 req/min on `users.list`, HubSpot burst limits, Salesforce daily API quota, Google People/Gmail per-user QPS).
- Paginated reads stream records in bounded pages and commit to `PeopleEngine` in `PROJECTION_COMMIT_BATCH` (100) chunks — NEVER holding an open SQLite write transaction across network requests.

### 9. Privacy, Licensing, and Future Adapters

- **PII-free telemetry**: Adapters log only counts, source names, HTTP status codes, and identifier *types* — never raw emails, phone numbers, names, or message content.
- **No body retention**: Mail/chat header adapters (Gmail, Outlook mail, iMessage, WhatsApp) read only headers/handles/minimal signature lines needed for identity signals and never store message bodies in `universal_contacts`.
- **License hygiene**: All directly imported Python dependencies use permissive licenses (MIT, Apache-2.0, BSD, PSF, Unlicense; existing `nameparser` LGPL-2.1+ tracked for migration to `probablepeople` MIT). GPL/AGPL utilities (`imessage-exporter`, `slackdump`, `Radicale`, `signal-cli`) are invoked only as optional external processes or test harnesses; AGPL servers (`Twenty`, `Monica`) are accessed solely over their documented HTTP APIs.
- **Future adapters (Signal, Telegram)**: Both fit `SourceAdapter` with zero schema changes:
  - *Signal*: reads external `signal-cli` export or user-decrypted archive (`ONE_TIME_EXPORT`); maps `phone_e164` and `signal_aci` (UUID) as hard keys, profile names as provisional candidates; read-only.
  - *Telegram*: uses `Telethon` (MIT, `OAUTH_USER`/MTProto user session via `SecretStore`) or Telegram Desktop JSON export (`ONE_TIME_EXPORT`); maps `telegram_uid` (numeric ID) and `phone_e164` as hard keys, reassignable `@username` as soft/time-sliced identifier, and contact first/last names as display names; read-only initially.

## Risks / Trade-offs

- **Multi-account key collisions**: Two Google or CardDAV accounts could reuse numeric or relative IDs. *Mitigation*: support account-qualified source names (`google_contacts:<account_slug>`) and prefix source-record IDs in `directory_cards(source, card_id)` and `identifiers` when multi-account mode is configured.
- **vCard 2.1/3.0/4.0 heterogeneity**: Real-world `.vcf` files (iCloud, Apple, Android, Outlook) mix `ITEM1.` group prefixes, `X-ABLabel`, quoted-printable folding, and non-standard encodings. *Mitigation*: wrap `vobject` with a dedicated pre-normalizer tested against synthetic 2.1/3.0/4.0 fixtures.
- **CRM data volume & org-vs-person blur**: Salesforce Leads/Accounts and HubSpot Companies mix businesses and humans. *Mitigation*: map Business Accounts/Companies with `entity_kind = "organization"` and exclude converted Salesforce Leads (linking via `ConvertedContactId`).
- **Write-back data loss risk**: Overwriting a remote address book with stale or mis-merged data is high-impact. *Mitigation*: write-back is opt-in only, defaults to dry-run `WriteBackPlan`, patches only managed fields, requires optimistic concurrency tokens (`If-Match`/ETag), and never deletes remote records automatically.
- **Local DB schema drift (WhatsApp / iMessage)**: OS/app updates can rename SQLite columns (e.g., WhatsApp LID migration). *Mitigation*: inspect `PRAGMA table_info` dynamically, read via `connect_readonly`, and fail cleanly with typed `ProviderUnavailableError` when expected tables change.

## Migration Plan

1. **Phase 1 — Foundation**: Add `SourceAdapter` / `WritableSourceAdapter` protocols, data-driven `IdentifierTypeSpec` registry, configurable `default_phone_region`, and refactor `AppleContactsProvider` to conform while keeping all 677 existing tests green.
2. **Phase 2 — Universal file formats first**: Ship `vcard`, `csv`, and `linkedin` adapters (import + vCard/CSV/JSONL export) — unlocking offline import/export from almost every system with zero network auth.
3. **Phase 3 — Local messaging & archives**: Ship `imessage`, `whatsapp`, and `msgvault` (bidirectional) adapters using `connect_readonly` and hermetic synthetic SQLite fixtures.
4. **Phase 4 — Standards-based DAV & cloud suites**: Ship `carddav`, `icloud_carddav`, `caldav`, `google_contacts`, `gmail`, `google_calendar`, `msgraph_contacts_mail`, `msgraph_calendar`, and `slack` behind optional extras.
5. **Phase 5 — CRM connectors**: Ship `salesforce`, `hubspot`, `pipedrive`, `twenty`, and `monica` (import + opt-in write-back) behind `[crm]` extra.
6. **Phase 6 — Rollback safety**: Because the SQLite schema is unchanged and every adapter is opt-in and isolated behind optional extras, disabling or removing any adapter requires zero database migration.
