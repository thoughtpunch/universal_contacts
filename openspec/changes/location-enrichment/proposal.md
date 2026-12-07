# Proposal: Location enrichment (`location-enrichment`)

## Prior Art

Libraries checked with `gh api repos/<owner>/<repo>` on 2026-12-07:

| Project | Stars | Licence | Last push | Decision |
|---|---|---|---|---|
| daviddrysdale/python-phonenumbers | 3.8k | Apache-2.0 | 2026-12 | **Reused** (already a dependency) |
| openvenues/libpostal + pypostal | 4.9k / 0.9k | MIT | 2026-05 / 2026-11 | Not adopted |
| pycountry/pycountry | 1.0k | LGPL-2.1 | 2026-11 | Not adopted |
| thampiman/reverse-geocoder | 1.9k | LGPL-2.1 | 2023-03 | Not adopted |
| GeoNames dumps | — | CC-BY 4.0 | — | Not adopted |

**Reused:**
- python-phonenumbers' offline `geocoder`, `timezone` and `number_type`. The free tier in
  `providers/phone_enrichment/local_heuristics.py` already calls them. Its region codes are
  ISO 3166-1 alpha-2. Its public `example_number` and `country_name_for_number` build the
  country-name → code table, so no country library is needed.
- The stdlib `zoneinfo` validates IANA time zones.
- From `contact-facts-ledger`: Claims, tiers, survivorship, bitemporal reads and the forget
  purger for claims.
- From `source-adapters-v1`: `apple_mapping.py`, which already maps `postalAddresses` to
  `address`, and the file importer.
- The `agent-identity-api` attribute index and the `agent-mcp-surface-v1` wire schemas,
  which import the engine read model.

**Not adopted, and why:**
- libpostal needs a C library and about 2 GB of model data. Apple and vCard addresses are
  already structured, so there is nothing to parse in 1.0.
- pycountry adds an LGPL dependency to a package with an undecided licence, for a table that
  phonenumbers already gives us.
- reverse-geocoder needs coordinates, which we do not have; GeoNames needs network access or
  a large download.

**Built here, and why:**
- A small, pure `location.py`. No library turns sourced contact data into an *honest*
  location with a basis, a confidence, conflicts and a "this is only the area code" label.

## Why

The vault stores no location today, although about one card in ten carries a postal address
that the Apple importer never fetches. Close to half of all people have a phone but no
location. An offline phone lookup can give a city or state for some of them and only a
country for the rest, and some people have phones that point to different places. An area code
says where a number was issued, not where its holder lives: numbers are portable and people
move. That makes it weak evidence. The
owner wants this to be a permanent feature, not a one-off backfill script.

## What Changes

- **Two claim fields, kept apart on purpose (owner directive):**
  - `location` holds only `owner` or `source` values: country, region, locality, an optional
    postal code and a time zone, with a `basis` of `owner`, `card_address` or `source_field`
    (vCard `TZ`).
  - `phone_location` holds the per-phone guess: country, region, locality, time zone and the
    raw area label, with basis `phone_prefix`, the phone Claim it came from, a confidence,
    and conflicts listed. It is an `inferred` Claim (the existing tier; there is no new tier).
    It is always computed, even when `location` exists, because it is a fact about the number.
  - A guess never becomes or replaces `location`.
- **Display rule:** show `location` when it is present; otherwise show `phone_location`
  labelled "area code suggests …". Never show it as fact.
- **Importers:** Apple `postalAddresses` (through `apple_mapping.py`) and vCard `ADR`/`TZ`
  become `address` and `location` source Claims.
- **Derivation** runs on ingest and through `ucontacts enrich location`. It is a dry run by
  default and writes only with `--yes`. It is deterministic and idempotent:
  - it re-derives when a phone or the rule version changes, and retires guesses for removed
    phones;
  - when phones disagree, it lowers the confidence and lists both, never picking one silently;
  - a country-only result is allowed and labelled as such;
  - toll-free, premium, shared-cost, UAN, personal and pager numbers yield nothing;
  - VoIP numbers and non-geographic mobile ranges yield a country only.
- **Agents:** `get` and `resolve` results carry both fields with basis and confidence. The
  city index uses only `location` unless the caller opts in with `include_phone_location`.
- **Never pushed:** neither field has an Apple mapping, so `contacts-writeback` cannot write
  either one, even with `--include inferred`.
- **Forget** covers both fields through the claims purger. Logs carry aggregates only.

## Capabilities

### New Capabilities
- `location-enrichment`: the two fields, derivation, the display rule, agent reads, forget
  and no push.

### Modified Capabilities
- `source-ingest`: postal addresses and time zones become source Claims.
- `universal-schema`: `location` and `phone_location` join the closed claim field set.
- `identity-resolution`: the city index uses stated locations only, unless the caller opts in.

## Impact

- New `location.py` (pure) and the `ucontacts enrich location` command.
- Changed: `claims` field CHECK, `apple_mapping.py` keys, `file_contacts.py` ADR/TZ, the
  ingest hook in `engine.py`, and `local_heuristics.py` (its lookup is extracted into a shared
  pure function).
- Depends on `contact-facts-ledger` and `source-adapters-v1`.
- No new dependency and no network access.

## Out of scope

Network geocoding, coordinates, travel history, calendar or meeting locations (no calendar
source in this package), email ccTLD guesses (gTLDs and vanity ccTLDs such as `.io` make them
noise), and address normalisation beyond the given components.
