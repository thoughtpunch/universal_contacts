# Tasks

## 1. Scorer
- [x] 1.1 `matching.py`: frozen versioned model, evidence records, frequency tables, `score_pair`
- [x] 1.2 One level per family; derived names add only what their origin has not already counted
- [x] 1.3 Term-frequency adjustment from local counts shrunk toward the bundled reference
- [x] 1.4 Given name alone counts only inside a small shared mail domain
- [x] 1.5 Kinship / generation / honorific titles kept as their own evidence family
- [x] 1.6 `name_frequency.given_name_frequency` / `surname_frequency`

## 2. Decision wiring
- [x] 2.1 Name-only path creates a person; no attach, no merge
- [x] 2.2 Soft-key path creates a person and queues scored candidates; an exact replay resolves
- [x] 2.3 Adjudication drain merges only on a hard identifier link
- [x] 2.4 Hard-link ambiguity uses `names_contradict`, not a similarity score
- [x] 2.5 One producer for ingest, bulk and activation; LLM proposals gated by the same scorer
- [x] 2.6 "This looks like you" flag; review order puts it first
- [x] 2.7 `rescore_pending_candidates`, `PeopleEngine.rescore_merge_candidates`, CLI `rescore-candidates`

## 3. Tests
- [x] 3.1 Worked-example arithmetic, determinism, symmetry, monotonicity, no double counting
- [x] 3.2 Field-evidence shapes through a real in-memory engine
- [x] 3.3 Each former soft write path yields a candidate, not a merge
- [x] 3.4 Rescore dry run vs apply; vetoed pair never queued
- [x] 3.5 Existing tests that asserted soft auto-merge updated to the new contract

## 4. Docs
- [x] 4.1 README matching section and CLI row; AGENTS.md layout line

## 5. Review hardening (findings 20, 21, 22, 23, 27, 29)
- [x] 5.1 A name parsed from a mailbox or number both records hold adds nothing beyond it (20)
- [x] 5.2 Small context decided from mail domains alone: stronger agreement never scores lower (21)
- [x] 5.3 Precise blocking keys, corroborated members kept first in a cut block, one frequency snapshot per batch (22)
- [x] 5.4 Public mailbox registry bundled as data plus the many-surnames rule; owner rule needs the owner's name and a non-public owner domain (23)
- [x] 5.5 Whole-result symmetry including ties (27)
- [x] 5.6 Removed `scoring.py`, `soft_merge_threshold` and the unwritten `soft_match_log` paths; the table stays (29)
- [x] 5.7 Owner decision: every exact full-name pair reaches review, ranked by rarity
- [x] 5.8 Relatives with resembling given names and non-given shared words no longer survive scoring or rescoring
