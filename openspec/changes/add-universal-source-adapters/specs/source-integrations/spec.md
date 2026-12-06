## ADDED Requirements

### Requirement: Apple Contacts (macOS framework) adapter
The `apple_contacts` adapter SHALL use `pyobjc-framework-Contacts` (MIT) over macOS `CNContactStore` to support both directory/direct import and opt-in `CNSaveRequest` write-back while failing closed on permission or partial-container errors.

#### Scenario: Import field mapping, hard vs. soft keys, and dedupe
- **WHEN** `apple_contacts` syncs unified `CNContact` records across all containers
- **THEN** it maps `identifier` to `apple_contact_id` (hard, dedupe key), `emailAddresses` to `email` (hard), `phoneNumbers` via `normalize_phone_e164()` to `phone_e164` (hard), social profiles/URLs to `linkedin_url`/`facebook_url`/`twitter_handle`/`instagram_handle`/`github_handle` (hard) or `url` (soft), `instantMessageAddresses` to `imessage_id` (hard) or `imessage_handle` (soft), `organizationName`/`jobTitle`/`departmentName` to `org`/`job_title`/`department` (soft), `contactRelations` to `DirectoryRelation` and `RelationshipEvidence`, and marks `unifiedMeContactWithKeysToFetch` with `is_self = True`

#### Scenario: Complete-read retraction and unified card edge cases
- **WHEN** a container read succeeds across every `CNContainer`
- **THEN** duplicate unified `CNContact.identifier` entries across containers coalesce into a single union card with deterministic `content_digest`, absent cards retract only when `seen_card_ids` is non-empty, and any container failure raises `ProviderUnavailableError` without retracting
- **AND** authorization checks remain status-only (never issuing a background TCC prompt)

#### Scenario: Opt-in CNSaveRequest write-back
- **WHEN** write-back runs with `confirm=True` for an active non-forgotten person
- **THEN** the adapter fetches the current `CNMutableContact` by `apple_contact_id` (or creates a new contact), patches only managed fields (`givenName`/`familyName`, `emailAddresses`, `phoneNumbers`, `organizationName`, `jobTitle`, `urlAddresses`) preserving photos, notes, and custom labels, and commits via `CNContactStore.executeSaveRequest_error_`

### Requirement: iCloud CardDAV adapter
The `icloud_carddav` adapter SHALL access `https://contacts.icloud.com` using `httpx` (BSD-3-Clause), `vobject` (Apache-2.0), and `lxml` (BSD-3-Clause) over RFC 6352/6578 CardDAV with user app-specific credentials for cross-platform import and ETag-checked write-back.

#### Scenario: Import mapping, hard vs. soft identifiers, and iCloud vCard quirks
- **WHEN** `icloud_carddav` fetches vCards via `REPORT sync-collection` and `addressbook-multiget`
- **THEN** it maps `UID` to `carddav_uid` (hard, dedupe key scoped by source), `EMAIL` to `email` (hard), `TEL` to `phone_e164` (hard), `X-SOCIALPROFILE`/`URL` to classified social hard keys or `url` (soft), `ORG`/`TITLE` to `org`/`job_title` (soft), and `X-ABRELATEDNAMES`/`RELATED` to `DirectoryRelation`
- **AND** it resolves Apple `ITEMn.` group prefixes (`ITEM1.EMAIL` paired with `ITEM1.X-ABLabel`) and parses iCloud's `X-ADDRESSBOOKSERVER-KIND:group` entries as non-person groups without minting person rows

#### Scenario: Incremental sync-token cursor and write-back concurrency
- **WHEN** `icloud_carddav` runs incremental sync
- **THEN** it stores the RFC 6578 `sync-token` and per-card `ETag` map in `sync_state.watermark`, handles `404` entries as card retractions, and falls back to full resync on `403`/`410` invalid sync tokens
- **AND** opt-in write-back sends `PUT` with `If-Match: <ETag>` (or `If-None-Match: *` on create) preserving unknown `X-` properties and reporting `412 Precondition Failed` as a conflict without overwriting

### Requirement: Google Contacts (People API) adapter
The `google_contacts` adapter SHALL use `google-api-python-client` (Apache-2.0) and `google-auth-oauthlib` (Apache-2.0) against Google People API v1 for incremental import of connections and `otherContacts` plus ETag-checked write-back.

#### Scenario: Import mapping, hard vs. soft identifiers, and owner anchor
- **WHEN** `google_contacts` reads `people.connections.list` and optionally `otherContacts.list`
- **THEN** it maps `resourceName` (`people/c...`) to `google_contact_id` (hard, dedupe key), `emailAddresses` to `email` (hard), `phoneNumbers` to `phone_e164` (hard), `urls` to classified social hard keys or `url` (soft), `organizations` to `org`/`job_title`/`department` (soft), `relations` to `DirectoryRelation`, and emits `people.get(resourceName='people/me')` with `is_self = True`

#### Scenario: Incremental syncToken and 410 expiry reset
- **WHEN** `google_contacts` syncs with `requestSyncToken=True`
- **THEN** it persists `{"connections_sync_token": ..., "other_sync_token": ...}` in `sync_state.watermark`, retracts records flagged `metadata.deleted = True`, and on HTTP `410 Gone` (`EXPIRED_SYNC_TOKEN`) clears the token and executes a full resync

#### Scenario: Opt-in People API write-back and edge cases
- **WHEN** write-back updates or creates a Google Contact with `confirm=True`
- **THEN** it sends `people.updateContact` carrying the current `etag` and explicit `updatePersonFields` mask (preventing loss of photos, group memberships, or biographies) or `people.createContact` for new records, and skips `otherContacts` unless explicitly promoted via `copyOtherContactToMyContactsGroup`

### Requirement: Gmail (headers and signatures) adapter
The `gmail` adapter SHALL use `google-api-python-client` (Apache-2.0) against Gmail API v1, Python stdlib `email.utils`, and `email-reply-parser` (MIT) to extract observational identity signals from `From`, `To`, `Cc` headers and message signatures in read-only mode.

#### Scenario: Header and signature field mapping
- **WHEN** `gmail` reads messages (`format='metadata'` for `From`/`To`/`Cc`/`Reply-To`/`Date` headers, or bounded snippet/signature extraction when `gmail.readonly` is granted)
- **THEN** it decodes RFC 2047 display names and addresses via `email.utils.getaddresses()`, emits `email` (hard, dedupe key) with `display_name` at confidence `0.65`, extracts sender sign-off/signature names and phones as provisional `IdentityNameKind.candidate` (`0.45`) without retaining message bodies, and emits `users.getProfile(userId='me')` with `is_self = True`

#### Scenario: Incremental historyId sync and edge cases
- **WHEN** `gmail` runs incremental sync
- **THEN** it queries `users.history.list(startHistoryId=...)` persisting the latest `historyId` in `sync_state.watermark` and falls back to bounded full header sync on HTTP `404` expired `historyId`
- **AND** it classifies role/no-reply/bounce mailboxes (`noreply@`, `mailer-daemon@`, `List-Id` automated senders) via `EntityKind.service`, ignores malformed angle-bracket headers, and declares `supports_write_back = False` (read-only)

### Requirement: Google Calendar (attendees) adapter
The `google_calendar` adapter SHALL use `google-api-python-client` (Apache-2.0) against Google Calendar API v3 to extract read-only identity signals from event organizers and attendees with `syncToken` incremental cursors.

#### Scenario: Attendee field mapping and hard vs. soft identifiers
- **WHEN** `google_calendar` processes events across selected calendars
- **THEN** each human organizer and attendee emits both `calendar_email` (hard, dedupe key) and `email` (hard, email-family linked) with `displayName` at confidence `0.65` and event timestamp as `observed_at`
- **AND** attendees with `self == True` on the owner's primary calendar emit `is_self = True` (at low owner priority `20` so shared calendars cannot silently hijack a confirmed owner)

#### Scenario: Incremental syncToken, resource filtering, and read-only boundary
- **WHEN** `google_calendar` syncs events incrementally
- **THEN** it stores per-calendar `syncToken` values in `sync_state.watermark` (resetting to full sync on HTTP `410 Gone`), excludes conference rooms and resources (`resource == True` or `@resource.calendar.google.com` / `@group.calendar.google.com`), skips cancelled events with no participants, and declares `supports_write_back = False`

### Requirement: Microsoft Outlook and Exchange contacts and mail headers adapter
The `msgraph_contacts_mail` adapter SHALL use `msgraph-sdk` (MIT) and `azure-identity`/`msal` (MIT) against Microsoft Graph v1.0 for incremental Outlook/Exchange contact sync, read-only mail-header extraction, and optimistic contact write-back.

#### Scenario: Contacts and mail-header mapping
- **WHEN** `msgraph_contacts_mail` queries `/me/contacts/delta` and `/me/mailFolders/allitems/messages/delta`
- **THEN** contacts map `id` to `msgraph_contact_id` (hard, dedupe key), `emailAddresses[].address` to `email` (hard), `mobilePhone`/`homePhones`/`businessPhones` to `phone_e164` (hard), `companyName`/`jobTitle`/`department` to `org`/`job_title`/`department` (soft), and `displayName` (`0.95`)
- **AND** mail headers (`from`, `toRecipients`, `ccRecipients`, `sender`) emit `email` (hard) with `display_name` (`0.65`) without retaining bodies, while `/me` emits `is_self = True`

#### Scenario: Delta links, Exchange address quirks, and admin consent
- **WHEN** `msgraph_contacts_mail` runs incrementally
- **THEN** it persists `@odata.deltaLink` values in `sync_state.watermark`, retracts contacts bearing `@odata.removed`, resets on `410 Gone` (`syncStateNotFound`), drops legacy Exchange `EX`/`/O=EXCHANGELABS/...` X500 DNs lacking SMTP addresses, and surfaces tenant admin-consent errors (`AADSTS65001`) as `ProviderAuthGapReason.admin_consent_required`

#### Scenario: Opt-in Outlook contacts write-back
- **WHEN** write-back targets Outlook contacts with `confirm=True`
- **THEN** it sends `PATCH /me/contacts/{id}` with `If-Match: <@odata.etag>` (or `POST /me/contacts` for creates), patches only managed fields while preserving Exchange categories and notes, and keeps mail headers strictly read-only

### Requirement: Outlook calendar attendees adapter
The `msgraph_calendar` adapter SHALL use `msgraph-sdk` (MIT) against Microsoft Graph v1.0 `/me/calendarView/delta` to ingest read-only event organizer and attendee signals.

#### Scenario: Attendee mapping, incremental delta, and edge cases
- **WHEN** `msgraph_calendar` syncs calendar events
- **THEN** each human `organizer` and `attendees[]` entry (`type != 'resource'`) emits `calendar_email` (hard, dedupe key) and `email` (hard) with `emailAddress.name` (`0.65`), skips room/equipment resources and unresolved Exchange X500 addresses, persists `@odata.deltaLink` in `sync_state.watermark` (resetting on `410 Gone`), emits `/me` as `is_self = True`, and declares `supports_write_back = False`

### Requirement: Generic CardDAV adapter
The `carddav` adapter SHALL use `httpx` (BSD-3-Clause), `vobject` (Apache-2.0), and `lxml` (BSD-3-Clause) over RFC 6352/6578/6764 CardDAV (tested externally against `Radicale`, GPL-3.0) to support standards-based import and ETag-checked write-back across Nextcloud, Fastmail, Baikal, Radicale, and Synology.

#### Scenario: Discovery, import mapping, and incremental sync
- **WHEN** `carddav` connects to a configured CardDAV URL using `SecretStore` Basic, Digest, or Bearer credentials
- **THEN** it discovers address books via RFC 6764 `.well-known/carddav` and `PROPFIND`, maps `UID` to `carddav_uid` (hard, dedupe key), `EMAIL` to `email` (hard), `TEL` to `phone_e164` (hard), `URL`/social properties to classified hard/soft keys, and `ORG`/`TITLE` to `org`/`job_title` (soft)
- **AND** it uses RFC 6578 `REPORT sync-collection` (`sync-token`) with automatic fallback to `getctag` + `ETag` diffing for servers without `sync-collection`, retracting `404` resources cleanly

#### Scenario: Non-destructive CardDAV write-back
- **WHEN** write-back runs with `confirm=True`
- **THEN** the adapter updates the cached raw vCard via `vobject` (patching only managed properties so server-specific `X-` properties, `PHOTO`, and `CATEGORIES` survive), sends `PUT` with `If-Match: <ETag>` (or `If-None-Match: *` for new cards), and records `412 Precondition Failed` as a conflict

### Requirement: CalDAV attendees adapter
The `caldav` adapter SHALL use `caldav` (`python-caldav`, Apache-2.0 license option) and `icalendar` (BSD-2-Clause) to ingest read-only `VEVENT` `ORGANIZER` and `ATTENDEE` identity signals from standard CalDAV servers.

#### Scenario: iCalendar attendee extraction, incremental sync, and edge cases
- **WHEN** `caldav` reads `VEVENT` components via `sync-collection` (`sync-token`) or `ctag`/time-window query
- **THEN** it strips `mailto:` (case-insensitive) from `ORGANIZER` and `ATTENDEE` values to emit `calendar_email` (hard, dedupe key) and `email` (hard) with `CN` parameter as `display_name` (`0.65`)
- **AND** it skips `CUTYPE=ROOM` and `CUTYPE=RESOURCE` entries, strips malformed trailing-apostrophe `CN=` truncation artifacts via `clean_display_name()`, deduplicates recurring event master/override instances cleanly, persists `sync-token`/`ctag` in `sync_state.watermark`, and declares `supports_write_back = False`

### Requirement: vCard files (2.1, 3.0, and 4.0) adapter
The `vcard` adapter SHALL use `vobject` (Apache-2.0) with a vCard 2.1 pre-normalization shim to import single `.vcf` files, multi-card `.vcf` bundles, and vdir directories, and SHALL export canonical persons as vCard 4.0 (default) or vCard 3.0.

#### Scenario: vCard 2.1, 3.0, and 4.0 import and field mapping
- **WHEN** `vcard` imports `.vcf` input
- **THEN** the pre-normalizer unfolds `ENCODING=QUOTED-PRINTABLE`, converts `CHARSET=` encodings to UTF-8, normalizes bare 2.1 type parameters (such as `TEL;CELL:`) to `TYPE=CELL`, and resolves `ITEMn.` Apple property groups before `vobject` parsing
- **AND** each card maps `UID` (or content-derived stable fallback when absent) to `vcard_uid` (hard, dedupe key), `EMAIL` to `email` (hard), `TEL` to `phone_e164` (hard), `FN`/`N` to `display_name` (`0.95`), `NICKNAME` as a name variant, `ORG`/`TITLE` to `org`/`job_title` (soft), `URL`/`X-SOCIALPROFILE` via the URL classifier, and `RELATED` to `DirectoryRelation`

#### Scenario: Idempotent re-import and vCard 4.0/3.0 export
- **WHEN** the same `.vcf` file or vdir is re-imported or exported
- **THEN** SHA-256 file/card digests and `identity_signal_input_digest` make re-import idempotent without duplicate persons
- **AND** export writes RFC 6350 vCard 4.0 (or RFC 2426 vCard 3.0 when `--vcard-version 3.0` is selected) with `UID:urn:uuid:<canonical_id>`, `REV`, `FN`, `N`, `EMAIL`, `TEL`, `ORG`, `TITLE`, `URL`, `RELATED`, and `X-UNIVERSAL-CONTACTS-ID`, excluding forgotten persons

### Requirement: CSV and spreadsheet adapter
The `csv` adapter SHALL use Python stdlib `csv`, `openpyxl` (MIT) for `.xlsx` workbooks, and `charset-normalizer` (MIT) to import Google Contacts, Outlook, LinkedIn, and custom tabular layouts and SHALL export canonical contacts to generic, Google, or Outlook CSV layouts.

#### Scenario: Layout auto-detection, field mapping, and dedupe
- **WHEN** `csv` imports a `.csv`, `.tsv`, or `.xlsx` file
- **THEN** it detects UTF-8 BOM and legacy Windows encodings via `charset-normalizer`, auto-detects Google Contacts CSV (`E-mail 1 - Value`, `Phone 1 - Value`), Outlook CSV (`E-mail Address`, `Mobile Phone`), LinkedIn CSV (`First Name`, `Last Name`, `URL`, `Email Address`, `Company`, `Position`), or applies a user-supplied column mapping
- **AND** it maps emails to `email` (hard), parsed phones (using `default_phone_region`) to `phone_e164` (hard), profile URLs via the URL classifier (hard/soft), company/title to `org`/`job_title` (soft), and uses row content hashes for idempotent re-import without fabricating fake IDs

#### Scenario: CSV export and malformed-row edge cases
- **WHEN** `csv` exports canonical persons or encounters malformed input rows
- **THEN** export writes UTF-8 CSV in `generic`, `google`, or `outlook` layout excluding forgotten persons and neutralizing CSV formula-injection prefixes (`=`, `+`, `-`, `@` on non-phone/non-email text cells) when configured
- **AND** import skips completely blank rows, handles multi-value cells split by `:::` (Google export convention) or `;`, and reports skipped unidentifiable rows in `SyncResult` without crashing the batch

### Requirement: LinkedIn GDPR data export adapter
The `linkedin` adapter SHALL use Python stdlib `zipfile` and `csv` to ingest official user-downloaded LinkedIn GDPR data archives in offline read-only mode without web scraping or unofficial APIs.

#### Scenario: Archive files, owner signal, and connection mapping
- **WHEN** `linkedin` imports a LinkedIn export `.zip` archive or extracted directory
- **THEN** `Profile.csv`, `Email Addresses.csv`, and `PhoneNumbers.csv` emit the owner signal with `is_self = True`
- **AND** `Connections.csv` (skipping LinkedIn's multi-line preamble notes before the header row) maps `URL` to `linkedin_url` (hard, primary dedupe key), `Email Address` when non-blank to `email` (hard), `First Name` + `Last Name` to `display_name` (`0.90`), `Company` and `Position` to `org` and `job_title` (soft), and `Connected On` to `observed_at`

#### Scenario: Missing emails, re-export idempotency, and read-only boundary
- **WHEN** connections lack an email address (the default in modern LinkedIn exports) or a newer archive is imported
- **THEN** `linkedin_url` acts as the hard dedupe key while name + `org` participate in cross-source review candidate generation when matching contacts from other sources
- **AND** re-importing updated archives is idempotent, `Invitations.csv` provides supplementary `linkedin_url` observations, and `supports_write_back = False`

### Requirement: Salesforce (Contacts, Leads, and Accounts) adapter
The `salesforce` adapter SHALL use `simple-salesforce` (Apache-2.0) over Salesforce REST/Bulk 2.0 APIs to import Contacts, Leads, and Accounts incrementally and support opt-in Contact and Lead write-back.

#### Scenario: Contact, Lead, and Account field mapping
- **WHEN** `salesforce` queries `Contact`, `Lead`, and `Account` records via SOQL
- **THEN** `Contact` and unconverted `Lead` records map `Id` (18-char normalized) to `salesforce_id` (hard, dedupe key), `Email` to `email` (hard), `Phone`/`MobilePhone`/`HomePhone` to `phone_e164` (hard), `FirstName` + `LastName` to `display_name` (`0.90`), and `Account.Name`/`Company`/`Title`/`Department` to `org`/`job_title`/`department` (soft)
- **AND** Person Accounts (`IsPersonAccount = true`) map as `EntityKind.person` while Business Accounts emit `EntityKind.organization`

#### Scenario: Incremental SystemModstamp sync, converted Leads, and write-back
- **WHEN** `salesforce` runs incremental sync
- **THEN** it filters `SystemModstamp >= <watermark>` (stored in `sync_state.watermark`), calls `getDeleted()` within the lookback window to retract deleted IDs, and links converted Leads (`IsConverted = true`) via `ConvertedContactId` rather than minting duplicate persons
- **AND** opt-in write-back checks `LastModifiedDate` for optimistic concurrency, patches only managed fields via `sf.Contact.update`/`create`, and refuses to mutate converted Leads

### Requirement: HubSpot adapter
The `hubspot` adapter SHALL use `hubspot-api-client` (Apache-2.0) over HubSpot CRM v3 Contacts, Companies, and Associations v4 APIs for incremental import and opt-in Contact write-back.

#### Scenario: Contact, additional emails, and Company association mapping
- **WHEN** `hubspot` syncs CRM contacts and associated primary companies
- **THEN** it maps `hs_object_id` to `hubspot_id` (hard, dedupe key), `email` and semicolon-delimited `hs_additional_emails` to `email` (hard), `phone` and `mobilephone` to `phone_e164` (hard), `firstname` + `lastname` to `display_name` (`0.90`), `company`/`jobtitle` plus associated Company name to `org`/`job_title` (soft), and `hs_linkedin_url`/`twitterhandle` to classified hard social keys

#### Scenario: Incremental hs_lastmodifieddate sync, merges, and write-back
- **WHEN** `hubspot` runs incremental sync
- **THEN** it queries updated contacts using `hs_lastmodifieddate >= <watermark>` (stored in `sync_state.watermark`), tracks merged secondary IDs in `hs_merged_object_ids` so merged HubSpot records coalesce cleanly, and handles `archived = True` contacts via retraction
- **AND** opt-in write-back verifies `hs_lastmodifieddate` before calling `crm.objects.contacts.basic_api.update` / `create` and preserves custom HubSpot properties

### Requirement: Pipedrive adapter
The `pipedrive` adapter SHALL use `httpx` (BSD-3-Clause) over Pipedrive REST API v2 (`/api/v2/persons`, `/api/v2/organizations`) for cursor-paginated incremental import and opt-in Person write-back.

#### Scenario: Person array fields, Organization join, and incremental cursor
- **WHEN** `pipedrive` queries `GET /api/v2/persons` with `updated_since=<watermark>` and cursor pagination
- **THEN** it maps `id` to `pipedrive_id` (hard, dedupe key), every non-empty `emails[].value` to `email` (hard), every parseable `phones[].value` to `phone_e164` (hard), `name` (`first_name`/`last_name`) to `display_name` (`0.90`), and resolves `org_id` via `/api/v2/organizations` to soft `org`
- **AND** it persists the latest `update_time` in `sync_state.watermark`, retracts records marked `is_deleted = true`, and supports opt-in `PATCH`/`POST /api/v2/persons` write-back with `update_time` conflict checks preserving Pipedrive custom fields

### Requirement: Twenty CRM adapter
The `twenty` adapter SHALL use `httpx` (BSD-3-Clause) over the documented Twenty CRM REST (`/rest/people`, `/rest/companies`) or GraphQL HTTP API (never linking AGPL server code) for incremental import and opt-in write-back.

#### Scenario: Composite emails/phones, Company expansion, and write-back
- **WHEN** `twenty` syncs `/rest/people` with `filter=updatedAt[gte]:<watermark>`, `depth=1`, and `starting_after` cursor pagination using a user-supplied Bearer token from `SecretStore`
- **THEN** it maps `id` (UUID) to `twenty_id` (hard, dedupe key), `emails.primaryEmail` and `emails.additionalEmails[]` to `email` (hard), `phones.primaryPhoneNumber` (combining `primaryPhoneCallingCode`/`primaryPhoneCountryCode`) and `phones.additionalPhones[]` to `phone_e164` (hard), `name.firstName` + `name.lastName` to `display_name` (`0.90`), `linkedinLink`/`xLink` to `linkedin_url`/`twitter_handle` (hard), and `company.name`/`jobTitle` to `org`/`job_title` (soft)
- **AND** it persists `updatedAt` in `sync_state.watermark`, retracts `deletedAt != null` records, and supports opt-in `PATCH`/`POST /rest/people` write-back with `updatedAt` conflict detection

### Requirement: Monica adapter
The `monica` adapter SHALL use `httpx` (BSD-3-Clause) over the documented Monica REST API (`/api/contacts`, `/api/contacts/{id}/contactfields`, `/api/contacts/{id}/relationships`) (never linking AGPL server code) for personal-CRM import and opt-in write-back.

#### Scenario: Contacts, contact fields, and relationship mapping
- **WHEN** `monica` paginates `GET /api/contacts?sort=-updated_at` with a user Personal Access Token from `SecretStore`
- **THEN** it maps `id` (or `hash_id`) to `monica_id` (hard, dedupe key), `contact_fields` of type email/phone to `email`/`phone_e164` (hard) and social/URL fields via the URL classifier, `first_name` + `last_name` to `display_name` (`0.90`), `information.career.company`/`job` to `org`/`job_title` (soft), `is_me == true` to `is_self = True`, and `/relationships` entries to `DirectoryRelation` and `RelationshipEvidence`

#### Scenario: Incremental watermark stop and opt-in write-back
- **WHEN** `monica` syncs incrementally or runs write-back
- **THEN** import stops paginating once `updated_at <= watermark`, stores the newest `updated_at` in `sync_state.watermark`, and skips partial/deceased-flag errors gracefully
- **AND** opt-in write-back checks `updated_at` before calling `PUT /api/contacts/{id}` and `POST`/`PUT /api/contactfields`, preserving Monica notes, journals, reminders, and gifts

### Requirement: WhatsApp adapter
The `whatsapp` adapter SHALL read local WhatsApp SQLite databases (`ContactsV2.sqlite` and `ChatStorage.sqlite`) via `connect_readonly` (or optional external `WhatsApp-Chat-Exporter` MIT JSON output) in strictly read-only mode, mapping phone JIDs, LIDs, and provisional push names.

#### Scenario: Phone JIDs, privacy LIDs, ContactsV2, and push-name mapping
- **WHEN** `whatsapp` reads `ZWAADDRESSBOOKCONTACT`, `ZWAPROFILEPUSHNAME`, `ZWAGROUPMEMBER`, `ZWACHATSESSION`, and LID mapping tables (inspecting `PRAGMA table_info` dynamically)
- **THEN** phone JIDs (`<digits>@s.whatsapp.net`) normalize to `phone_e164` (hard, dedupe key), privacy LIDs (`<id>@lid`) emit `whatsapp_jid` (hard) co-occurring with `phone_e164` whenever a LID-to-PN mapping row links them, `ContactsV2.sqlite` saved contact names emit `display_name` (`0.85`), and `ZWAPROFILEPUSHNAME` (`~Name`, leading `~` stripped) emits provisional `IdentityNameKind.candidate` (`0.42`) that never overwrites curated names

#### Scenario: Container exclusion, incremental cursor, and read-only boundary
- **WHEN** `whatsapp` scans chat sessions and messages
- **THEN** group JIDs (`@g.us`) and `status@broadcast` are skipped as containers without minting persons, owner `is_self = True` uses local self-account metadata when present, `Z_PK`/`ZMESSAGEDATE` watermarks persist in `sync_state.watermark`, and `supports_write_back = False` (never modifies WhatsApp's SQLite files)

### Requirement: iMessage and SMS (`chat.db`) adapter
The `imessage` adapter SHALL read local macOS `chat.db` via `connect_readonly` (or optional external `imessage-exporter` CLI JSON output, GPL-3.0 external process only) in strictly read-only mode to ingest handle identities and owner signals.

#### Scenario: Handle classification, Core Data timestamps, and owner anchor
- **WHEN** `imessage` reads `handle`, `message`, and `chat_handle_join` tables
- **THEN** E.164-parseable `handle.id` values map to `phone_e164` (hard, dedupe key), email-shaped values map to `email` (hard), 3-6 digit numeric codes map to `service_shortcode` (soft, `EntityKind.service`), and remaining service handles map to `imessage_handle` (soft) or `imessage_id` (hard)
- **AND** Apple Core Data timestamps (nanoseconds or seconds since `2001-01-01T00:00:00Z`) convert accurately to UTC ISO-8601, and `message.is_from_me = 1` + `account` metadata emits `is_self = True`

#### Scenario: Incremental ROWID cursor, missing FDA handling, and read-only boundary
- **WHEN** `imessage` syncs incrementally or lacks macOS Full Disk Access
- **THEN** it persists max `handle.ROWID` / `message.ROWID` in `sync_state.watermark`, raises `ProviderAuthError` with Full Disk Access remediation when `chat.db` is unreadable (never triggering background prompts), skips group chat IDs (`chat...`), and declares `supports_write_back = False`

### Requirement: Slack (`users.list`) adapter
The `slack` adapter SHALL use `slack-sdk` (MIT) against Slack Web API `users.list` and `auth.test` (or optional external `slackdump` AGPL-3.0 CLI export) in read-only mode to resolve workspace members and collapse opaque `U0...` stubs.

#### Scenario: Member field mapping, stub collapse, and owner anchor
- **WHEN** `slack` paginates `users.list` with `users:read` and `users:read.email` scopes from `SecretStore`
- **THEN** each human member maps `id` (`U...`/`W...`, workspace-qualified when multi-workspace) to `slack_uid` (hard, dedupe key), `profile.email` to `slack_email` (hard, email-family linked), parseable `profile.phone` to `phone_e164` (hard), `profile.real_name_normalized` to primary `display_name` (`0.85`), `profile.display_name_normalized` as a secondary name variant, and `profile.title` to `job_title` (soft)
- **AND** `auth.test` + `users.info` emits `is_self = True`, and arriving `slack_uid` values automatically collapse any pre-existing opaque `U0...` person stubs

#### Scenario: Rate limits, bots, deactivated users, and read-only boundary
- **WHEN** `slack` encounters pagination limits, bots, or deleted users
- **THEN** it follows `response_metadata.next_cursor` honoring `429 Retry-After` (Tier 2 ~20 req/min), skips `USLACKBOT`/`is_bot`/`is_app_user` (or tags as `EntityKind.service`), records `updated` watermarks while keeping `deleted = True` users intact as historical identities without minting new active noise, and declares `supports_write_back = False`

### Requirement: msgvault (participants and identity links) adapter
The `msgvault` adapter SHALL integrate with `msgvault` (MIT) via read-only SQLite (`connect_readonly`) or `msgvault`'s CLI/MCP surface to support bidirectional import of participants and identity links plus export of canonical equivalences back to `msgvault`.

#### Scenario: Importing participants and identity links
- **WHEN** `msgvault` syncs participants, addresses, and confirmed identity links
- **THEN** it maps participant IDs to `msgvault_participant_id` (hard, dedupe key), normalized email addresses to `email` (hard), E.164 phone numbers to `phone_e164` (hard), chat handles to their typed identifiers, and curated/resolved participant names to `display_name` (`0.85`), persisting `msgvault`'s change cursor in `sync_state.watermark`

#### Scenario: Bidirectional identity-link export and safety boundaries
- **WHEN** `msgvault` write-back or export runs with `confirm=True`
- **THEN** it writes canonical identity-link equivalences and owner-winning preferred names back solely through `msgvault`'s sanctioned import/API interface (never mutating `msgvault` SQLite tables out-of-band), excludes forgotten persons (`is_forgotten == True`), and refuses to link pairs separated by `veto_pairs` or `merge_veto`
