# Proposal: Agent Identity API (`agent-identity-api`)

## Prior Art

### Reused
- **`matching.score_pair`** and its model, `reaches_review`, `names_contradict` — the one
  scorer and review rule.
- **`resolution._block_keys`, `_kept_members`, `queue_scored_pair`, `_resolve_blocked_hard`,
  `_queue_name_stub_candidates`** — blocking, queueing, quarantine and stub review.
- **`find_person`, `resolve_reference`, `search` (`persons_fts` + name variants),
  `storage.find_live_people_by_lookup_identifier`** — today's lookups become recall paths.
- **`review.owner_explanation`, `same_person.preview_merge`** — reasons and the merge state a
  token binds.
- **Sibling verbs**: `resolve_person_id` (`stable-person-ids`); `update_contact`,
  `promote_claim`, claim authority (`contact-facts-ledger`); the authorization matrix,
  idempotency receipts and erasure (`vault-security`); `ucontacts decide`
  (`agent-mcp-surface-v1`).
- **Ideas**: Senzing `why`/`how`, match keys, search by attributes, virtual records, generic
  values ([ER notes](../../../docs/research/2026-12-07-entity-resolution-and-standards.md) §0
  items 1–5, §1.1); msgvault (kenn-io/msgvault, 2,237★, MIT) evidence-bound review tokens and
  retry-safe intake ([msgvault notes](../../../docs/research/2026-12-07-msgvault-hermes-openclaw.md) §1.5).
- **Transliteration candidates**, measured before choosing (task 1.6): ICU transforms
  (unicode-org/icu, 3,657★, Unicode licence), `anyascii` (429★, ISC) and the current
  `unidecode` (609★, GPL-2.0). Stars and licences from `gh api`, 2026-12-07.

### Built, and why
`identity_api.py` (`resolve`, `compare`, `observe`, `how`, `why`) with a retrieval layer for
partial and multilingual descriptions, contested/shared/issuer-scoped identifiers, and signed
review tokens. Senzing has the verbs but is proprietary with a 500-record cap; no open project
combines hard-key linking, an abstaining explained probability, vetoes, agent-claim authority
and forget that looks unknown.

## Why

ROADMAP questions 1 and 2 have no engine verb. `resolve_reference` returns one person or
raises, never how sure; `lookup_person` returns five unexplained names; `explain_match`
explains only queued pairs. "Bob from Acme", a mononym or a family-first name finds nothing
reliable. And an agent that sees a new handle can only call `add_contact`, which gives agent
evidence linking authority. This change gives the identity-searcher, linker and de-duper roles
one engine API that `agent-mcp-surface-v1` and the CLI wrap.

## What Changes

- **Retrieval separate from judgment**: linkable keys; native-script, written-order, folded,
  mononym and alias name keys; name-plus-organisation/domain/city keys; FTS as recall; the
  queue's blocking keys. Each candidate carries `matched_fields`.
- **`resolve(query)`** (reference or attribute set) → `resolved | ambiguous | not_found |
  insufficient_evidence`, with candidates on every status and `needed_to_disambiguate`.
  `resolved` needs one `same`, or a calibrated `likely_same` with no review-eligible
  runner-up, decided over all candidates before `limit`.
- **Match levels** follow the ROADMAP precedence: veto or contested key first; an alias binds
  only an exact owner-bound reference; `0.95` is a new agent threshold; `review_eligible`
  keeps queue and levels consistent.
- **`compare(a, b)`** with virtual records and `next_action`.
- **`observe`** locates only through linkable keys and stores every value as an `agent` claim
  without linking authority; bridges are `held`; unmatched evidence is not minted by default.
- **`how` / `why`**.
- **Contested, shared and issuer-scoped identifiers**: a second contradicting claimant
  contests at once; sequential ownership is not sharing; role mailboxes and three or more
  concurrent holders are neutral; handles compare within one issuer.
- **Review tokens** are signed, expiring previews; the owner commits with `ucontacts decide`.
- Corrects the canonical opaque-stub scenario to review-only, and the bridge rule in the
  hard-identifier requirement.

## Capabilities

### Modified Capabilities
- `identity-resolution`.

## Impact

- New `identity_api.py`; edits to `matching.py` (`LIKELY_SAME_THRESHOLD`, ordered-token
  comparison, shared values, issuer scope, `fs-2026.12-3`), `resolution.py`
  (`block_candidates`, retrieval keys, contested holds), `engine.py` (token on `reject_merge`,
  `assert_fact` kinds), `same_person.py`, `review.py`, `errors.py` (`InvalidQueryError`,
  `StaleReviewError`, `ReviewTokenInvalidError`, `ReviewTokenExpiredError`).
- Retrieval keys live in derived tables rebuilt with the projection (no change to source
  tables). Depends on `stable-person-ids`, `contact-facts-ledger`, `vault-security`.
- Behaviour: more records are held for review; agent evidence no longer links.

## Out of scope

MCP tool shapes (`agent-mcp-surface-v1`); calibration and gates
(`identity-eval-and-calibration`); claims, promotion and erasure mechanics (siblings); LLMs.

## Open questions

1. Is the `<name> from|at <org>` pattern enough, or should agents always send attribute sets?
2. Is three concurrent contradicting holders the right sharing threshold?
3. Should `observe` default to `if_unmatched="create"` for trusted agent sources?
