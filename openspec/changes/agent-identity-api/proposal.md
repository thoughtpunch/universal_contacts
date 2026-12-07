# Proposal: Agent Identity API (`agent-identity-api`)

## Prior Art

### Reused
- **`matching.score_pair`, `MatchModel`, `FrequencyTables`, `reaches_review`** — the one
  Fellegi–Sunter scorer. Every answer below is a scorer posterior; nothing new is scored.
- **`resolution._block_keys`, `_kept_members`, `_evidence_from_rows`, `queue_scored_pair`** —
  the review queue's blocking and evidence shapes, so `resolve` and the queue cannot disagree
  about which pairs exist.
- **`review.owner_explanation`** — the owner-language `reasons_for` / `reasons_against`.
- **`same_person.preview_merge` / `confirm_candidate_merge`** — the state-bound token and
  write-lock recheck; review tokens extend them instead of adding a second mechanism.
- **`storage.lookup_identifier`, `find_live_people_by_lookup_identifier`,
  `person_pair_blocked`, `pair_veto_reasons`, `get_forgotten_ids`** — hard links, vetoes and
  forget suppression as they work today.
- **`correction_idempotency_keys`** — retry-safe `observe`.
- **Ideas, not code:** Senzing's `why`/`how`, match key (`+EMAIL+NAME-PHONE`), search by
  attributes, virtual records, and generic-value demotion
  ([entity-resolution notes](../../../docs/research/2026-12-07-entity-resolution-and-standards.md) §0 items 1–5, §1.1, §1.9);
  msgvault (kenn-io/msgvault, 2,237★, MIT, verified with `gh api` on 2026-12-07): review
  tokens bound to an evidence snapshot, `if_exists: return`, `matched_existing` / `created` /
  ambiguous-with-candidates, "names alone never combine people"
  ([msgvault notes](../../../docs/research/2026-12-07-msgvault-hermes-openclaw.md) §1.5);
  Neo4j Labs' three-band abstaining resolver ([agent-memory notes](../../../docs/research/2026-12-07-agent-memory-systems.md) §17).

### Built, and why
- **`identity_api.py`** with `resolve`, `compare`, `observe`, `how`, `why`. No open project
  combines a hard-identifier tier, an explainable posterior that abstains, vetoes, and forget
  that looks like "unknown". Senzing has the verbs but is proprietary with a 500-record cap.
- **Shared-identifier demotion.** The store has no notion of a value held by many people;
  only a two-card quarantine (`_resolve_blocked_hard`).
- **Review tokens over evidence**, because today's `confirmation_token` binds the two people
  but not the candidate's score, model version or evidence, and `reject_merge` takes none.

## Why

ROADMAP questions 1 and 2 — "Is this this person?" and "Are these two the same person? How
confident?" — have no engine verb. `resolve_reference` returns one person or raises; it
never says how sure it is. `lookup_person` returns up to five unexplained names.
`explain_match` explains only pairs already queued. An agent that sees a new handle can
only call `add_contact`, which creates a duplicate or nothing. This change gives the
identity-searcher, linker and de-duper roles one engine API that front ends (MCP and CLI,
in `agent-mcp-surface-v1`) wrap without logic of their own.

## What Changes

- **`resolve(query)`**: a reference string or an attribute set → `resolved | ambiguous |
  not_found | insufficient_evidence`, plus up to `limit` ranked candidates, each with a
  person summary, Match level, probability and Explanation. Read-only, deterministic,
  forget-blind. `resolved` only on an identifier or owner basis, or a single `likely_same`
  with every other candidate below `0.20`.
- **`compare(a, b)`**: each side a reference or a virtual attribute set that is never stored
  → level, probability, Explanation, and `next_action`
  (`already_same | propose_merge | vetoed | observe | none`).
- **`observe(source, identifiers, names, context)`**: the agent linker. A valid,
  unambiguous, non-shared hard identifier links (`matched_existing`); otherwise it creates a
  person and queues scored candidates (`created` or `ambiguous`), or writes nothing
  (`insufficient_evidence`). Never merges on soft evidence, never bridges two people, honours
  forget, retry-safe.
- **`how(person)`** and **`why(a, b)`**: how a person was assembled (merges, basis,
  identifiers by source) and why two people are or are not one.
- **Shared-identifier demotion**: a role mailbox, or an email or phone claimed by three or
  more people whose names contradict, stops being a hard identifier and carries no scorer
  weight. Owner can override either way. Model version bumps to `fs-2026.12-3`.
- **Evidence-bound review tokens**: `explain_match` returns `review_token`; accept and reject
  both require it and fail with `stale_review` when anything it covers has changed.
- Every probability is the raw posterior with `calibrated: false` until
  `identity-eval-and-calibration` adopts a calibration map.

## Capabilities

### Modified Capabilities
- `identity-resolution`: adds the five verbs, Match level mapping, the Explanation shape,
  shared-identifier demotion and evidence-bound review tokens.

No new capability. Front-end wrapping is `agent-mcp-surface-v1`.

## Impact

- New `src/universal_contacts/identity_api.py`; edits to `matching.py` (shared values,
  domain-only evidence, version), `resolution.py` (anchor blocking for one record, shared
  values excluded from hard links and blocking), `engine.py` (`reject_merge` token,
  `assert_fact` kinds `identifier_shared` / `identifier_personal`), `same_person.py`,
  `review.py`, `errors.py` (`StaleReviewError`, `InvalidQueryError`, `PersonExistsError`,
  `IdempotencyConflictError`).
- No DDL. Uses `person_id` and redirects from `stable-person-ids` and the agent-claim write
  path from `contact-facts-ledger`; neither is specified here.
- Behaviour change: an identifier that becomes shared stops auto-linking. Existing merges
  made on it are flagged in `how`, never undone automatically.

## Out of scope

MCP tool names, write-family gating and response envelopes (`agent-mcp-surface-v1`);
calibration, thresholds and metrics (`identity-eval-and-calibration`); claims and
survivorship (`contact-facts-ledger`); stable IDs and the change feed (`stable-person-ids`);
any LLM in these verbs.

## Open questions

1. Is three contradicting holders the right demotion threshold, or should two (today's
   quarantine) also demote for scoring?
2. Should `observe` with an owner alias name and only soft identifiers link (owner basis),
   or stay create-and-queue as proposed?
3. Does an agent-confirmed review count as `owner` (ROADMAP open decision 2)? Proposed: no;
   tokens accept only through the `review` family.
