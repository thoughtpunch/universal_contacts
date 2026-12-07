# Proposal: Source adapters for 1.0 (`source-adapters-v1`)

**Supersedes `add-universal-source-adapters`**, which is deleted in this commit. That change
specified 21 adapters and had completed 0 of its 32 tasks. Its contract ideas are kept below.
The rest is cut to what 1.0 needs.

## Why

Two roadmap roles need sources: the **Linker** (more evidence for "is this this person?") and the
**Exporter** (vCard, CardDAV write-back, ID maps). The three agent questions are answered better
with **a few deep sources** than with many shallow ones:

- **Address books** carry the curated names, numbers and dates that answer question 3.
- **msgvault** carries the handles that people actually message from.
- **A push format** lets Hermes, OpenClaw and other tools report handles they observe, without
  us writing a reader for every app.

Writing back the survivorship card closes the loop. The owner's phone and the agent's vault then
agree.

## What Changes

- **Adapter contract** (kept from the superseded change):
  - a `SourceAdapter` protocol (`manifest`, `check_health`, `sync`) and an optional
    `WritableSourceAdapter` (`plan_write_back`, `apply_write_back`);
  - an `AdapterManifest` that adds `trust_rank` (used by `contact-facts-ledger` survivorship),
    `supports_incremental`, `supports_write_back`, `required_credentials` and `extra_dependency`;
  - the cursor kept as JSON in `sync_state.watermark`;
  - typed `SyncResult` aggregates;
  - lazy optional extras.
- **Apple Contacts** conforms to the contract and maps every Claim field: nicknames, postal
  addresses, birthday, dates, URLs, social and IM handles, organisation, title, department and
  relations. It stays read-only in 1.0.
- **Files**: the existing vCard/CSV/JSON import learns the full `ContactFields`:
  - vCard 2.1, 3.0 and 4.0 through vobject, including the Apple `itemN.X-ABLabel` and
    `X-ABRELATEDNAMES` forms;
  - extra optional CSV and JSON columns.
- **Generic CardDAV, read and write-back**, one adapter for iCloud, Fastmail, Nextcloud and
  Google:
  - discovery (RFC 6764);
  - `sync-collection` tokens (RFC 6578), with a full resync when a token expires;
  - ETags and `If-Match`/`If-None-Match` on every write.
- **Google**: CardDAV covers Google in 1.0. There is **no People API adapter** (see Decisions).
- **msgvault as a source**: curated profiles and their participants are read through msgvault's
  local HTTP API, gated on its API schema version. Display names arrive as candidates only.
- **msgvault as an export target**: a vCard 4.0 export, or a CardDAV collection msgvault
  subscribes to, carrying `UID:urn:uuid:<person_id>`. msgvault adopts a subscribed card's UUID
  UID, so the ID stays the same in both tools.
- **JSONL identity-signal push format** (`uc.identity-signal/1`): a documented line format with
  CLI import. It is previewed by default, gives per-line typed errors, and holds `is_self` lines
  unless the owner opts in.
- **Write-back rules**:
  - write the survivorship card;
  - never write a forgotten person;
  - never write `agent` or `inferred` values unless the owner opts in per target;
  - preserve remote properties we do not model;
  - stop agent values being laundered into source claims by recording write-back receipts;
  - dry-run plan first, with an apply bound to the plan digest.
- **Post-1.0 list** (explicit and out of scope): CRMs (HubSpot, Salesforce, Pipedrive, Twenty,
  Monica), Microsoft Graph, Google People API, Gmail and calendar headers, CalDAV attendees,
  Slack, Signal, Telegram, LinkedIn exports, WhatsApp and iMessage readers, and Apple Contacts
  write-back.

## Capabilities

### Modified Capabilities
- `source-ingest`: the adapter contract, Apple Contacts field mapping, files, CardDAV, msgvault,
  the JSONL push format, and the connector inventory.
- `export`: CardDAV write-back, the msgvault export target, and removal of the stale "no file
  exporters" baseline requirement.
- `universal-schema`: the `write_back_receipts` table.

No new capability. The superseded change's `source-adapters` and `source-integrations` fold into
`source-ingest`.

## Impact

- New `providers/base.py`, `providers/carddav.py`, `providers/msgvault.py` and
  `signals_jsonl.py`; `apple_contacts.py` and `file_contacts.py` extended; CLI commands `sources`,
  `sync carddav`, `writeback plan|apply`, `import --format signals-jsonl`.
- Dependencies: none new in the core. CardDAV uses `httpx` (already a dependency) and stdlib
  `xml.etree` with expat ≥ 2.4.1; vCard stays in the `vcard` extra.
- Requires `contact-facts-ledger` (Claims, `ContactFields`, survivorship) and `stable-person-ids`.

## Prior Art

Research: [entity resolution and standards](../../../docs/research/2026-12-07-entity-resolution-and-standards.md)
§2.1–2.4; [msgvault](../../../docs/research/2026-12-07-msgvault-hermes-openclaw.md) §1.2, §1.5
and §6. Repositories checked with `gh api` on 2026-12-07.

**Reused:**
- `py-vobject/vobject` (58★, Apache-2.0, pushed 2026-12-07), already the `vcard` extra; the low
  star count is accepted because it is the maintained fork.
- `encode/httpx` (16,036★, BSD-3-Clause), already a dependency.
- The stdlib `xml.etree`.
- `Kozea/Radicale` (5,284★, GPL-3.0), as an external test server only.
- msgvault's documented HTTP API: `kenn-io/msgvault` (2,237★, MIT).
- From this repository: `IdentitySink`, `DirectoryCardSink`, `SourceRecordRetractor`,
  `sync_state`, the `SecretStore` env-only credential rule, and the `same_person.py` plan-token
  pattern.

**Considered and not adopted:**
- `pimutils/vdirsyncer` (1,925★, licence NOASSERTION): a sync application with its own state.
  It hides sync tokens and ETags, which our write-back must own.
- `python-caldav/caldav` (415★): CalDAV only.
- `tiran/defusedxml` (560★, last push 2024-09): stdlib expat already defends against entity
  expansion.
- `google-api-python-client` (8,994★): only needed for the People API, which is not adopted.

**Built, and why:**
- A thin CardDAV client (about 4 REPORT/PROPFIND shapes), because no maintained permissive Python
  CardDAV client library exists.
- The write-back planner, because survivorship and receipt rules are ours.
- The msgvault mapping.
- The JSONL format, because no standard covers pushed identity observations.

## Decisions

- **Google through CardDAV, not the People API.** Google CardDAV has sync tokens, ETags and
  `If-Match` writes. The People API would add a heavy SDK and a second write path for little gain
  (design.md §4).
- **Apple Contacts stays read-only.** iCloud users get write-back through CardDAV.

## Out of scope

Everything in the post-1.0 list. Hosted OAuth brokers. Background sync daemons; sync runs when
invoked. Deleting remote cards, except a confirmed plan item for a card UC created for a person
who is now forgotten.

## Open questions

1. Google OAuth: 1.0 reads a bearer token from `UNIVERSAL_CONTACTS_SECRET_<KEY>`. Should we ship
   an installed-app OAuth flow, which needs a registered client ID?
2. msgvault participant enumeration: the API documents `/api/v1/people/directory` and
   `/api/v1/participants/{id}`. Pin the listing route against v0.26 in task 1.2, or fall back to
   the CLI's `--json`?
3. Default trust ranks. The proposal is: address books 10, files 20, msgvault 30, pushed signals
   40.
