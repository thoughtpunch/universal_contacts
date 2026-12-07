# Design: Source adapters for 1.0

## Context

Today there is one connector: `AppleContactsProvider`, the only entry in `providers.REGISTRY`.
`file_contacts.py` imports and exports name, emails and phones as JSON, CSV and vCard.

`contact-facts-ledger` adds:
- `ContactFields` on `DirectoryCard` and `IdentitySignal`;
- source Claims;
- survivorship by trust rank.

This change gives those Claims real sources and writes the card back out.

## Goals / Non-Goals

**Goals:**
- One adapter contract.
- Deep coverage of address books, through Apple Contacts and CardDAV.
- msgvault in both directions.
- A push format for agents.
- Write-back that cannot leak agent guesses or forgotten people.

**Non-Goals:**
- The post-1.0 list in proposal.md.
- Background schedulers.
- Two-way merge of unknown remote edits into owner Claims: a remote edit is a source Claim, and
  survivorship decides.

## Decisions

### 1. Contract (`providers/base.py`, `schemas/providers.py`)

- `AdapterManifest(ProviderManifest)` adds:
  - `source_name`;
  - `trust_rank: int`;
  - `supports_incremental`, `supports_directory_mode` and `supports_write_back`;
  - `required_credentials: tuple[str, ...]`, which holds `SecretStore` keys, never values;
  - `extra_dependency: str | None`.
- `SourceAdapter`:
  - `manifest()`;
  - `check_health(secrets, now) -> ProviderHealth`;
  - `sync(ctx: AdapterSyncContext) -> SyncResult`.
- `AdapterSyncContext` injects `identity_sink`, `directory_sink`, `retractor`, `secrets`, the
  stored `watermark`, `default_phone_region` and `now`.
- `SyncResult` holds aggregates only: `cards_upserted`, `signals_emitted`, `retracted`,
  `new_watermark` and `cursor_reset`.
- `WritableSourceAdapter`:
  - `plan_write_back(people, ctx) -> WriteBackPlan`;
  - `apply_write_back(plan, plan_token, ctx) -> WriteBackResult`.
- The registry imports adapters lazily. A missing extra raises `ProviderUnavailableError` with
  `uv sync --extra <name>` in `user_action`.
- The watermark is opaque JSON per `sync_state.source`, for example
  `{"sync_token": "…", "books": {...}}`.

### 2. Source naming

| Adapter | `source` | `card_id` |
|---|---|---|
| Apple Contacts | `apple_contacts` | `CNContact.identifier` |
| Files | `file:<label>` | vCard UID, else a digest of the record |
| CardDAV | `carddav:<account>/<book>` | the resource href |
| msgvault | `msgvault` | profile vCard UID, or `participant:<id>` |
| JSONL push | `push:<tool>` | `content_hash` of the line |

`<account>` is the owner-chosen slug and never an email address, so log lines stay free of
personal data.

### 3. CardDAV (`providers/carddav.py`)

**Transport.** `httpx.Client` with timeouts. `Retry-After` is honoured on 429 and 503, with
bounded backoff. Logs record counts only.

**Discovery (RFC 6764).**
1. `/.well-known/carddav`.
2. `current-user-principal`.
3. `addressbook-home-set`.
4. A Depth-1 `PROPFIND` lists the books.

The owner selects books by slug.

**Initial read.**
- `sync-collection` with an empty token where the server supports it.
- Otherwise `PROPFIND getetag` at Depth 1, then `addressbook-multiget` in chunks of 100.
- The new token is stored.

**Incremental read.**
- `sync-collection` with the stored token.
- A 404 member is a deletion and goes to `retract_absent_directory_cards` for that href.
- A `valid-sync-token` precondition failure (403 or 409) clears the token, runs a full read, and
  sets `cursor_reset = true`.
- A full read retracts absent cards only when at least one card was read. This keeps the existing
  empty-read guard.

**Parsing.** vobject parses vCard 3.0 and 4.0. A parse failure on one card skips that card: the
href is counted and its card is not retracted. It never aborts the book.

**Authentication** comes from `SecretStore` env keys only:
- `basic`: user plus an app-specific password, for iCloud, Fastmail and Nextcloud;
- `bearer`: an OAuth token, for Google.

A 401 returns `ProviderHealth(status=unauthorized, user_action=…)`.

**XML** is parsed with stdlib `xml.etree.ElementTree`. Python's bundled expat ≥ 2.4.1 refuses
billion-laughs expansion, and a test pins that.

### 4. Google

Google CardDAV (developers.google.com/people/carddav):
- requires OAuth 2.0;
- serves vCard 3.0;
- supports `sync-collection` with tokens valid for 29 days and `getetag`;
- updates through `PUT` with `If-Match`;
- creates through `POST`.

The adapter detects the Google host and creates cards by `POST`. Elsewhere it uses `PUT
<person_id>.vcf` with `If-None-Match: *`.

The People API is not adopted:
- it adds `google-api-python-client` and a second write path;
- its `resourceName` drifts on link edits;
- `otherContacts` are auto-saved strangers, not curated contacts;
- its only gain is `metadata.verified`.

Revisit after 1.0.

### 5. Write-back (`writeback.py`)

**Plan.** For each target card linked to a person (that is, the person's lineage holds a
`directory_cards` row for this source), the plan diffs the survivorship card against the fetched
remote vCard.

**Items.** Each item is `update`, `create`, `delete` or `skip`, with a reason:
- `create` is planned only for people the owner selects with `--create`; the default is none.
- `delete` is planned only for a card that this tool created (it has a receipt) for a person who
  is now forgotten. It is applied only when it is in the confirmed plan.

**What is written.**
- Current card values only.
- A value whose governing Claims are all `agent` or `inferred` is excluded unless the target's
  config lists those tiers in `write_back.include_asserted_by`.
- A forgotten person is never written.

**What is kept.**
- Every remote property and parameter UC does not model: `NOTE`, `PHOTO`, `X-*`, groups.
- The remote `UID` of an existing card. A created card gets `UID:urn:uuid:<person_id>`.

**Plan token.** The plan returns a digest token in the `same_person.py` style, bound to the
target, each item's ETag and the planned bytes. Apply rejects a stale token.

**Apply.** Each write uses `If-Match: <etag>`.
- 412 marks the item `conflict_remote_changed`, and the next sync re-plans it. There is no blind
  retry.
- Each success appends a `write_back_receipts` row.

**Receipts.**

```sql
CREATE TABLE IF NOT EXISTS write_back_receipts (
  receipt_id TEXT PRIMARY KEY NOT NULL CHECK (receipt_id <> ''),
  source TEXT NOT NULL, card_id TEXT NOT NULL, person_id TEXT NOT NULL,
  field TEXT NOT NULL, value_normalized TEXT NOT NULL,
  written_claim_ids TEXT NOT NULL,          -- JSON list; asserted_by is read from these
  etag_after TEXT, written_at TEXT NOT NULL,
  created_at TEXT NOT NULL DEFAULT '', updated_at TEXT NOT NULL DEFAULT ''
);
```

When a later sync reads a value that matches a receipt for the same `(source, card_id)`, it
records no new source Claim for that value, and the existing provenance stands. Without this,
an agent's value written to iCloud would come back as a `source` Claim and outrank its own
origin. Creating a card also appends a `field = '_card'` marker receipt whose `value_normalized` is
the href. Forget deletes the person's value receipts and keeps only these markers, which hold no
contact value. They are what lets a later plan offer to delete a card UC created.

### 6. msgvault (`providers/msgvault.py`)

- **Version gate.** The adapter reads `GET /api/v1/health`, which needs a key when one is
  configured, and requires `api_schema_version` ≥ the pinned minimum. Otherwise it returns
  `ProviderUnavailableError` with an upgrade `user_action`.
- **Profiles.** `GET /api/v1/people/directory`, paged, gives curated profiles. Each becomes a
  directory card: `card_id` = the vCard UID, plus profile emails and phones and the display name.
- **Participants.**
  - Participants become `IdentitySignal`s, with handles mapped to `IdentifierType`s.
  - The display name has `IdentityNameKind.candidate`, so it never becomes a curated name.
    msgvault's rule "names alone never combine people" is kept by construction, because only
    hard identifiers link.
  - The participant listing route is pinned in task 1.2 (open question 2).
- **Credentials.** The API key comes from `SecretStore`. The base URL defaults to loopback.
- **Export target.** `export --format vcard --target msgvault` writes 4.0 cards with
  `UID:urn:uuid:<person_id>` into a file or a CardDAV collection that msgvault subscribes to. A
  verification step reads `GET /api/v1/people/by-uid?uid=…` back and reports the profiles it
  mapped. UC never writes to msgvault's database or write API.

### 7. JSONL identity-signal format (`signals_jsonl.py`)

One JSON object per line:

```json
{"schema":"uc.identity-signal/1","source":"push:hermes","observed_at":"2026-12-07T10:00:00Z",
 "identifiers":[{"type":"email","value":"carol@example.com"},
                {"type":"whatsapp_jid","value":"1234567@lid"}],
 "display_name":"Carol","context":"Hermes WhatsApp gateway","is_self":false}
```

**Validation.**
- `type` must be an `IdentifierType` value.
- `source` must start with `push:`.
- `observed_at` must be timezone-aware.
- Unknown keys are refused, matching `IdentitySignal`'s strictness.
- An error names the line number and the field, never the value.

**Ingest.**
- `import --format signals-jsonl FILE|-` previews by default (counts, would-link, would-create,
  errors) and applies with `--apply`.
- Re-pushing a file is cheap and idempotent through the existing input-digest replay cache.
- `display_name` becomes a candidate name.
- `is_self: true` lines are held and reported. They apply only with
  `--trust-self push:<tool>`, so a tool can never silently re-stamp the owner.

### 8. Apple Contacts mapping additions

The adapter adds these to `ContactFields`:
- `nickname`;
- `postalAddresses` → `address`;
- `birthday` → `birthday`, with year-less dates as `--MM-DD`;
- `dates` labelled anniversary → `anniversary`;
- `urlAddresses` → `url`, with social URLs also as `handle`;
- `instantMessageAddresses` and `socialProfiles` → `handle`;
- `organizationName`, `jobTitle` and `departmentName`;
- `contactRelations` → `relationship`.

Its existing identifier mapping is unchanged.

## Risks / Trade-offs

- **CardDAV servers vary.** The adapter is tested against Radicale (an external process) and
  recorded fixtures for iCloud, Google and Fastmail response shapes, all synthetic.
- **Receipts suppress some genuine source edits.** If the owner retypes the exact value UC wrote,
  it stays attributed to the original Claim. That is the honest attribution.
- **The msgvault API is self-declared alpha.** The version gate makes a break loud, not silent.

## Migration Plan

1. Run the additive DDL for `write_back_receipts`.
2. Run `git rm` on `add-universal-source-adapters`.
3. Existing `apple_contacts` sync state keeps working; the first sync after this change fills
   `fields_json`.
