# Proposal: Probabilistic Matching (`probabilistic-matching`)

## Prior Art

### Reused
- **Fellegi–Sunter record linkage with term-frequency adjustment** — the model itself (match
  weight `log2(m/u)` per comparison level, summed with a prior, with the weight of an agreeing
  value moved by how common that value is). The math is ported from the published method and
  from how Splink (MIT) applies it; no linkage library is added, because the store holds a few
  thousand people in SQLite and the whole scorer is a few hundred lines of pure Python.
- **`rapidfuzz`** (already a dependency) — Jaro–Winkler for spelling variants and surname typos.
- **`nicknames`** (already a dependency) — nickname relationships, used in both directions.
- **`nameparser`, `unidecode`** (already dependencies) — name parsing and diacritic folding.
- **`phonetic.phonetic_key`** — kept as one half of the spelling-variant test only.
- **`name_frequency`** (bundled SSA/Census tables) — the reference frequency the local counts
  are shrunk toward.
- **`normalization`, `schemas.name_utils`** — identifier normalization, opaque-name detection,
  role-mailbox words.
- **free-email-domains** (microlinkhq, MIT, ~35k domains, maintained daily) — the registry
  of public mailbox providers, bundled as data in `data/public_mail_domains.txt`. Nothing
  of the kind is installed or vendored and no dependency is added; a store-derived rule
  (a domain held by more than 50 distinct surnames) covers what any list misses.
- **`merge_candidates`, `veto_pairs`, `merge_veto`** — the review queue and the veto ledgers,
  unchanged. No DDL.
- **`research.md`** in this change — the level table, the worked example, and the list of the
  six soft write paths.

### Built, and why
- **`matching.py`** — the scorer: evidence records in, posterior plus a per-family explanation
  out. Nothing existing combines independent evidence, subtracts for disagreement, or uses the
  store's own name frequencies.
- **One candidate producer** in `resolution.py` (blocking + scoring + veto check) that replaces
  three separate scoring formulas.
- **`rescore-candidates`** — retires candidates the old scorers queued and the new one would
  not.

## Why

The engine merged or attached people on soft evidence in six places, each with its own
formula. A first name, a shared surname, or a name that merely sounds alike could put a pair
in front of the owner, and a similar name plus a shared company URL could merge two people
without asking. The owner's requirement is that matching does not guess: confidence comes
from several independent pieces of evidence, a first name alone is nothing, each further
agreement raises confidence, and how common a name is where it was seen matters.

## What Changes

- Automatic merge or attach happens only on an exact, valid, unambiguous hard identifier.
  Existing hard-identifier behaviour and vetoes are unchanged.
- Soft paths 1–5 from the research stop writing: a name-only match, a soft-key match, a shared
  sphere in the adjudication drain, and the phonetic lift inside hard-link ambiguity no longer
  attach or merge. Path 6 (the owner fold) is owned by another change and is not touched.
- Every candidate producer — ingest, the bulk pass, activation, optional LLM proposals — scores
  through `matching.score_pair` and queues a pair only at posterior `>= 0.20`, with the full
  explanation stored in the candidate's `reasons`.
- A record carrying the confirmed owner's name at a mail domain the owner already holds is
  queued first as "this looks like you". It is never merged automatically.
- `rescore-candidates` re-scores pending legacy candidates; dry run by default.

## Non-Goals

- No schema change, no new dependency, no model call in this path.
- No training of m/u from data: the store has no labelled pairs. The weights are a fixed,
  versioned table.
- City evidence is supported by the scorer but not fed by the engine: the store has no
  independently observed city.
- The owner fold (soft path 6).

## Impact

- `src/universal_contacts/matching.py` (new), `resolution.py`, `llm_suggestion.py`,
  `engine.py`, `storage.py` (review order only), `cli.py`, `name_frequency.py`.
- Behaviour change: several pairs that used to merge silently now appear in the review queue.
  Stores with a long legacy queue should run `rescore-candidates --apply` once.
