# Proposal: Linkable keys and the holder rule (`linkable-keys-and-holder-rule`, roadmap row 3b)

Split from `contact-facts-ledger` on the 2026-12-07 order review. Row 3a
(`contact-facts-core`) records Claims; this row decides which Claimed values may link people
and makes `identifiers` a pure projection of those Claims.

## Prior Art

**Reused from this repository:** `normalization.is_usable_key`, `normalize`,
`schemas.name_utils.is_role_address`; the time-sliced `identifiers` table, its one-open-holder
index and overlap triggers (unchanged); row 3a's Claims, tiers, survivorship and
`HANDLE_SERVICE_MAP` (`issuer_scoped` flag); row 2c's tombstones.

**Reused as ideas:** msgvault's "names alone never combine people" and its demotion of
identifiers shared by many people; Senzing's handling of shared values (weight 0, never a
blocking key); MDM practice that scores order the queue and rules decide merges.

**Built here, and why:** the holder rule. No library counts claimants per issuer-qualified key
across a bitemporal ledger and materializes single-holder runs into a linking index.

## Why

Roadmap principle 7, **"Identifiers are validated before they link,"** and principle 1,
**"Never guess a merge."** Today a bare `linkedin.com/in`, an old `/pub/` URL or `info@` can
act as a hard key; a household email shared by two cards is quarantined onto a cardless stub
person; two people with the same Slack ID in different workspaces collide; and the card,
`lookup_identifier`, scoring and replay can disagree about who holds a number after a
correction, a transfer or a split. This row makes them agree.

## What Changes

- **Identifier validation.** `is_linkable_key(identifier_type, normalized)` is the single
  ingest-boundary predicate for opening a tenure or locating a person. Placeholder and truncated
  values (bare `linkedin.com/in`, `/pub/`, `/groups`, `/company`, `/school`, `/profile/view`,
  bare Facebook hosts, `profile.php` without an id, empty handles) and **role mailboxes**
  (`info@`, `support@`, …) are stored as Claims with `params.linkable = false`: shown on the
  card, **evidence only**, never a hard key.
- **Issuer-scoped `link_key`.** A tenant-scoped type (`slack_uid`, Teams and other workspace
  IDs) is keyed `<issuer>/<normalized>`; without an issuer it fails closed (`issuer_missing`).
- **`key_status`.** Claimants (owner or source asserts, counted over live lineages before any
  tenure exists) give `shared` (three or more, or owner-marked), `held(P)`, `contested(A, B)`,
  or `unheld`. Agent and inferred Claims are never claimants.
- **`reconcile_tenure` drives `identifiers`.** It becomes the only tenure writer: `identifiers`
  holds only `held` runs, recomputed in the same transaction as every Claim transition, merge,
  undo, split, forget and promotion; replay reconciles before attachment. A one-time cutover
  re-derives every tenure from Claims.
- **No more quarantine stubs.** A card-ambiguous or overlapping hard link is `contested`: no
  stub person, no stub vetoes; the pair is queued once for owner review (MODIFIED delta).
- **`identifiers` schema and reset** are restated: `normalized_value` holds the scoped value,
  rows are only `held` runs, and a projection reset re-derives them from Claims (MODIFIED
  delta).
- **`lookup_identifier(value, issuer?, as_of)`** returns the holder for `held`, or `contested`
  / `shared` with no holder; a tenant-scoped lookup without an issuer returns
  `issuer_required`. `update_contact` gains `identifier_contested` and the `shared` outcome.

## Capabilities

### Modified Capabilities
- `identity-resolution`: linkable keys, `link_key`, the holder rule; the hard-identifier
  requirement without quarantine stubs (MODIFIED).
- `universal-schema`: the `identifiers` table as a projection of `held` runs (MODIFIED).

## Impact

- `normalization.py` (`is_linkable_key`), `claims.py` (`link_key`, `key_status`),
  `resolution.py` (`_resolve_blocked_hard` loses the stub path), `storage.py`, `engine.py`.
- `key_status` and `link_key` are exported for row 7a/7b blocking and scoring, which import
  rather than restate them.
- Depends on row 3a (and through it 1a, 1b, 2a, 2b, 2c). Rows 4a, W2, 7a and 7b build on it.
- No new dependency.

## Out of scope

Match levels, bands and score weights (row 7b). Bridge-card review UX (row 0c). Source
adapters (row 4a). Location (row 5).

## Open questions

1. Which identifier types beyond `slack_uid` are `issuer_scoped` in 1.0? Proposed: every
   workspace or tenant account ID; public handles stay global.
