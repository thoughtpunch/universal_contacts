# Design: Source adapters for 1.0

## Context

Today there is one connector, `AppleContactsProvider`. `file_contacts.py` imports and exports
name, emails and phones. `contact-facts-ledger` adds Claims, authority stamping,
`ContactFields`, `is_linkable_key`, a vCard 4.0 serializer and JSContact. The roadmap fixes two
rules:
- only the owner and owner-configured address books hold **linking authority**;
- every ingest path holds a record that would bridge two people.

## Goals / Non-Goals

**Goals:**
- Trusted address-book ingest without DAV code.
- msgvault and agent evidence that never links on its own.
- File exports keyed by `person_id`.

**Non-Goals:**
- Any remote write.
- OAuth.
- Background sync.
- Downstream ID maps.

## Decisions

### 1. Contract

```python
class AdapterManifest(ProviderManifest):
    source_name: str
    authority: Literal["source", "agent"]
    trust_rank: int
    required_credentials: tuple[str, ...]  # SecretStore keys only
    extra_dependency: str | None
```

`SourceAdapter.sync(ctx) -> SyncResult` returns aggregates only: `cards_upserted`,
`signals_emitted`, `retired`, `held_bridges`, `new_watermark`, `cursor_reset`. The adapter's
`authority` is what the ledger stamps as `asserted_by`, and an adapter cannot override it per
record. The registry imports adapters lazily; a missing extra raises `ProviderUnavailableError`
naming `uv sync --extra <name>`.

| Adapter | `source` | `authority` | `card_id` |
|---|---|---|---|
| Apple Contacts | `apple_contacts` | source | `CNContact.identifier` |
| File | `file:<label>` | source | vCard UID, else a record digest |
| vdir snapshot | `vdir:<name>` | source | file name without `.vcf` |
| msgvault | `msgvault` | agent | profile vCard UID, or `participant:<id>` |
| JSONL push | `push:<tool>` | agent | content hash of the line |

### 2. vdir snapshot import

The owner runs vdirsyncer, or any tool that writes the vdir layout (one item per file,
written atomically), into a directory the owner configures. `ucontacts import vdir PATH --source
vdir:<name>` parses each `*.vcf` with the existing file importer in directory mode, through
`DirectoryCardSink`.

**Complete-snapshot evidence.** Absent cards are retired only when all of these hold:
1. every `.vcf` file parsed;
2. there are no partial or temporary files (`*.tmp`, dotfiles other than `.vdirsyncer*` status
   files);
3. the directory listing and every file's mtime are unchanged between the start and the end of
   the read;
4. the read found at least one card, unless the owner passes `--confirm-empty`;
5. the number of cards to retire is no more than max(5, 20%) of the source's last seen set,
   unless the owner passes `--confirm-deletions`.

If any check fails, the import still upserts what it read, retires nothing, and reports
`incomplete_snapshot` with the failed check.

A retired card's Claims are retired at the read time. They are not retracted (ledger §8).

### 3. Apple Contacts and files

**The Apple field mapping is owned here.** `apple_mapping.py` is one bidirectional table, and
`contacts-writeback` imports it for writes rather than restating it:
- `CNContact` key ↔ `ContactFields` field, plus the keys-to-fetch list both directions use;
- `CNLabel*` constants and custom labels ↔ `params.label` (unknown labels round-trip as text);
- `CNSocialProfile` / `CNInstantMessageAddress` service strings ↔ the ledger's
  `HANDLE_SERVICE_MAP`;
- for each field, whether it is `modelled` or `unmodelled`; writeback's loss accounting reads
  this flag.

The fields mapped in 1.0:
- `nickname`;
- `postalAddresses` → `address`;
- `birthday`, with year-less dates as `--MM-DD`;
- anniversary `dates` → `anniversary`;
- `urlAddresses`, `socialProfiles` and `instantMessageAddresses` → `url` or `handle`;
- organisation, title and department;
- `contactRelations` → `relationship`.

A fixture test runs `to_fields(from_fields(f)) == f` for every modelled field over mocked
`CNMutableContact` objects, so the read and write directions cannot drift.

The file importer:
- parses vCard 3.0 with vobject and every `VERSION:4.0` card with the ledger's in-house
  `vcard4.parse`, whose provenance round-trip proof the ledger owns (ledger §10);
- keeps `PID`/`CLIENTPIDMAP` in `params` as provenance only; the import's own tier applies;
- maps `itemN.X-ABLabel` to `params.label`;
- maps `X-ABRELATEDNAMES` to `relationship`;
- drops vCard 2.1 from 1.0, with a typed error naming the version;
- accepts optional CSV and JSON columns: `nicknames`, `organization`, `title`, `birthday`,
  `urls`, `addresses`.

Every hard value passes the ledger's `link_key` before it can link (ledger §2, §4). A
tenant-scoped handle carries its workspace or tenant as `params.issuer`, or it is evidence only.

### 4. msgvault (agent authority)

- **Version gate.** `GET /api/v1/health` must report an `api_schema_version` at or above the
  pinned minimum. Otherwise the adapter raises `ProviderUnavailableError` with an upgrade
  `user_action`.
- **Credentials.** The API key comes from `SecretStore`. The base URL defaults to loopback.
- **Profiles.** `GET /api/v1/people/directory`, paged, gives curated profiles.
- **Participants.** Read through the route pinned in task 1.2.
- **Each record** becomes an observation through `agent-identity-api`'s `observe` with
  `source = msgvault`:
  - it may locate a person by an existing linkable key;
  - every new value becomes an `agent` Claim;
  - display names are candidates;
  - a record that reaches two people is held.
- **The database is never opened.**

### 5. JSONL push format (`uc.identity-signal/1`, agent authority)

```json
{"schema":"uc.identity-signal/1","source":"push:hermes","observed_at":"2026-12-07T10:00:00Z",
 "identifiers":[{"type":"email","value":"carol@example.com"}],
 "display_name":"Carol","context":"Hermes gateway"}
```

**Validation.**
- `type` is an `IdentifierType` value.
- `source` matches `push:[a-z0-9_.-]{1,48}`.
- `observed_at` is timezone-aware.
- Unknown keys, including `is_self`, are refused.
- An error names the line number and the field, never the value.

**Applying.**
- `ucontacts import signals-jsonl FILE|-` previews by default (would-locate, would-create, held,
  errors) and applies with `--yes`.
- Each line goes through `observe` exactly as for msgvault.
- Re-pushing the same file is idempotent.
- `docs/signals-jsonl.md` documents the format, with a JSON Schema.

### 6. Exports

The vCard 4.0 and JSContact exporters come from the ledger: `uid` = `urn:uuid:<person_id>`.
`export --format csv|json` gains `person_id` as its first column or key. Exports are local
files written through the CLI. MCP bulk export is out of 1.0. Forgotten people are never
exported.

## Review responses

| Finding | Response |
|---|---|
| Codex 1 — agent evidence gains authority through JSONL and msgvault | Fixed: §1 `authority = agent`; §4 and §5 route through `observe`. |
| Codex 2 — a single record fuses two people | §4 and §5 hold bridges through `observe`; trusted imports use the ingest bridge hold from `agent-identity-api`. |
| Codex 20, agy 22 — unsafe write-back; Google OAuth | Cut: no CardDAV client, write-back, OAuth or receipts. vdir snapshot import with complete-snapshot evidence (§2). |
| agy 17 — vobject and 4.0, 2.1 | Fixed: every 4.0 input goes through the ledger's `vcard4.parse`, whose property-level provenance round-trip proof the ledger owns; vobject reads 3.0 only; vCard 2.1 is dropped from 1.0 (§3). |
| Codex verify 13 — writeback assumes the adapter mapping | Fixed: §3 `apple_mapping.py` is the one bidirectional Apple mapping, owned here and imported by `contacts-writeback`, with a read/write round-trip test. |
| agy 28 — `--apply` vs `--yes` | Fixed: `--yes`, under the `ucontacts` CLI name. |
| agy 29e — vdirsyncer licence, defusedxml | Licence corrected to BSD-3-Clause. defusedxml is moot because no XML is parsed. |

## Risks / Trade-offs

- **Address-book freshness now depends on the owner's vdirsyncer schedule.** This is accepted
  for 1.0, because a missed sync only delays updates and never loses data.
- **vdirsyncer is invisible to us.** The snapshot checks stand in for its exit status.
