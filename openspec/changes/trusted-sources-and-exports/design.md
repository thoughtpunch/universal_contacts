# Design: Trusted sources and exports (row 4a)

## Context

Today there is one connector, `AppleContactsProvider`, which fetches unified contacts
(including `CNContactPostalAddressesKey`) but maps only identifiers, organisation fields and
relations. `file_contacts.py` imports and exports name, emails and phones. Row 3a added Claims,
authority stamping, `ContactFields`, `directory_cards.fields_json` (covered by
`content_digest`), `HANDLE_SERVICE_MAP` and a static trust map; row 3b added `link_key`. The
roadmap fixes two rules: only the owner and owner-configured address books hold **linking
authority**, and every ingest path holds a record that would bridge two people (rows 0b/0c).

## Goals / Non-Goals

**Goals:** trusted address-book ingest without DAV code; one Apple mapping for read and write;
file codecs with a provenance round-trip proof; exports keyed by `person_id`.

**Non-Goals:** agent evidence (row 4b); any write (rows W1–W3); OAuth; background sync;
downstream ID maps; location derivation (row 5).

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
`signals_emitted`, `retired`, `held_bridges`, `new_watermark`, `cursor_reset`. The manifest's
`authority` is what row 3a stamps as `asserted_by`; an adapter cannot override it per record.
The registry imports adapters lazily; a missing extra raises `ProviderUnavailableError` naming
`uv sync --extra <name>`. Row 3a's `SOURCE_TRUST_RANK` is replaced by a lookup of
`AdapterManifest.trust_rank` by `source_name` (owner stays 0); survivorship is unchanged.

| Adapter | `source` | `authority` | `card_id` |
|---|---|---|---|
| Apple Contacts | `apple_contacts` | source | `CNContact.identifier` |
| File | `file:<label>` | source | vCard UID, else a record digest |
| vdir snapshot | `vdir:<name>` | source | file name without `.vcf` |

### 2. Apple mapping (imported by row W2)

`apple_mapping.py` is one bidirectional table; row W2 imports it for writes rather than
restating it:
- `CNContact` key ↔ `ContactFields` field, plus the keys-to-fetch list both directions use;
- `CNLabel*` constants and custom labels ↔ `params.label`; unknown labels round-trip as text;
- `CNSocialProfile` / `CNInstantMessageAddress` service strings ↔ `HANDLE_SERVICE_MAP`;
- per key, `modelled` or `unmodelled`; row W2's loss accounting reads this flag.

Fields mapped in 1.0: `nickname`; **`postalAddresses` → `address`** with `street`,
`locality` (city), `region` (state), `postal_code`, `country`, `country_code`
(`ISOCountryCode`) and the label; `birthday` (year-less as `--MM-DD`); anniversary `dates` →
`anniversary`; `urlAddresses`, `socialProfiles`, `instantMessageAddresses` → `url` or `handle`
(with labels); organisation, title, department; `contactRelations` → `relationship` (label
kept); email and phone labels.

`location` and `phone_location` have **no** mapping: they are derived by row 5 and can never be
planned for a write. Because `fields_json` is part of `content_digest` (row 3a), an edit that
touches only a postal address or a label is a card change.

A fixture test runs `to_fields(from_fields(f)) == f` for every modelled field over mocked
`CNMutableContact` objects, so the read and write directions cannot drift.

### 3. Files

- vCard 3.0 is parsed by vobject; every `VERSION:4.0` card by `vcard4.parse` (§5).
- `PID`/`CLIENTPIDMAP` are kept in `params` as provenance only; the import's own tier applies
  and `X-UC-ASSERTED-BY` is never taken as authority.
- `itemN.X-ABLabel` → `params.label`; `X-ABRELATEDNAMES` → `relationship`; `ADR` → `address`.
- vCard 2.1 is refused with a typed error naming the version.
- CSV and JSON accept optional `nicknames`, `organization`, `title`, `birthday`, `urls`,
  `addresses`.

Every hard value passes row 3b's `link_key` before it can link. A tenant-scoped handle carries
its workspace as `params.issuer`, or it is evidence only. Records whose keys reach two live
people are held by the ingest bridge rule (rows 0b/0c).

### 4. vdir snapshot import

The owner runs vdirsyncer, or any tool that writes the vdir layout atomically, into a directory
they configure. `ucontacts import vdir PATH --source vdir:<name>` parses each `*.vcf` through
the file importer in directory mode, via `DirectoryCardSink`.

**Complete-snapshot evidence.** Absent cards are retired only when all hold:
1. every `.vcf` parsed;
2. no partial or temporary files (`*.tmp`, dotfiles other than `.vdirsyncer*` status files);
3. the listing and every mtime are unchanged between start and end of the read;
4. at least one card was read, unless `--confirm-empty`;
5. at most max(5, 20%) of the source's last seen set would retire, unless
   `--confirm-deletions`.

If any check fails, the import upserts what it read, retires nothing, and reports
`incomplete_snapshot` with the failed check. A retired card's Claims are retired at the read
time, not retracted (row 3a §9).

### 5. vCard 4.0 and JSContact codecs (moved from `contact-facts-ledger`)

`vcard4.py` (about 250 lines: escaping, line folding and unfolding, parameter quoting per RFC
6350) reads and writes. Writing:
- `UID:urn:uuid:<person_id>`; `PREF=1` on each preferred value;
- `provenance=none|pid|full`: `CLIENTPIDMAP` per source, `PID` per property, and
  `X-UC-ASSERTED-BY` in `full`.

**Round-trip proof.** For each mode, `parse(write(card))` yields the same values, `params`
(type, label, pref), `PID`s and `CLIENTPIDMAP` URIs, property by property. A synthetic golden
corpus with folded lines, escaped `,;\\` and multi-PID properties checks `write(parse(text))`
up to folding. Re-importing an exported card maps each `PID` back to its `CLIENTPIDMAP` source
and keeps the import's tier.

`jscontact.py` emits a JSContact Card (`version: "2.0"`) with `uid`, per-value map keys from a
stable digest of `(field, value_normalized)`, and provenance under the project's vendor prefix.

### 6. Exports

`ucontacts export --format vcard|jscontact|csv|json` writes local files: vCard and JSContact
carry `uid` = `urn:uuid:<person_id>`; CSV and JSON lead with `person_id`.
`exclude_asserted_by` omits values whose only current Claims are in the excluded tiers.
Forgotten people are never exported. MCP bulk export is out of 1.0. Writing to an address book
is rows W1–W3 only.

## Review responses (condensed, carried from `source-adapters-v1` and `contact-facts-ledger`)

| Finding | Response |
|---|---|
| Codex 20, agy 22 — unsafe remote write-back; Google OAuth | No CardDAV client or OAuth; vdir snapshot import (§4). Write-back to the local Contacts framework is rows W1–W3 (owner directive 2026-12-07). |
| agy 17 — vobject and vCard 4.0, 2.1 | §3, §5: in-house 4.0 reader/writer with a property-level round-trip proof; vobject reads 3.0 only; 2.1 dropped. |
| Codex verify 13 — writeback assumes the adapter mapping | §2: one bidirectional mapping imported by row W2, with a round-trip test. |
| agy 28, agy 29e — `--apply` vs `--yes`; vdirsyncer licence | `--yes`; BSD-3-Clause. |
| **Order review 2026-12-07** — Codex 2, agy 4: 4 → 7 → 5 → 4 cycle | Split: this row is trusted sources only; msgvault and JSONL are row 4b after row 7b. |
| Codex 5: capture postal addresses and labels now, detect address-only edits | §2 maps addresses and labels; `content_digest` covers `fields_json`. |
| agy 10: move codecs out of the ledger | §5. |
| agy 11: static trust rank in 3a, overridden here | §1. |
| agy 13d: baseline export boundary | MODIFIED delta in `export`. |
| agy 14: text still said write-back is cut | Removed; write-back is rows W1–W3. |

## Risks / Trade-offs

- **Address-book freshness depends on the owner's vdirsyncer schedule.** Accepted for 1.0: a
  missed sync only delays updates and never loses data.
- **vdirsyncer is invisible to us.** The snapshot checks stand in for its exit status.
