# Tasks: Add Universal Source Adapters

## 1. Core Adapter Framework and Data-Driven Registry

- [ ] 1.1 Define `AdapterManifest`, `AdapterSyncContext`, `SyncResult`, `WriteBackPlan`, `WriteBackResult`, `SourceAdapter`, and `WritableSourceAdapter` protocols under `src/universal_contacts/providers/base.py` and `src/universal_contacts/schemas/providers.py`.
- [ ] 1.2 Replace hard-coded `MERGE_TIER` and `_OWNER_SOURCE_PRIORITY` switch tables with a data-driven `IdentifierTypeRegistry` supporting adapter-declared source-record IDs without modifying SQLite DDL in `storage.py`.
- [ ] 1.3 Thread configurable `default_phone_region` (default `"US"`, supporting `"CR"` and per-source overrides) through `Config`, `AdapterSyncContext`, `normalization.py`, and `schemas/phone.py`.
- [ ] 1.4 Implement shared adapter utilities: URL/social-handle classifier (extracted from `apple_contacts.py`), display-name authority helper, rate-limited `httpx` retry/backoff wrapper honoring `Retry-After`, and `sync_state` JSON watermark helpers.
- [ ] 1.5 Add lazy optional-dependency loading in `providers/REGISTRY` and configure optional extras in `pyproject.toml` (`[vcard]`, `[excel]`, `[dav]`, `[google]`, `[microsoft]`, `[crm]`, `[slack]`, `[macos]`, `[all]`).

## 2. File, Export, and Archive Adapters

- [ ] 2.1 Implement `vcard` adapter (`vobject` + vCard 2.1 pre-normalizer) supporting single `.vcf`, multi-card `.vcf`, and vdir folder import plus vCard 4.0 (default) and 3.0 export.
- [ ] 2.2 Implement `csv` adapter (stdlib `csv`, `openpyxl`, `charset-normalizer`) with automatic profile detection for Google CSV, Outlook CSV, LinkedIn CSV, and custom column mappings, plus CSV export.
- [ ] 2.3 Implement `linkedin` adapter (`zipfile` + `csv`) for official GDPR data archives (`Profile.csv`, `Email Addresses.csv`, `PhoneNumbers.csv`, `Connections.csv`, `Invitations.csv`).
- [ ] 2.4 Implement bulk JSON Lines (`.jsonl`) canonical exporter honoring forgotten-person exclusion and `entity_kind` filters.

## 3. Address Book and DAV Adapters

- [ ] 3.1 Conform existing `AppleContactsProvider` (`pyobjc-framework-Contacts`) to `SourceAdapter` and add opt-in `CNSaveRequest` write-back (`WritableSourceAdapter`) with dry-run diffing.
- [ ] 3.2 Implement generic `carddav` adapter (`httpx` + `vobject` + `lxml`, RFC 6352/6578/6764 discovery, `sync-collection` cursors, `ETag`/`If-Match` write-back) and validate against an external `Radicale` test target.
- [ ] 3.3 Implement `icloud_carddav` adapter built on the generic CardDAV engine targeting `contacts.icloud.com` with app-specific password auth, iCloud `X-ABLabel`/`ITEMn.` handling, and write-back.
- [ ] 3.4 Implement `caldav` adapter (`caldav` + `icalendar`) extracting `VEVENT` `ORGANIZER` and `ATTENDEE` signals with `sync-token`/`ctag` cursors and resource-room filtering.

## 4. Google and Microsoft Cloud Adapters

- [ ] 4.1 Implement `google_contacts` adapter (`google-api-python-client` + `google-auth-oauthlib`, People API v1 `connections` + `otherContacts`, `syncToken` with 410 reset, and `etag`-checked `updateContact`/`createContact` write-back).
- [ ] 4.2 Implement `gmail` adapter (Gmail API v1 `From`/`To`/`Cc` headers + signature name extraction via `email-reply-parser` and `NameExtractor`, `historyId` incremental sync, `users.getProfile` owner signal).
- [ ] 4.3 Implement `google_calendar` adapter (Calendar API v3 `events.list` attendees, `syncToken` with 410 reset, `self == True` owner signal, resource-room exclusion).
- [ ] 4.4 Implement `msgraph_contacts_mail` adapter (`msgraph-sdk` + `azure-identity`/`msal`, `/me/contacts/delta` + `/me/messages/delta`, admin-consent gap reporting, `If-Match`/`changeKey` contact write-back).
- [ ] 4.5 Implement `msgraph_calendar` adapter (`/me/calendarView/delta` attendees, `/me` owner anchor, resource-room filtering).

## 5. CRM Adapters

- [ ] 5.1 Implement `salesforce` adapter (`simple-salesforce`, SOQL `SystemModstamp` incremental sync + `getDeleted()`, `Contact`/`Lead`/`Account` + Person Account handling, opt-in Contact/Lead write-back).
- [ ] 5.2 Implement `hubspot` adapter (`hubspot-api-client`, CRM v3 Contacts/Companies + Associations v4, `hs_additional_emails` splitting, `hs_lastmodifieddate` watermark, opt-in Contact write-back).
- [ ] 5.3 Implement `pipedrive` adapter (`httpx` over Pipedrive REST API v2 `/api/v2/persons` + `/organizations`, cursor + `updated_since` sync, opt-in person write-back).
- [ ] 5.4 Implement `twenty` adapter (`httpx` over Twenty REST/GraphQL `/rest/people` + `/rest/companies`, cursor + `updatedAt` filter, composite emails/phones, opt-in person write-back).
- [ ] 5.5 Implement `monica` adapter (`httpx` over Monica REST API `/api/contacts`, `/contactfields`, `/relationships`, `updated_at` watermark, relationship evidence emission, opt-in contact/field write-back).

## 6. Messaging and Archive Adapters

- [ ] 6.1 Implement `whatsapp` adapter (`connect_readonly` on `ContactsV2.sqlite` and `ChatStorage.sqlite` + `WhatsApp-Chat-Exporter` JSON import; phone JIDs, `@lid` mapping, `@g.us` exclusion, provisional push names, `Z_PK` cursor).
- [ ] 6.2 Implement `imessage` adapter (`connect_readonly` on `chat.db` + `imessage-exporter` import; phone/email/shortcode/handle classification, Core Data timestamp conversion, `is_from_me` owner anchor, `ROWID` cursor).
- [ ] 6.3 Implement `slack` adapter (`slack-sdk` `users.list` + `auth.test` + `slackdump` export import; cursor pagination, `Retry-After`, bot filtering, opaque `U0…` stub collapse).
- [ ] 6.4 Implement `msgvault` adapter (bidirectional: read `participants` & `identity_links` via `connect_readonly`/CLI/MCP with change cursor; export canonical identity links back through msgvault's sanctioned write interface).

## 7. Bidirectional Export, Write-Back, and CLI Integration

- [ ] 7.1 Implement per-field survivorship resolver (`owner correction > curated directory > CRM > observational`) and `WriteBackEngine` orchestrating dry-run plans, forgotten-person suppression, veto checks, and conflict reporting.
- [ ] 7.2 Add CLI commands (`universal-contacts import`, `universal-contacts export`, `universal-contacts sync --source <adapter>`, `universal-contacts write-back --target <adapter> [--confirm]`) with `--json` output and PII-free logging.

## 8. Hermetic Test Suites and Verification

- [ ] 8.1 Add synthetic fixture suites and boundary-mocked unit tests for every adapter (import, normalization, hard vs. soft identifiers, incremental cursor advance/reset, write-back dry-run/conflict, and determinism).
- [ ] 8.2 Add schema-invariance and license-boundary tests verifying zero DDL changes to `storage.py`, zero direct GPL/AGPL imports, and zero real PII in fixtures or logs.
- [ ] 8.3 Document Signal and Telegram future-adapter extension guides and verify `uv run pytest -q` and `uvx ruff check src tests --select F` pass cleanly.
