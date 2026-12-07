# Design: Name folding and scorer v3

## Context (what the code does today)

- `matching.parse_name` and `normalize_name_for_scoring` transliterate with `unidecode`, then
  parse with `nameparser.HumanName`, keeping first and last name only. A family-first or
  non-Latin name can lose its order and script, and `García López` becomes `López`.
- `clean_display_name` rejects any name of two characters or fewer, which drops valid CJK,
  Hangul and Kana names.
- `matching.score_pair` (model `fs-2026.12-2`) scores any shared identifier value as agreement.
  After `linkable-keys-and-holder-rule` (3b), `key_status` says whether a value is `held`,
  `contested`, `shared` or `unheld` at an instant, and `is_linkable_key` says whether it can
  link at all; the scorer does not read either yet.

## Decisions

### D1. `anyascii` replaces `unidecode`

Every place the package folds text (`parse_name`, `normalize_name_for_scoring`, the new
`folded_keys`) calls `anyascii`. `unidecode` is GPL-2.0 and incompatible with the proprietary
licence; `anyascii` (ISC) is table-based and needs no system library. ICU transforms are not
adopted (system library). A test asserts no module imports `unidecode`, and `pyproject.toml`
and `uv.lock` no longer list it.

Regression check (task 1.3): on committed synthetic Greek, Cyrillic, Arabic and unspaced CJK
fixtures, retrieval recall of folded keys with `anyascii` must be within 0.02 of `unidecode`;
a larger drop blocks the change. The comparison runs once in the change's test suite with
`unidecode` installed only in a throwaway test environment, never as a dependency.

### D2. Name keys are pure functions

`name_utils` gains functions that return keys and store nothing:

| Function | Output |
|---|---|
| `native_key(name)` | NFKC + casefold tokens as written, script preserved |
| `ordered_key(name)` | the same tokens in written order, no given/family reinterpretation |
| `reversed_ordered_key(name)` | the two tokens swapped, for two-token names only; `None` otherwise |
| `folded_keys(name)` | at most three `anyascii` + diacritic-folded keys |
| `mononym_key(name)` | the token for a single-token name; `None` otherwise |

`agent-identity-api` (7b) builds its derived name index from these.

### D3. Compound surnames

The surname is every token after the given name that is not a title or generational suffix, so
`María García López` keeps `García López`. Each surname token is also returned by
`surname_tokens(name)` for retrieval. `nameparser` still identifies titles and suffixes.

### D4. Short names

`clean_display_name` keeps a one- or two-character name when it contains a CJK, Hangul or Kana
letter (Unicode script property); the `≤ 2` rejection stays for Latin text.

### D5. Scorer `fs-2026.12-3`

- **Ordered-token exact**: two names with identical `ordered_key` values score
  `exact_full_name`, whatever given and family parts `nameparser` assigns.
- **Reversed order**: a match only on `reversed_ordered_key` is retrieval evidence for 7b and
  never scores `exact_full_name` by itself.
- **`compound_surname_partial`**: one surname a leading token subset of the other (`García` vs
  `García López`), same given name; weighted as `typo_one_component`.
- **Folded-only cap**: a name agreement found only through `folded_keys` never scores above the
  spelling-variant level.
- **Holder rule reads** (from 3b, at the pair's instant): a value that is not
  `is_linkable_key`, or whose `key_status` is `unheld` or `shared`, scores a neutral
  `shared_identifier` line with weight `0` and is not a blocking key; two handles agree only
  when their issuer-scoped `link_key` values are comparable (same type and issuer). A
  `contested` value is not scored here: 7b's match level reads it as `different`.

`MODEL_VERSION` becomes `fs-2026.12-3`; `rescore_merge_candidates` re-scores pending candidates
as it does for every model change. The scorer stays pure and symmetric.

## Review history (condensed)

| Finding | Response |
|---|---|
| agy order review (bundled subsystems in `agent-identity-api`) | Split: this change holds the licence swap, name keys and scorer v3. |
| agy order review (ADDED "no `unidecode`" without MODIFYING baseline) | Fixed: the spec delta MODIFIES "Deterministic name normalization and phonetic blocking". |
| Codex 15 / agy 12 on `agent-identity-api` (multilingual, licence) | Carried over: D1 transform chosen by measurement; D3–D5. |
| Verify 9 on `agent-identity-api` (holder rules) | Carried over: D5 reads 3b's rule, defines none. |
| agy 24 (drop 100% coverage) | Rejected: 100% line and branch coverage on new and changed modules stays. |

## Risks / Trade-offs

- `anyascii` and `unidecode` differ on some scripts; the regression check bounds the loss.
- Neutral unheld values remove some review candidates that relied on a shared family phone;
  that is the holder rule working as intended.
