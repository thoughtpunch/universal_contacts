# Proposal: Ask "whose card is this?", not "are these two the same?" (`owner-bridge-review`)

Roadmap row **0c**. Depends on **0b** (close-out, which lands the stricter bridge rule from
`fix/ingest-hardening-review3-full`: a record whose hard identifiers belong to two or more live
people merges nobody). Followed by `person-id-registry` (1a), which takes over record membership.

## Prior Art

**Reused, from this repository:**
- the bridge hold from 0b and `_resolve_blocked_hard` (anchor on the card's own person or a new
  stand-alone person; values held by others stay with them);
- `directory_cards` (with `content_digest`) and `directory_identifiers`: the stored card and its
  identifiers, which give a card revision without re-reading the source;
- `merge.execute_merge` (attach is an ordinary, undoable merge of the card's held person into the
  chosen person), `merge_undo`, `veto_pairs`;
- the review CLI (`review`, `review-queue`), preview tokens from `same_person`, and
  `review.reword` for surface wording.

**Reused as ideas:** Senzing's "why" view (which feature points at which entity); msgvault's review
tokens bound to an evidence snapshot; MDM "record-to-entity" assignment tasks (Reltio potential
matches at record grain rather than entity pairs).

**Built here, and why:** a card-grain review item. The current queue (`merge_candidates`) is
pairwise by person, and `review.cluster_candidates` chains pairs, so a bridging card turns into
"are A and B the same?" questions that the owner can answer only by merging two unrelated people or
vetoing them. No library offers record-grain assignment over our identity store.

## Why

Today the owner saw 11 review pairs of plainly unrelated people. Each came from one address-book
card whose identifiers point at two existing people (a shared household email plus one person's
phone; an assistant's card carrying the boss's email). The pairwise question is misleading:
accepting it merges two different people; rejecting it vetoes a pair that was never the question
and says nothing about the card. On arrival, `_quarantine_disputed_identifiers` also moves the
disputed value off both existing holders onto a stub before anyone has reviewed it. Codex (P1, #3)
and agy (#1) both ask for a record decision bound to the card.

## What Changes

- **One item per card.** When an ingested card's identifiers touch two or more existing people, the
  bridge hold (0b) records one `card_review_items` row for that card instead of queuing person
  pairs. The item lists each identifier on the card and which person currently holds it (or none).
- **No quarantine on arrival.** Existing holders keep their values. The card's copy of a disputed
  value is stored as evidence on the item and does not link. Quarantine stubs created before this
  change stay as they are.
- **Owner actions**, previewed and committed by the owner on the CLI (MCP may list and preview only,
  per the roadmap rule on owner decisions):
  - `attach A` — the card belongs to person A: the card's held person is merged into A through
    `execute_merge` (undoable); values that point to another person stay with that person and stay
    recorded as evidence;
  - `attach B` — the same for B;
  - `separate` — the card is its own person: it stays where the hold put it, the disputed values stay
    evidence, and the card is not raised again for the same revision;
  - `defer` — park it; listed after open items.
- **Bound to the card revision.** The item carries the card's `content_digest` and the holders'
  state; a preview token covers both. A changed card supersedes its item and raises a new one.
- **Rejection scoped to the card.** `separate` records a card-level decision (record key +
  revision). It does not veto person A against person B, and it does not veto any identifier
  globally.
- **Replaces the pair.** No `ambiguous_hard_link` person pair is created any more.
- **Migration.** Existing open `ambiguous_hard_link` pairs are converted: items are recomputed from
  stored directory cards (read-only, no merges); a pair whose two people are both named by one card
  item is closed as `superseded` with reason `card_review`; pairs no card explains stay open with
  neutral wording ("these two share an identifier") and are counted in the migration report.

## Capabilities

### Modified Capabilities
- `identity-resolution`: bridge cards become card review items; the pairwise queuing and the
  arrival-time quarantine for bridge cards are replaced.
- `universal-schema`: `card_review_items`, `card_review_values`, `card_decisions`.

## Impact

- `resolution.py` (`_resolve_blocked_hard` emits items, no arrival quarantine for bridge cards),
  new `card_review.py`, `review.py` / `cli.py` (`review cards`, `card attach|separate|defer`),
  `mcp_server.py` (list/preview only), `storage.py` (three additive tables + migration),
  forget purge for the item values.
- No new dependency.
- `person-id-registry` (1a) later re-points `attach` to its explicit membership operation; this
  change uses `execute_merge` so the decision is undoable today.

## Out of scope

- The identifier holder rule and tenure transfer (`linkable-keys-and-holder-rule`, 3b).
- Bulk auto-resolution of items; an LLM may not decide them.
