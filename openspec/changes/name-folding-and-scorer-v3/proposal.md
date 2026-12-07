# Proposal: Name folding and scorer v3 (`name-folding-and-scorer-v3`)

Roadmap row **7a**. Depends on `linkable-keys-and-holder-rule` (3b) only.

## Prior Art

### Reused
- **`matching.score_pair`**, `parse_name`, `normalize_name_for_scoring`, `reaches_review`,
  `names_contradict` and `schemas/name_utils.clean_display_name`: the one scorer and the one
  name pipeline, extended rather than replaced.
- **`nameparser`** (LGPL-2.1, imported unmodified; its licence exception is recorded by
  `agent-packaging`), **`nicknames`**, Double Metaphone and Jaro–Winkler as today.
- **`anyascii`** (anyascii/anyascii, 429★, ISC, pushed 2026-06; `gh api` 2026-12-07): a
  table-based, dependency-free transliterator that replaces the current `unidecode`
  (avian2/unidecode, 609★, **GPL-2.0**, incompatible with the proprietary licence).
- **`linkable-keys-and-holder-rule`**: `is_linkable_key`, `link_key` comparability and
  `key_status`, read by the scorer, never redefined.

### Considered, not adopted
- **ICU transforms** (unicode-org/icu, 3,657★, Unicode licence): the Python binding needs a
  system ICU library, which breaks the one-command wheel install.
- **Splink** name comparators: measured slower with no accuracy gain (ROADMAP "Not adopted").

### Built, and why
No library gives native-script, written-order and folded keys from one pass, keeps compound
surnames whole, or knows which shared values the holder rule leaves unheld. These are small
functions on top of the reused pipeline.

## Why

`agent-identity-api` (7b) needs name keys that survive family-first order, non-Latin scripts and
compound surnames, and a scorer that reads the holder rule. Today `parse_name` transliterates
with GPL `unidecode` before `nameparser`, so `María García López` loses half her surname, a
family-first name loses its order, a two-character CJK name is dropped by
`clean_display_name`, and a value the holder rule leaves unheld still scores as agreement.
Splitting this from 7b lets the licence fix and the scorer model change land, and be measured,
on their own.

## What Changes

- **`anyascii` replaces `unidecode`** in `pyproject.toml`, `name_utils` and `matching`
  (MODIFIED baseline requirement "Deterministic name normalization and phonetic blocking").
  No module imports `unidecode`.
- **Pure name-key functions** in `name_utils`: `native_key`, `ordered_key`,
  `reversed_ordered_key` (two-token names only), `folded_keys` (at most three), `mononym_key`.
  `agent-identity-api` builds its derived index from them; this change stores nothing.
- **Compound surnames**: every non-suffix token after the given name is the surname; each token
  is also a surname key.
- **Short non-Latin names** kept by `clean_display_name`.
- **Scorer model `fs-2026.12-3`**: ordered-token exact comparison, a new
  `compound_surname_partial` level, a folded-only cap at the spelling-variant level, and two
  holder-rule reads: an unheld or non-linkable value scores a neutral `shared_identifier` line
  with weight `0`, and handles agree only when their link keys are comparable.
- **Regression check**: retrieval recall with `anyascii` vs `unidecode` on Greek, Cyrillic,
  Arabic and unspaced CJK fixtures; a drop of more than 0.02 blocks the change.

## Capabilities

### Modified Capabilities
- `identity-resolution`: baseline name normalization requirement modified; multilingual name
  handling and scorer v3 added.

## Impact

- `pyproject.toml` (`anyascii` in, `unidecode` out), `schemas/name_utils.py`, `matching.py`
  (`MODEL_VERSION = "fs-2026.12-3"`), `uv.lock`.
- Pending candidates without the new model version are re-scored by the existing
  `rescore_merge_candidates` path; no table changes.
- Behaviour: some pairs that agreed only on an unheld value drop out of review; compound and
  reversed names score as the same name more often.

## Out of scope

Retrieval indexes, match levels, `LIKELY_SAME_THRESHOLD` and the resolve verbs
(`agent-identity-api`); calibration (`identity-eval-and-calibration`); the holder rule itself
(`linkable-keys-and-holder-rule`); the dependency licence audit (`agent-packaging`).

## Open questions

1. Should a three-token Latin name also get a reversed key, or only two-token names (proposed:
   two-token only, to keep the false-candidate rate down)?

## Review history (condensed)

Split out of `agent-identity-api` on 2026-12-07 after the Codex and agy order review (agy:
"the identity API change mixes the GPL `unidecode`→`anyascii` swap, scorer v3, derived indexes and five new API
verbs"; agy: "it ADDS 'no module imports unidecode' without MODIFYING the baseline
normalization requirement"). Earlier rounds on `agent-identity-api` (Codex 15, agy 12) chose
the transform by measurement and added compound surnames, reversed order and short non-Latin
names; those decisions move here unchanged.
