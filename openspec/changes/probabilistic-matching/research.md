# Person and contact matching research

## Prior art

**Fellegi–Sunter is the best fit for Universal Contacts.** For each comparison outcome, estimate how often it occurs among true matches (`m`) and among different people (`u`). The evidence weight is `log₂(m/u)`. Add the weights for independent evidence groups to the prior log odds, then convert the result to a probability. An agreement can be strong or weak depending on how often it happens by chance. Disagreements can subtract weight. [Fellegi and Sunter’s original paper](https://nhis.ipums.org/nhis/resources/Fellegi69.pdf) · [Splink’s model guide](https://moj-analytical-services.github.io/splink/topic_guides/theory/fellegi_sunter.html)

**Term frequency** refines the chance-agreement estimate. An independently observed full name with an uncommon surname provides more evidence than a common full name. A small employer’s email domain can contribute more than a large employer’s domain. A public mailbox provider supplies effectively zero employer evidence. Use local frequencies with smoothing so a value seen once cannot dominate the score. [Winkler’s frequency-based linkage paper](https://www.irs.gov/pub/irs-soi/1988-1989preprintar34.pdf) · [Splink’s term-frequency guide](https://moj-analytical-services.github.io/splink/topic_guides/comparisons/term-frequency.html)

| Project | Stars | Licence | Last push | Fit |
|---|---:|---|---|---|
| Splink | ~2.6k | MIT | Dec 2026† | Closest match. Fellegi–Sunter, random-pair `u`, EM, term frequency, SQL blocking and per-pair explanations. DuckDB is the best-supported local backend. SQLite has narrower coverage and minimal upstream support. [GitHub](https://github.com/moj-analytical-services/splink) · [Backend guide](https://moj-analytical-services.github.io/splink/topic_guides/splink_fundamentals/backends/backends.html) |
| dedupe | 4,534 | MIT | 2025-07-29 | Python active learning, learned blocking and clustering. Its label-as-you-review workflow is a good precedent once owner decisions accumulate. Training requires representative labeled pairs. [GitHub API](https://api.github.com/repos/dedupeio/dedupe) · [Library docs](https://docs.dedupe.io/en/latest/API-documentation.html) |
| Python Record Linkage Toolkit | ~1.1k | BSD-3-Clause | Feb 2024† | Modular blocking, comparisons and unsupervised Fellegi–Sunter-style ECM. Useful comparison baseline. The pandas/scikit-learn workflow adds weight to a SQLite ingest path, and upstream activity is low. [GitHub](https://github.com/J535D165/recordlinkage) · [Classifiers](https://recordlinkage.readthedocs.io/en/latest/ref-classifiers.html) |
| Zingg | ~1.3k | AGPL-3.0 | Dec 2026† | Spark-based ML linkage with a labeling workflow. Its runtime and copyleft licence make it a poor fit for the embedded laptop scorer. [GitHub](https://github.com/zinggAI/zingg) |
| fastLink | 296 | GPL ≥3 | Feb 2026† | Independent Fellegi–Sunter and EM implementation with missing-data support. Useful methodological cross-check, with an R runtime and copyleft licence. [GitHub](https://github.com/kosukeimai/fastLink) · [CRAN](https://cran.r-project.org/web/packages/fastLink/index.html) |
| OpenRefine | 12,161 | BSD-3-Clause | 2026-12-05 | Well-supported reference for generating and reviewing string clusters. Its fingerprint and edit-distance clustering can help inspect candidate quality. [GitHub API](https://api.github.com/repos/OpenRefine/OpenRefine) · [Clustering guide](https://openrefine.org/docs/technical-reference/clustering-in-depth) |
| RapidFuzz | ~4.2k | MIT | Dec 2026† | Already installed. Reuse Jaro–Winkler for given-name and surname typos, Damerau–Levenshtein for transpositions, and token sorting where a source has unreliable name order. [GitHub](https://github.com/rapidfuzz/RapidFuzz) · [Jaro–Winkler docs](https://rapidfuzz.github.io/RapidFuzz/Usage/distance/JaroWinkler.html) |
| nicknames | 330 | Apache-2.0 | Oct 2026† | Already installed. Reuse the maintained English nickname relationships as a weaker comparison level. Use owner-asserted aliases for person-specific and multilingual cases. [GitHub](https://github.com/carltonnorthern/nicknames) · [PyPI](https://pypi.org/project/nicknames/) |
| Jellyfish | ~2.2k | MIT | Oct 2026† | Maintained alternative for Soundex, Metaphone, NYSIIS and Jaro–Winkler. The checkout already has Double Metaphone and Soundex for candidate generation. [GitHub](https://github.com/jamesturk/jellyfish) · [Algorithms](https://jamesturk.github.io/jellyfish/) |

`gh api` could not connect from the sandbox, and the escalation request failed. Public GitHub API responses independently verified the two exact rows. For † rows, GitHub pages confirmed stars and licences, with CRAN supplying the fastLink licence. The last-push months come from the checkout’s December 6 API snapshot. [README.md:171](README.md:171)

## Current state

Reviewed `main` at `10bf899`. Four synthetic in-memory probes confirmed name-only attachment, first-name-plus-org attachment, a three-person soft-key merge and a first-name-plus-shared-sphere review merge. The checkout remained clean.

| Area | What the code does today |
|---|---|
| Soft score | `0.40` for any soft-key overlap, up to `0.45` for RapidFuzz token similarity, and `0.15` for any shared organization token. Both resolver calls pass `org=None`. A second soft key adds nothing, disagreements have no explicit penalties, and `0.85` is a heuristic threshold. [scoring.py:35](src/universal_contacts/scoring.py:35) · [resolution.py:571](src/universal_contacts/resolution.py:571) · [resolution.py:679](src/universal_contacts/resolution.py:679) · [engine.py:123](src/universal_contacts/engine.py:123) |
| Name score | Name similarity times rarity is already Fellegi–Sunter-like in one respect: rarer names rank higher. Rarity comes from a product of U.S. Census surname and SSA given-name frequencies, then a linear cap. Similarity uses a phonetic floor of `0.90` and the incoming name’s rarity, so the score can be asymmetric. There is no estimated `m`, pair-population `u`, match prior, or calibration. The documented false-merge percentage has no support in this computation. [scoring.py:112](src/universal_contacts/scoring.py:112) · [name_frequency.py:9](src/universal_contacts/name_frequency.py:9) · [name_frequency.py:53](src/universal_contacts/name_frequency.py:53) |
| Name evidence and blocking | Parsing strips accents, keeps first and last, and replaces ambiguous nicknames with the alphabetically first canonical spelling. The ingest blocker unions a surname substring lookup with a primary phonetic scan over an unordered `LIMIT 5000`. A separate bulk pass groups exact normalized full names for review. Email-derived and LLM labels carry provenance, while the scorer takes the preferred name as a string. [name_normalization.py:43](src/universal_contacts/name_normalization.py:43) · [schemas/phonetic.py:61](src/universal_contacts/schemas/phonetic.py:61) · [resolution.py:435](src/universal_contacts/resolution.py:435) · [resolution.py:749](src/universal_contacts/resolution.py:749) · [name_extraction.py:152](src/universal_contacts/name_extraction.py:152) · [name_batch.py:1](src/universal_contacts/name_batch.py:1) |
| Identifier and enrichment evidence | Ingest normalizes identifiers and resolves them as of the observation time. Plain email applies Gmail alias folding and other email-family types trim and lowercase. Phone enrichment’s `confidence` aggregates provider judgments about one number and emits a typed label alongside that same number. A phone-derived label or location can therefore have the same origin as the phone agreement. [normalization.py:20](src/universal_contacts/normalization.py:20) · [normalization.py:57](src/universal_contacts/normalization.py:57) · [storage.py:1796](src/universal_contacts/storage.py:1796) · [enrichment.py:286](src/universal_contacts/enrichment.py:286) · [enrichment.py:358](src/universal_contacts/enrichment.py:358) |

**Paths where weak evidence can change canonical membership**

1. **Name-only ingest attachment.** With no hard or soft lookup hit and no hard key carried on the incoming signal, a rare multi-token name at `≥0.92` and an expected population count `≤500` can attach incoming identifiers and write a `name_only` merge event. A mononym fails this path’s eligibility check. The phonetic floor by itself tops out at `0.90`, but phonetic blocking can find a candidate whose token score crosses `0.92`. The activation and bulk collision producers themselves queue for review. [resolution.py:736](src/universal_contacts/resolution.py:736) · [resolution.py:774](src/universal_contacts/resolution.py:774) · [resolution.py:1244](src/universal_contacts/resolution.py:1244) · [resolution.py:1595](src/universal_contacts/resolution.py:1595)
2. **One soft-key hit.** At the default `0.85`, a shared org and identical first-name-only labels attach the signal, even with distinct incoming and existing emails. Two empty scoring strings also give full token similarity. In the review band, a repeat that matches a pending candidate can return the existing canonical after appending evidence. [scoring.py:63](src/universal_contacts/scoring.py:63) · [resolution.py:561](src/universal_contacts/resolution.py:561) · [resolution.py:599](src/universal_contacts/resolution.py:599)
3. **Multiple soft-key hits.** The resolver compares the first two surviving canonicals’ names, gives them soft-key credit based on the incoming signal, and can merge every survivor. The first two need not share a key with each other. Below the auto-merge threshold it still attaches the incoming signal to the first survivor, including below the review floor. This path filters incoming Apple-contact vetoes and lacks a pairwise canonical veto check before the merge. [resolution.py:661](src/universal_contacts/resolution.py:661) · [merge.py:98](src/universal_contacts/merge.py:98)
4. **Review drain.** A queued name, phonetic or LLM-proposed pair can be accepted on a shared non-null relationship sphere and the relationship gate. Shared sphere counts as corroboration even with no LLM and no shared identifier. The first-name-only guard blocks cross-sphere pairs, so a queued first-name-only pair in the same sphere can merge. `accept_merge()` enforces both veto forms at write time. [resolution.py:126](src/universal_contacts/resolution.py:126) · [resolution.py:198](src/universal_contacts/resolution.py:198) · [llm_suggestion.py:35](src/universal_contacts/llm_suggestion.py:35) · [merge.py:293](src/universal_contacts/merge.py:293)
5. **Soft evidence inside a hard-link decision.** For two distinct cards sharing a hard key, a name score below `0.60` can block the merge. A phonetic score lift or equal first-name-only labels can clear that safeguard. Public email lookup fails closed on multiple holders, while ingest can collect multiple hard hits and merge them when the card and veto checks pass. [resolution.py:819](src/universal_contacts/resolution.py:819) · [resolution.py:991](src/universal_contacts/resolution.py:991) · [resolution.py:1142](src/universal_contacts/resolution.py:1142) · [resolution.py:1176](src/universal_contacts/resolution.py:1176) · [storage.py:1811](src/universal_contacts/storage.py:1811)
6. **Owner self-stamp consolidation.** The owner projector can fold a second canonical into the owner based on high source trust or absence of an independent hard key, including a soft-only `owner_self` record. That branch repoints identifiers directly and lacks the pair veto check used by review acceptance. An explicit owner assertion is a distinct source of authority and should remain auditable. [engine.py:719](src/universal_contacts/engine.py:719) · [schemas/evidence.py:67](src/universal_contacts/schemas/evidence.py:67)

## Recommendation

**Implement a small Fellegi–Sunter scorer around the existing SQLite resolver. Use Splink on synthetic fixtures as the reference implementation and keep it out of runtime dependencies.** This revises the README’s suggestion to embed Splink on DuckDB. Splink already solves batch estimation and gives us a reference for match weights and explanations. Universal Contacts still has to own the source-trust policy, temporal ownership, vetoes, ingest attachment rules and merge provenance. Reuse RapidFuzz, the nickname data, phonetic keys, normalizers, storage and review queue. Build only the contact-specific comparison levels, weight evaluation and decision wiring. [README.md:256](README.md:256) · [Splink prediction guide](https://moj-analytical-services.github.io/splink/demos/tutorials/05_Predicting_results.html)

| Decision | Proposed rule |
|---|---|
| **Auto-attach or auto-merge** | Require an exact, valid, unambiguous hard identifier from an eligible source. Use the same normalizer at ingest and lookup. Require source-appropriate email or phone ownership evidence and namespace provider account IDs. A contested, shared, historical, or multi-claim key fails closed for person merge. Preserve attribution-only lookup for historical tenure. Vetoes and explicit distinct-person facts take precedence. |
| **Review** | Queue eligible soft pairs at `0.20 ≤ p ≤ 1.00`. This is a provisional operating threshold. Hard-key ownership conflicts can go to review as explicit policy exceptions. Owner confirmation authorizes a merge. Give LLM proposals the same deterministic evidence checks and keep model confidence out of the likelihood calculation. |
| **Discard candidate** | Below `0.20`, keep the source observation and leave canonical membership alone. A first name or phonetic key alone never earns review. An owner veto blocks both re-proposal and automatic merge. |

The current `MERGE_TIER` treats some handles and social URLs as hard, and `RawIdentifier` carries no ownership-verification field. Define eligible sources and scopes from existing provenance before enabling the gate. Vetoes must be checked against both source contacts and canonicals at the write boundary, including all pairs in any proposed consolidation. Preserve explicit owner corrections and the single confirmed owner. [schemas/identity.py:59](src/universal_contacts/schemas/identity.py:59) · [schemas/identity.py:177](src/universal_contacts/schemas/identity.py:177) · [storage.py:2808](src/universal_contacts/storage.py:2808)

## Weight table + worked example

`m = P(level | same person)` and `u = P(level | different people)`. Use one level per evidence family. With prior `π`, compute `L = log₂(π/(1−π)) + Σ log₂(m/u)` and `p = 1/(1+2⁻ᴸ)`. `p` is a model posterior. Use held-out decisions to establish empirical calibration before reporting it as calibrated confidence. The values below are illustrative priors for pairs that did not qualify for hard attachment. Each family’s observed levels sum to one under `m` and under `u`. [Splink model guide](https://moj-analytical-services.github.io/splink/topic_guides/theory/fellegi_sunter.html)

| Evidence family | Comparison level | `m` | `u` | `log₂(m/u)` |
|---|---|---:|---:|---:|
| Name | Exact given + family name, locally rare | .22 | .0001 | +11.10 |
| Name | Exact given + family name, locally common | .28 | .002 | +7.13 |
| Name | Direct nickname relationship and exact surname | .12 | .001 | +6.91 |
| Name | One component exact, other a strong typo match | .12 | .003 | +5.32 |
| Name | First name agrees, surname unavailable | .07 | .070 | 0.00 |
| Name | Surname agrees, observed given names conflict | .02 | .025 | −0.32 |
| Name | Other incompatible observed full names | .17 | .8989 | −2.40 |
| Email / employer | Exact mailbox with insufficient authority for hard attachment | .20 | .002 | +6.64 |
| Email / employer | Different mailboxes, same rare work domain | .12 | .020 | +2.58 |
| Email / employer | Different mailboxes, same common work domain | .10 | .050 | +1.00 |
| Email / employer | Same independently asserted employer, without a comparable shared work domain | .10 | .035 | +1.51 |
| Email / employer | Comparable mailbox or employer observations conflict | .48 | .893 | −0.90 |
| Phone | Same normalized number, insufficient authority for hard attachment | .30 | .010 | +4.91 |
| Phone | Comparable contemporary numbers conflict | .70 | .990 | −0.50 |
| Account | Exact source-scoped handle with insufficient authority for hard attachment | .20 | .020 | +3.32 |
| Account | Comparable handles in the same namespace conflict | .80 | .980 | −0.29 |
| City | Same independently observed city | .62 | .170 | +1.87 |
| City | Comparable contemporary cities conflict | .38 | .830 | −1.13 |
| Any family | Missing, stale, non-comparable or derived from evidence already counted | — | — | 0.00 |

Collapse phone and WhatsApp representations of the same number into one comparison. Use one email/employer level for multiple mailboxes at the same domain and the employer inferred from them. A name parsed from one of those mailboxes contributes no independent name weight. Use the same rule for phone-derived names or geography. Phonetic keys generate candidates and contribute zero score directly. An independently observed city can add weight when an adapter has it.

**Worked example.** Two synthetic cards independently say **Lioren Quillmere**. Their addresses are `lioren@quillworks.example` and `l.quillmere@quillworks.example`. Both independently list **Alderfen** as their city. Assume a rare full name, rare work domain and illustrative all-pair prior `π = .0001`.

| Evidence so far | Posterior | Decision |
|---|---:|---|
| First name only | 0.0001 | Discard candidate |
| Rare full name | 0.180 | Discard candidate |
| Plus shared rare work domain | 0.569 | Review |
| Plus independently observed city | 0.828 | Review |
| Plus a conflict between comparable phone observations | 0.773 | Review |

Owner decision (2026-12): an exact full-name pair is always queued for review, ranked by its posterior. The second row's `0.180` is unchanged; its decision is now "Review (ranked low)".

The fourth row has `L = −13.288 + 11.103 + 2.585 + 1.867 = 2.267`. An eligible exact personal phone would invoke the separate hard-identifier rule. A veto would block the link at any score.

**Fit on the owner’s store locally**

1. **Estimate `u` without labels.** Draw seeded random pairs from the eligible comparison population before name and phonetic blocking, stratified by source pair where volume supports it. Use source observations rather than duplicating the canonical record for each import. Exclude known same-person pairs, use owner rejections as a check, and smooth sparse levels toward pooled rates. For exact rare values, use grouped counts from both sources to estimate chance overlap, with floors and caps. Prefer observed full-name counts over multiplying given-name and surname frequencies.
2. **Start `m` with conservative priors.** Use explicit same-person decisions and reliable exact links as checks, since easy hard matches can bias estimates for residual soft pairs. Once there is enough data, run offline EM with `u` fixed. Use several training blocks and estimate a comparator from runs that did not force it to agree. Keep the scoring prior on the same population as `m` and `u`. The match rate among blocked candidates is higher and needs its own conditional estimates if used as the prior. [Splink estimation guide](https://moj-analytical-services.github.io/splink/demos/tutorials/09_scaling_up_techniques.html) · [Murray on blocking and linkage](https://arxiv.org/abs/1603.07816)
3. **Validate on the review population.** Sample adjudicated pairs across score bands, including below `0.20`, and hold out whole people or source batches. Check reliability, precision and queue size. Freeze a versioned model snapshot and use a monotone calibration adjustment if the held-out data supports it. With too few decisions, expose the output as an estimated probability.

## Migration plan

1. **Close the merge paths first.** Start an OpenSpec change that reconciles the current soft-merge scenarios with invariant 2. Put hard-link authority and veto checks at the membership write boundary. Convert name-only, soft-key and shared-sphere automatic writes to review. Preserve exact source-record replay, historical attribution and explicit owner operations. [Identity-resolution spec:40](openspec/specs/identity-resolution/spec.md:40) · [Identity-resolution spec:65](openspec/specs/identity-resolution/spec.md:65)
2. **Add the scorer in shadow mode.** Reuse indexed identifier lookups and build deterministic in-memory blocks for normalized full names, plausible name variants and phonetic keys. Bound and measure large blocks. At 50,000 people an all-pairs pass would require roughly 1.25 billion comparisons. Compare synthetic score vectors and posterior arithmetic against Splink, then measure candidate recall and review volume.
3. **Cut over queue producers and explanations together.** Route ingest, activation and bulk review through the same scorer. Store model version, prior, comparison levels, weights, suppressed evidence and rule outcomes in existing candidate reasons. Extend the existing MCP `explain_match(candidate_id)` to expose those reasons. Keep historical scores identifiable as legacy and preserve existing merge and split history. [merge.py:229](src/universal_contacts/merge.py:229) · [mcp_server.py:70](src/universal_contacts/mcp_server.py:70) · [engine.py:1270](src/universal_contacts/engine.py:1270)

## Test plan

- **Determinism and symmetry.** Same inputs and frozen model yield identical levels, score, reasons and candidate ordering. Swap pair direction and vary input order. Check incremental ingest against replay and exact lookup against stored normalization.
- **Monotonicity and dependence.** Adding an independent agreeing field never lowers confidence. Comparable contradictions lower it. Repeating a mailbox-domain, phone/WhatsApp, nickname or phone-derived location observation earns no second vote. Null and empty comparisons are neutral.
- **Decision boundaries.** First-name-only and phonetic-only pairs never reach review on their own. A posterior near `1.0` cannot auto-merge a soft pair. Cover the four reproduced cases, unmatched hard identifiers, role or household addresses, recycled numbers, multiple holders, and opaque provider stubs.
- **Owner controls.** Reject, split, and re-ingest in both orders. Exercise a third-record bridge and a stale pending candidate. Verify both veto forms survive, owner corrections win, the confirmed owner survives, and explicit merges append provenance.
- **Calibration and scale.** Check probability arithmetic against Splink on synthetic fixtures. Measure blocking recall, candidate count, time and memory at 3k and 50k. On held-out owner decisions, measure reliability and queue volume at the proposed threshold.

## Open questions for the owner

1. Which adapter observations establish ownership strongly enough for auto-merge? In particular, should the currently hard-tier social handles and profile URLs qualify without provider verification?
2. How many review items per import are manageable, and should a rare exact full name by itself enter review? The illustrative `0.20` threshold keeps the worked name-only pair below the queue.
3. Which sources supply independently observed organization and city, and which languages should nickname and phonetic coverage prioritize?

## Field evidence (owner's store, 2026-12-06, aggregates only)

A read-only analysis of a 2,755-person store found 778 candidate pairs from the review queue and
the duplicate report. No two live people shared a phone, email or social account, so every pair
rested on names:

| Shape | Pairs | Right answer |
|---|---:|---|
| Same full name, different sources | 32 | merge after confirmation |
| Same full name on two address-book cards | 33 | merge after a glance |
| Same name, one side written without a space (name guessed from a mailbox) | 4 | merge |
| Nickname-style given name, same surname | 11 | review; some are two people |
| Given name only on one side | 18 | owner decides |
| Same surname, different given names (relatives), queued at 0.6–0.9 | 245 | not the same; should never queue |
| Identical single-word names | 83 | not enough evidence |
| Weak similarity, junk names | 153 | ignore |

Other observations the design must handle:
- A kinship title plus a nickname ("Uncle <Nick> <Surname>") scored 0.995 against a different person
  with the same nickname and surname. Titles must not be silently dropped, and a title on one side
  only is evidence of a distinct record.
- About a dozen single-address records carried the owner's own name at mail domains the owner's
  record already holds. Owner's-own-domain plus owner's name should surface as "this looks like
  you", ranked first, still owner-confirmed.
- Several of those were classified as `service` rather than `person`.
- 686 live records have an email or phone as their name; 403 have a single-word name. Name evidence
  is unavailable for the first group and weak for the second.
- The owner's intuition, verbatim in spirit: a shared given name inside a small shared context (a
  30-person company's mail domain) is strong evidence; the same given name in a huge context is
  not. That is the term-frequency adjustment applied to (given name × context size).
