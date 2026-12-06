# Change Proposal: Add Universal Source Adapters

## Why

`universal_contacts` currently ships a tested entity-resolution core (`PeopleEngine`) with only a single macOS-only connector (`AppleContactsProvider`) and no file or remote exporters. Users whose contacts are fragmented across cloud address books, mailboxes, calendars, CRMs, messaging apps, exports, and local archives cannot unify or write back canonical contact knowledge without bespoke scripts. Adding a standardized, library-backed adapter layer turns the engine into a true cross-platform global contact mapper without changing the fixed SQLite schema.

## What Changes

- Define a common `SourceAdapter` and optional `WritableSourceAdapter` contract, adapter manifest, data-driven identifier/source-priority registry, configurable default phone region, and sync cursor persistence using existing `sync_state`, `directory_cards`, `identifiers`, and `IdentitySink` interfaces (zero SQLite DDL changes).
- Specify 21 source adapters built on mature, widely adopted open-source libraries and official SDKs (no reinvented protocol parsers or unofficial scrapers):
  - **Address books & DAV**: Apple Contacts (macOS `CNContactStore`), iCloud CardDAV, generic CardDAV, CalDAV attendees.
  - **Cloud productivity suites**: Google Contacts (People API), Gmail (headers + signatures), Google Calendar (attendees), Microsoft Outlook/Exchange contacts & mail headers (Graph), Outlook calendar attendees.
  - **File & personal exports**: vCard (2.1/3.0/4.0), CSV/spreadsheet (Google/Outlook/LinkedIn layouts), LinkedIn GDPR data export.
  - **CRMs**: Salesforce (Contacts/Leads/Accounts), HubSpot, Pipedrive, Twenty CRM, Monica.
  - **Messaging & archives**: WhatsApp (phone JIDs, LIDs, push names, `ContactsV2.sqlite`), iMessage/SMS (`chat.db` handles), Slack (`users.list`), msgvault (participants and identity links).
- Add safe, opt-in bidirectional export and write-back for sources that support mutations (Apple Contacts, CardDAV/iCloud, Google Contacts, Microsoft Graph Contacts, vCard, CSV, Salesforce, HubSpot, Pipedrive, Twenty CRM, Monica, msgvault) with dry-run planning, per-field survivorship, optimistic concurrency (`ETag`/`changeKey`), and forgotten-person suppression.
- Document Signal and Telegram as future adapter targets following the same contract.

## Capabilities

### New Capabilities

- `source-adapters`: Common adapter protocol, manifest, registry, data-driven identifier classification, incremental cursor persistence, auth via user-owned `SecretStore` credentials, rate limiting, privacy/licensing boundaries, write-back safety, and extensibility for future sources (Signal, Telegram).
- `source-integrations`: Per-source import, field mapping, hard vs. soft identifier rules, dedupe keys, incremental sync, export/write-back, and edge-case specifications across all 21 contact, mail, calendar, CRM, file, messaging, and archive sources.

### Modified Capabilities

- `export`: Extend baseline read-only export with file exports (vCard 3.0/4.0, CSV layouts, JSON lines), bidirectional remote write-back orchestration, and msgvault identity-link export.

## Impact

- **Database schema**: Fixed — no new tables or columns required in `src/universal_contacts/storage.py`. Multi-source records use existing `identifiers`, `directory_cards(source, card_id)`, `directory_identifiers`, `sync_state(source, watermark, last_sync_at)`, `merge_veto`, and `persons.entity_kind`.
- **Code modules**: New adapter base module and per-source adapter modules under `src/universal_contacts/providers/`, data-driven identifier/source metadata registry replacing hard-coded priority/enum coupling in `engine.py`/`schemas/identity.py`, configurable default phone region in `schemas/config.py`/`schemas/phone.py`, and CLI import/export commands in `cli.py`.
- **Dependencies**: Grouped under optional `pyproject.toml` extras (`[google]`, `[microsoft]`, `[dav]`, `[vcard]`, `[crm]`, `[slack]`, `[excel]`, `[macos]`, `[all]`) using permissive licenses (MIT, Apache-2.0, BSD); GPL/AGPL tools (`imessage-exporter`, `slackdump`, `Radicale`) remain external processes only and AGPL servers (`Twenty`, `Monica`) are accessed exclusively over HTTP APIs.
- **Security & privacy**: All credentials are user-owned and supplied through `SecretStore` (`UNIVERSAL_CONTACTS_SECRET_<KEY>` or injected keychain); no plaintext credential files, no default-enabled remote calls, and PII-free structured logging throughout.
