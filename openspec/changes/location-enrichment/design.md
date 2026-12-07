# Design: Location enrichment

## Context

`contact-facts-ledger` gives the vault Claims with tiers (`owner` > `source` > `agent` >
`inferred`), a closed field set, survivorship and bitemporal reads. `source-adapters-v1` owns
`apple_mapping.py`, which maps `postalAddresses` to the `address` field, but today's
`providers/apple_contacts.py` does not request the postal-address key, so no address arrives.
`local_heuristics.py` already calls the phonenumbers offline geocoder, but only to write
free-text evidence strings. No location value exists anywhere.

## Goals / Non-Goals

**Goals:**
- Every person carries a best-known location with honest provenance.
- The phone-based guess is a separate fact, never dressed up as a location.
- Derivation is automatic, deterministic, idempotent and offline.

**Non-Goals:**
- Network geocoding, coordinates, movement history.
- Parsing free-text addresses.
- Writing any location to an address book.

## Decisions

### 1. Two fields, not one field with a weak tier (owner directive)

| Field | Tiers allowed | `basis` | Cardinality |
|---|---|---|---|
| `location` | `owner`, `source` | `owner`, `card_address`, `source_field` | multi (one per address or statement); survivorship picks the displayed one |
| `phone_location` | `inferred` only | `phone_prefix` | one per phone Claim |

The two values have different meanings. `location` says where the person is or lives, as the
owner or a source stated. `phone_location` says where a number was issued, which stays true
even when the person lives somewhere else. Keeping them in separate fields means:
- survivorship never has to rank a guess against a statement;
- the writeback guard is structural, since neither field has an Apple mapping;
- a guess cannot leak into the city index by accident.

Rejected: a single `location` field with an `inferred` tier. It would be shadowed whenever a
stated value exists, which loses the fact about the number. Every consumer would also have to
remember to filter by tier.

The `inferred` tier is reused rather than adding a `derived` tier. The ledger already defines
`inferred` as coming from rules, and the `basis` param carries the finer distinction.

**Mapping the original requirement.** "Retire derived values when a stronger basis arrives"
becomes: a stronger basis takes over the *displayed* location, through the display rule in §5.
The `phone_location` Claim itself is retired only when its phone is retired or the rule
version changes.

### 2. Value shape (JSON in `value`, canonical key in `value_normalized`)

```json
location:       {"country_code":"US","country":"United States","region":"US-CO",
                 "locality":"Denver","postal_code":"80201","timezone":"America/Denver"}
phone_location: {"country_code":"US","region":"US-CO","locality":"Denver",
                 "area_label":"Denver, CO","timezones":["America/Denver"],
                 "precision":"locality","line_class":"fixed_or_mobile"}
```

- **Params.**
  - `basis`, `confidence` and `rule_version` (`location-v1+phonenumbers-<version>`).
  - On `location`: `address_claim_id`.
  - On `phone_location`: `phone_claim_id` and `conflicts`, a list of the other phone Claim
    IDs that disagree, with the level at which they disagree.
- **Key.** `value_normalized` is the lowercase `country_code|region|locality`.
- **Unknown parts.** Every part except `country_code` may be null. An unrecognised country
  text keeps `country` and leaves `country_code` null.

### 3. Sources of `location`

- **Apple.** `apple_mapping.py` adds the postal-address key to keys-to-fetch.
  `CNPostalAddress` maps `ISOCountryCode`, `state`, `city` and `postalCode` to the parts.
  Each address gives an `address` Claim plus one `location` Claim (basis `card_address`)
  from the same source record. The street is never copied into `location`.
- **vCard.** `ADR` components (locality, region, code, country) work the same way.
- **`TZ`.**
  - An IANA name valid in `zoneinfo` becomes `location.timezone` (basis `source_field`).
  - A UTC offset is stored as `utc_offset` only.
  - Anything else is dropped and counted.
- **Country text → code.**
  1. Use an ISO alpha-2 code as given.
  2. Otherwise, look it up case-insensitively in a table built once from phonenumbers
     (`SUPPORTED_REGIONS` → `example_number` → `country_name_for_number(…, "en")`).
  3. Otherwise, store it as text with no code.
- **Owner.** `ucontacts update --field location` and MCP `contacts_update` from an agent
  follow the ledger's verbs. An agent value is an `agent` Claim, which is not allowed on
  `location`. That value is refused with a typed error that points to the owner CLI.
- **Region.** The region is ISO 3166-2 only when the source gives a code. Otherwise it is
  kept as text.

### 4. Deriving `phone_location`

For each active phone Claim, `derive(e164, rule_version) -> PhoneLocation | NoBasis` does the
following:

| `number_type` | Result |
|---|---|
| FIXED_LINE, FIXED_LINE_OR_MOBILE (geographic plans, e.g. NANP) | country + area label; locality/region when parseable |
| MOBILE in a non-geographic mobile plan | country only (`precision: country`) |
| VOIP | country only |
| TOLL_FREE, PREMIUM_RATE, SHARED_COST, UAN, PERSONAL_NUMBER, PAGER, VOICEMAIL, UNKNOWN, invalid | `NoBasis(reason)`: no Claim, a reason count only |

- **Locality parse.** When the geocoder description equals the country name, the result is
  country only. For `US` and `CA`, a description of the form `<locality>, <XX>` gives
  `locality` plus region `US-XX` or `CA-XX`; a bare subdivision name gives `region` text.
  For other countries, the description is kept as `area_label` with `precision: area`,
  because we cannot classify it without a gazetteer.
- **Time zones.** `timezone.time_zones_for_number`, minus `Etc/Unknown`, sorted. A number
  with several zones lists them all.
- **Confidence** comes from a fixed, published table:

  | Precision | Confidence |
  |---|---|
  | country | 0.6 |
  | area | 0.4 |
  | NANP locality or region | 0.35 |

  Portability is why locality ranks lowest. These numbers order and label the guesses; they
  are not calibrated probabilities, and surfaces call them `confidence`, never `probability`.
- **Conflicts.** Compare the person's phone locations level by level (country, then region,
  then locality).
  - Where two disagree, each conflicting Claim's confidence is halved and records the other
    Claims in `conflicts`.
  - The person-level summary then has no value at that level and lists every distinct value
    instead.
  - The engine never picks one silently.

### 5. Display rule and read model

`best_location(person, as_of, known_at)` returns:
- `{kind: "location", value, basis, confidence: 1.0 for owner / 0.9 for source}` when a
  surviving `location` exists;
- else `{kind: "phone_location", summary, label: "area code suggests <text>", phones: n,
  conflicts}` when one exists;
- else `null`.

For country-only results, the label says so: "area code suggests United States (country
only)". Both raw fields stay available on `get` with `fields`.

### 6. When derivation runs

- **On ingest.** In the same transaction as any phone Claim change for a person, that
  person is re-derived.
- **`ucontacts enrich location [--person ID] [--yes] [--json]`.**
  - Without `--yes`, it prints a dry-run plan as counts: to add, to retire, unchanged,
    no-basis by reason, conflicts. It writes nothing.
  - With `--yes`, it applies the plan.
  - It also re-derives everyone whose `rule_version` is stale.
- **Idempotency.** A run compares the wanted set `{phone_claim_id → value, params}` with the
  active `phone_location` Claims.
  - A difference retires the old Claim and adds a new one (with `supersedes`).
  - Equal sets write nothing and do not bump `contact_revision`.
- **Locking.** Both paths hold the ledger write lock (`BEGIN IMMEDIATE`). Forgotten and
  merged-away people are skipped.

### 7. Agent and identity surfaces

- **Read model.** The engine read model adds `location`, `phone_location` and
  `best_location`, each with `basis`, `confidence` and `asserted_by`. The MCP wire schemas are
  imported from the engine (`agent-mcp-surface-v1`), so `contacts_get` and `contacts_resolve`
  carry them without a new tool.
- **City index.** `agent-identity-api`'s `given@city` keys are built from surviving
  `location.locality` only. The attribute set gains `include_phone_location: bool = false`.
  When it is true, phone localities join as a separate `phone_city` match field. That field
  is shown as such and is never a `CITY` token in `match_key`.

### 8. Privacy, forget, logging

- **Forget.** Both fields are Claims, so the claims purger in `vault-security`'s forget
  cascade erases them, and derivation never runs for a forgotten lineage. No separate cache
  exists.
- **Logging.** Logs report counts by precision, reason and conflict only, never a place or a
  number.

## Risks / Trade-offs

- **phonenumbers data changes between releases.** `rule_version` makes the change visible,
  and the next run re-derives.
- **Owners may read "Denver" as fact.** The label and the separate field mitigate this, and
  so does a fixed `content_warning`-style note in the guide.
- **Non-NANP localities stay as raw labels.** That is accepted for 1.0 because it is honest.

## Open questions

1. Should the owner be able to suppress `phone_location` for one person (for example, a
   known relocation)? Proposed: an owner `deny` Claim on that phone's `phone_location`,
   using the ledger's existing verb.
