# Tasks

## 1. Folding
- [ ] 1.1 Replace `unidecode` with `anyascii` in `pyproject.toml`, `uv.lock`, `name_utils` and `matching`
- [ ] 1.2 Test: no module imports `unidecode`; the wheel metadata does not list it
- [ ] 1.3 Regression check on synthetic Greek, Cyrillic, Arabic and unspaced CJK fixtures: `anyascii` folded-key recall within 0.02 of `unidecode` (throwaway test environment only)

## 2. Name keys
- [ ] 2.1 `native_key`, `ordered_key`, `reversed_ordered_key`, `folded_keys` (≤ 3), `mononym_key`, `surname_tokens` in `name_utils`
- [ ] 2.2 Compound surnames in `parse_name` (every non-suffix token after the given name)
- [ ] 2.3 Short non-Latin names kept by `clean_display_name`; Latin `≤ 2` rejection unchanged

## 3. Scorer `fs-2026.12-3`
- [ ] 3.1 Ordered-token exact comparison; reversed-only match never `exact_full_name`
- [ ] 3.2 `compound_surname_partial` level weighted as `typo_one_component`
- [ ] 3.3 Folded-only agreement capped at spelling-variant level
- [ ] 3.4 Read `is_linkable_key` and `key_status` from `linkable-keys-and-holder-rule`: unheld, shared or non-linkable values score `shared_identifier` weight `0` and are not blocking keys; handles agree only on comparable `link_key`
- [ ] 3.5 `MODEL_VERSION = "fs-2026.12-3"`; pending candidates re-scored through `rescore_merge_candidates`

## 4. Tests (synthetic only; 100% line and branch coverage of new and changed modules)
- [ ] 4.1 Each key function on Latin, family-first, Greek, Cyrillic, Arabic, CJK and Hangul inputs; determinism
- [ ] 4.2 `María García López` vs `María García`: surname kept, `compound_surname_partial`
- [ ] 4.3 Two-character CJK name kept; two-letter Latin name rejected
- [ ] 4.4 Holder-rule reads: unheld family phone neutral, shared value neutral, handles with different issuers do not agree, linkable held value still agrees
- [ ] 4.5 Scorer symmetry and purity under `fs-2026.12-3`; re-score of a legacy candidate

## 5. Docs
- [ ] 5.1 README Matching section: folding, name keys, compound surnames, model version
- [ ] 5.2 AGENTS.md: dependency note (`anyascii`, no `unidecode`)
- [ ] 5.3 `openspec validate --all --strict`
