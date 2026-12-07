# Design: Location enrichment (row 5)

## Context

Row 3a (`contact-facts-core`) gives the vault Claims with tiers (`owner` > `source` > `agent`
> `inferred`), survivorship, bitemporal reads, and a closed field set that already declares
`location` and `phone_location` as write-disabled. Row 4a (`trusted-sources-and-exports`) owns
`apple_mapping.py`, which maps the already-fetched postal-address key to structured `address`
Claims with labels, and the file importer's `ADR`. `local_heuristics.py` already calls the
phonenumbers offline geocoder, but only to write free-text evidence strings. No location value
exists anywhere.

**Scope.** This row owns the two fields' shape, tier guard and derivation, location ingest from
address Claims and `TZ`, `ucontacts enrich location`, and the engine read model. It does not
edit row 7b's identity API (city index), row 9a's MCP schemas or guide, or row W2's planner.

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
- a guess cannot leak into row 7b's city index by accident.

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

- **Addresses (Apple and vCard).** For each `address` source Claim written by row 4a's
  importers, the same ingest transaction writes one `location` Claim (basis `card_address`,
  `params.address_claim_id`) from the same source record, taking `country_code`, `region`,
  `locality` and `postal_code` from the address components. The street is never copied into
  `location`. Retiring the address retires its location.
- **`TZ`.**
  - An IANA name valid in `zoneinfo` becomes `location.timezone` (basis `source_field`).
  - A UTC offset is stored as `utc_offset` only.
  - Anything else is dropped and counted.
- **Country text → code.**
  1. Use an ISO alpha-2 code as given.
  2. Otherwise, look it up case-insensitively in a table built once from phonenumbers
     (`SUPPORTED_REGIONS` → `example_number` → `country_name_for_number(…, "en")`).
  3. Otherwise, store it as text with no code.
- **Owner.** `ucontacts update --field location` follows row 3a's verbs. An agent write through
  `update_contact` would be an `agent` Claim, which is not allowed on `location`: the engine
  refuses it with a typed error that points to the owner CLI (whatever surface called it).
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

### 7. Engine read model, and what later rows consume

- **Read model.** `get_card` adds `location`, `phone_location` and `best_location`, each with
  `basis`, `confidence` and `asserted_by`. This is the only surface this row changes.
- **Consumers (not edited here).** Row 7b builds `given@city` keys from surviving
  `location.locality` and admits `phone_location` only behind its `include_phone_location`
  opt-in as a separate `phone_city` field. Row 9a imports the read model into the wire schemas
  and owns the `contacts_guide` wording of the display rule. Row W2 tests that no plan contains
  a location item. Each of those rows carries its own scenarios.

### 8. Privacy, forget, logging

- **Forget.** Both fields are Claims, so row 3a's claims purger in row 2c's `FORGET_PURGERS`
  erases them, and derivation never runs for a forgotten lineage. No separate cache
  exists.
- **Logging.** Logs report counts by precision, reason and conflict only, never a place or a
  number.

### 9. Schema: enabling the fields without a rebuild

Row 3a's `claims.field` CHECK already lists both fields. This row registers their value shape
and normalizer in `claims.py` (lifting `field_not_enabled`) and adds a `BEFORE INSERT` trigger
on `claims` that aborts a `location` Claim whose `asserted_by` is not `owner` or `source`, and a
`phone_location` Claim whose `asserted_by` is not `inferred`. Triggers can be added in place, so
no row rebuilds the table.

## Review responses

| Finding | Response |
|---|---|
| **Order review 2026-12-07** — Codex 2, agy 5: this row edited row 7b's city index, row 9a's MCP schemas and guide, and row W2's planner test | Removed: §7 lists them as consumers only; the identity-resolution delta is gone. |
| agy 11: field CHECK omitted location, forcing a rebuild | Row 3a declares both fields; §9 enables them with a trigger. |
| agy 11: stale claim that the Apple connector does not fetch postal addresses | Corrected in Context; addresses arrive through row 4a. |

## Risks / Trade-offs

- **phonenumbers data changes between releases.** `rule_version` makes the change visible,
  and the next run re-derives.
- **Owners may read "Denver" as fact.** The label and the separate field mitigate this; row 9a
  repeats the label in the guide.
- **Non-NANP localities stay as raw labels.** That is accepted for 1.0 because it is honest.

## Open questions

1. Should the owner be able to suppress `phone_location` for one person (for example, a
   known relocation)? Proposed: an owner `deny` Claim on that phone's `phone_location`,
   using the ledger's existing verb.
