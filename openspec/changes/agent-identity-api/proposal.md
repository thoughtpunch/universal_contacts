# Proposal: Agent Identity API (`agent-identity-api`)

Roadmap row **7b**. Depends on `person-id-registry` (1a), `vault-authorization-and-receipts`
(2b), `vault-forget-erasure` (2c), `linkable-keys-and-holder-rule` (3b), `location-enrichment`
(5) and `name-folding-and-scorer-v3` (7a).

## Prior Art

### Reused
- **`matching.score_pair`** (model `fs-2026.12-3` from `name-folding-and-scorer-v3`),
  `reaches_review`, `names_contradict` — the one scorer and review rule.
- **`name_utils` key functions** (`native_key`, `ordered_key`, `reversed_ordered_key`,
  `folded_keys`, `mononym_key`, `surname_tokens`) from `name-folding-and-scorer-v3`.
- **`resolution._block_keys`, `_kept_members`, `queue_scored_pair`,
  `_queue_name_stub_candidates`** — blocking, queueing and stub review.
- **`find_person`, `resolve_reference`, `search` (`persons_fts` + name variants),
  `storage.find_live_people_by_lookup_identifier`** — today's lookups become recall paths.
- **`review.owner_explanation`, `same_person.preview_merge`** — reasons and the merge state a
  token binds.
- **Earlier rows**: `resolve_person_id`, lineage revisions (`person-id-registry`);
  `update_contact`, claim authority (`contact-facts-core`, via 3b); the holder rule, `link_key`
  and `key_status` (`linkable-keys-and-holder-rule`); the stated `location` and derived
  `phone_location` read model (`location-enrichment`); decision tokens, `pending_decisions`,
  `ucontacts decide <token>`, the error table and `operation_receipts`
  (`vault-authorization-and-receipts`); the purger registry (`vault-forget-erasure`).
- **Ideas**: Senzing `why`/`how`, match keys, search by attributes, virtual records, generic
  values ([ER notes](../../../docs/research/2026-12-07-entity-resolution-and-standards.md) §0
  items 1–5, §1.1); msgvault (kenn-io/msgvault, 2,237★, MIT) evidence-bound review tokens and
  retry-safe intake ([msgvault notes](../../../docs/research/2026-12-07-msgvault-hermes-openclaw.md) §1.5).

### Built, and why
`identity_api.py` (`resolve`, `compare`, `observe`, `how`, `why`), a derived retrieval index for
partial and multilingual descriptions, match levels with `review_eligible`, a review listing
that never hides held cases, and what an identity decision token binds. Senzing has the verbs
but is proprietary with a 500-record cap; no open project combines hard-key linking, an
abstaining explained probability, vetoes, agent-claim authority and forget that looks unknown.

## Why

ROADMAP questions 1 and 2 have no engine verb. `resolve_reference` returns one person or
raises, never how sure; `lookup_person` returns five unexplained names; `explain_match`
explains only queued pairs. "Bob from Acme", a mononym, a family-first name or "Bob in Denver"
finds nothing reliable. And an agent that sees a new handle can only call `add_contact`, which
gives agent evidence linking authority. This change gives the identity-searcher, linker and
de-duper roles one engine API that `agent-mcp-surface-v1` and `cli-json-parity` wrap.

## What Changes

- **Retrieval separate from judgment**: linkable keys; a derived name index (native, ordered,
  reversed, folded, mononym and alias keys from 7a's functions); a derived attribute index
  pairing name tokens with organisation, mail domain and **city from the stated `location`**
  (row 5); FTS as recall; the queue's blocking keys. `phone_location` localities join only
  when the caller passes `include_phone_location`, as matched field `phone_location`, never a
  `CITY` match-key token. Each candidate carries `matched_fields`.
- **Derived index tables** (`identity_name_keys`, `identity_attribute_keys`) get a
  `universal-schema` delta, are rebuilt with the projection, and register a purger in
  `vault-forget-erasure`'s purger registry.
- **`resolve(query)`** (reference or attribute set) → `resolved | ambiguous | not_found |
  insufficient_evidence`, with candidates on every status and `needed_to_disambiguate`.
  `resolved` needs one `same`, or a calibrated `likely_same` with no review-eligible
  runner-up, decided over all candidates before `limit`.
- **Match levels** (owned here) follow the ROADMAP precedence; `LIKELY_SAME_THRESHOLD = 0.95`
  is a new agent threshold; `probability` is `null` unless validated by
  `identity-eval-and-calibration`; `review_eligible` is independent and alone decides queueing.
- **`compare(a, b)`** with virtual records and `next_action`.
- **`observe`** locates only through linkable keys and stores every value as an `agent` claim
  without linking authority; bridges are `held`; unmatched evidence is not minted by default.
- **`how` / `why`**.
- **`review.list_review_items`** returns held and contested items whatever their level.
- **Identity decision tokens**: what the token binds is defined here; the token format, TTL,
  `pending_decisions`, `ucontacts decide <token>` and errors are row 2b's.
- Corrects the canonical opaque-stub scenario.

## Capabilities

### Modified Capabilities
- `identity-resolution`.
- `universal-schema`: the two derived retrieval index tables.

## Impact

- New `identity_api.py`; edits to `matching.py` (`LIKELY_SAME_THRESHOLD`), `resolution.py`
  (`block_candidates`, index rebuild), `storage.py` (derived index tables), `engine.py` (token on
  `reject_merge`, `assert_fact(kind="reference_binding")`), `same_person.py`, `review.py`,
  `errors.py` (`InvalidQueryError`).
- Behaviour: agent evidence no longer links; more records are held for review.

## Out of scope

MCP tool shapes (`agent-mcp-surface-v1`); CLI `--json` parity (`cli-json-parity`); calibration
and gates (`identity-eval-and-calibration`); the scorer model and name keys
(`name-folding-and-scorer-v3`); the holder rule (`linkable-keys-and-holder-rule`); the bridge
hold and its owner review (`0b close-out`, `owner-bridge-review`); location derivation
(`location-enrichment`); msgvault and JSONL adapters (`agent-evidence-adapters`, after this
row); LLMs.

## Open questions

1. Is the `<name> from|at <org>` pattern enough, or should agents always send attribute sets?
2. Should `observe` default to `if_unmatched="create"` for trusted agent sources?

## Review history (condensed)

Three review rounds (Codex 1–4, 12–16, 25; agy 1, 3, 4, 11, 13, 15, 21; verify 9, 10, 12) are
answered in `design.md`. The 2026-12-07 order review (Codex, agy) split the name folding and
scorer work into `name-folding-and-scorer-v3`, moved city retrieval here from
`location-enrichment` reading `location` instead of a nonexistent `city` claim, added the
`universal-schema` delta and purger for the derived index tables, and moved
`ucontacts decide <token>` and `pending_decisions` to `vault-authorization-and-receipts`.
