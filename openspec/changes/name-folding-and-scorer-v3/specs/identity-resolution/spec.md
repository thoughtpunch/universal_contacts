## MODIFIED Requirements

### Requirement: Deterministic name normalization and phonetic blocking
The engine SHALL normalize human names deterministically for comparison, folding text with `anyascii` and never with `unidecode`, and SHALL treat phonetic similarity as one half of a spelling-variant test that carries no weight of its own.

#### Scenario: Name normalization pipeline
- **WHEN** `normalize_name_for_scoring()` receives a display name
- **THEN** it folds the text with `anyascii` and strips diacritics, parses components via `nameparser.HumanName` retaining the given name and every surname token after it that is not a title or generational suffix (removing titles, middle initials and suffixes), and expands English nicknames to their canonical form via `nicknames.NickNamer` (picking the alphabetically first canonical when the token is not itself canonical)
- **AND** `matching.parse_name()` additionally keeps kinship titles, generational suffixes and honorifics as separate fields so that they can be compared

#### Scenario: Licence-compatible folding
- **WHEN** the package folds a name for comparison or retrieval
- **THEN** it uses `anyascii`, no module imports `unidecode`, and the package metadata does not depend on it

#### Scenario: Phonetic key blocking and auto-merge cap
- **WHEN** `phonetic_key()` computes `(primary, alternate)` using Double Metaphone (falling back to classic Soundex on the first token if Double Metaphone returns empty)
- **THEN** two given names are a spelling variant only when their primary keys are equal AND their Jaro–Winkler similarity is at least `0.83`
- **AND** a phonetic resemblance alone contributes no weight, queues no candidate, and never merges

## ADDED Requirements

### Requirement: Multilingual and compound name keys
The engine SHALL provide pure name-key functions in `name_utils` (`native_key`, `ordered_key`, `reversed_ordered_key`, `folded_keys`, `mononym_key`, `surname_tokens`) that keep native script and written order, keep every surname token of a compound surname, and keep short non-Latin names.

#### Scenario: Native script and written order
- **WHEN** a name is written family-first or in a non-Latin script
- **THEN** `native_key` and `ordered_key` return its NFKC-casefolded tokens as written, without reinterpreting given and family parts

#### Scenario: Bounded folding
- **WHEN** a name is written in a non-Latin script
- **THEN** `folded_keys` returns at most three keys from `anyascii`

#### Scenario: Compound surname
- **WHEN** a record says `María García López`
- **THEN** its surname is `García López` and `surname_tokens` returns both `garcía` and `lópez`

#### Scenario: Reversed key only for two tokens
- **WHEN** a name has exactly two tokens
- **THEN** `reversed_ordered_key` returns them swapped, and for any other token count it returns `None`

#### Scenario: Short non-Latin names
- **WHEN** a display name is one or two characters long and contains a CJK, Hangul or Kana letter
- **THEN** `clean_display_name` keeps it, while a one- or two-letter Latin name is still rejected

### Requirement: Scorer model fs-2026.12-3
The scorer SHALL ship as model `fs-2026.12-3`, comparing ordered native tokens, scoring compound-surname subsets as a partial agreement, capping folded-only agreement, and reading the identifier holder rule of `linkable-keys-and-holder-rule` without redefining it.

#### Scenario: Ordered tokens are an exact name
- **WHEN** two names have identical `ordered_key` values
- **THEN** the name line is `exact_full_name` whatever given and family parts the name parser assigns
- **AND** a match only on `reversed_ordered_key` does not score `exact_full_name`

#### Scenario: Compound surname partial
- **WHEN** one record says `María García López` and another `María García`
- **THEN** the name line is `compound_surname_partial`, weighted as `typo_one_component`

#### Scenario: Folded-only agreement is capped
- **WHEN** two names agree only through `folded_keys`
- **THEN** the name line is at most the spelling-variant level

#### Scenario: Unheld and non-linkable values are neutral
- **WHEN** two records share a value that is not linkable under `is_linkable_key`, or whose `key_status` at the pair's instant is `unheld` or `shared`
- **THEN** the scorer's line for it is `shared_identifier` with weight `0`, and the value is not a blocking key

#### Scenario: Handles agree only when comparable
- **WHEN** two handles have the same type and value but their issuer-scoped link keys are not comparable (different issuers, or a tenant-scoped key without an issuer)
- **THEN** they do not agree in the scorer

#### Scenario: Re-score on model change
- **WHEN** `rescore_merge_candidates(apply=True)` runs after the model change
- **THEN** every pending candidate without `fs-2026.12-3` is re-scored under the existing re-score rules
