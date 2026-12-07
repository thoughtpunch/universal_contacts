# Design: Push cleanup back to the address book

## Context

Universal Contacts already reads Apple Contacts. `AppleContactsProvider` reads every container
and fails closed if any container fails. It stores each unified card in `directory_cards`
(`source = apple_contacts`, `card_id` = the unified `CNContact.identifier`) and binds cards to
people.

After `stable-person-ids` and `contact-facts-ledger`:

- a person has a stable `person_id` and a lineage of absorbed IDs;
- every value is a Claim with an `asserted_by` tier;
- the card is a survivorship projection;
- `contact_revision` moves on every Claim write, merge, undo or split.

This change writes the outcome of the owner's review back to the macOS address book. Contacts.app
then carries it to iCloud and Google.

Review finding 20 is the governing risk. There are two commit boundaries, the address book and the
vault. A crash between them must never let our own write come back as new source evidence.

## Goals / Non-Goals

**Goals**
- Repeatable plan and apply, owner-only.
- No laundering of agent or inferred values.
- No silent loss.
- Crash safety at every step.
- Undo.
- Per-account visibility.

**Non-Goals**
- Creating cards for people who have none.
- Linking contacts.
- Remote targets other than the Contacts framework.
- Scheduling.
- Two-way merge of remote edits: a remote edit is a source Claim, and survivorship decides.

## Decisions

### 1. One target in 1.0: the Contacts framework

`ContactStore` is a protocol with these methods:

- `containers()`
- `fetch(container_id)`, which returns non-unified cards
- `get(native_id)`
- `unified_id_for(native_id)`
- `save(request, author)`
- `history_token()`
- `changes_since(token)`

`AppleContactStore` implements it with PyObjC. Two details matter:

- **Non-unified reads.** It uses `CNContactFetchRequest` with `unifyResults = False` for each
  container. Plain CPython bridges Python callables as blocks, so the block-based enumeration
  is available here.
- **Mapping to people.** `unifiedContactWithIdentifier_keysToFetch_error_` maps each native
  card to the unified `card_id` that `directory_cards` already holds.

The planner and apply logic see only the protocol. `FakeContactStore` implements the same
protocol for tests.

Why this target: Contacts.app keeps iCloud, Google CardDAV, Exchange and On My Mac containers in
sync on every device. One local write path therefore covers both books the owner cares about,
with no credentials and no OAuth.

Honest limits:
- "Applied" means committed to the local Contacts store. Upload to iCloud or Google is Apple's
  sync, so the tool reports it as `local_commit` and never as "on the server".
- A Google account that is not added in macOS Internet Accounts is invisible. The plan lists the
  containers it saw.
- Google "Other contacts" are not reachable.

Post-1.0 targets: generic CardDAV with `If-Match`, the Google People API, Microsoft Graph, and a
signed helper (§8).

### 2. Card identity, digest and the person map

**`native_id`.** Each per-container card is a `native_id`. Its unified ID maps it to a
`directory_cards` row, then to the activated `person_id`, then to the current survivor through
the registry.

**Unmapped cards.** A native card with no mapped person is out of scope. It is counted but
never written.

**Card digest.** `card_digest` is the SHA-256 of a canonical serialization of every fetched key:
- every modelled field;
- the note;
- image presence and the SHA-256 of the image bytes;
- dates, including non-Gregorian ones;
- relations;
- phonetic names;
- labels.

A key the store refuses to return becomes `unreadable:<key>` in the digest and in the loss
accounting (§6). The digest is the per-item concurrency token.

The Contacts framework has no ETag and no compare-and-swap. §5 states how the remaining window
is handled.

### 3. Plan (`push plan`)

`push plan` runs in this order:

1. Reconcile (§5).
2. Run a normal Apple Contacts sync, so that the vault and the plan see one snapshot.
3. Capture `history_token`.
4. Read every container.
5. Compute the items.

The planner (`planner.py`) is pure. Its input is people, Claims, cards and capabilities, and its
output is items.

**Item kinds.** Each item is `update` or `delete` on one `native_id`, with a `reason`. An `update`
item may carry these value operations:
- `add` (field, value, params);
- `retire` (field, value);
- `carry_unmodelled` (§6).

**Merges.** For a lineage with two or more cards in one container:
1. Pick a survivor card: an owner `--survivor` choice wins; otherwise the card with the most
   modelled values; on a tie, the lowest `native_id`. The Me card is always the survivor in its
   container.
2. Plan one `update` on the survivor that carries the absorbed cards' values.
3. Plan one `delete` per absorbed card, each with `depends_on` = the survivor update. A delete
   never runs before its survivor update is `applied`.

**Cross-container duplicates.** The default is one surviving card per container, each enriched
only from its own container, and no deletes across containers. Two cards in different accounts
are not duplicates within either book. Contacts.app may already show them as one linked card.

- `--home <container>` collapses: the home card is enriched first, and the cards in other
  containers are deleted.
- Linking is not offered: there is no public API to link contacts.

**Removals.** The owner marks a person with `push remove <ref>` and clears the mark with
`push keep <ref>`. The mark is stored in `push_person_policy`, is owner-only, and is recorded in
the audit log. Every card of a person marked `remove` is a `delete`. `--include-forgotten` adds
cards whose every hard identifier matches a forget tombstone. A card that also holds a live
person's identifier is never deleted; it is listed instead.

**Values.**
- The value set of a card is the person's survivorship card, restricted to `asserted_by in
  {owner, source}`.
- `--include agent[,inferred]` adds those tiers for this plan only. Every such value is listed
  with its tier, following msgvault's rule that inferred values are reviewed before publish.
- **Cross-account flow.** A `source` value whose supporting cards are all in other containers
  needs `--cross-account`. A personal number must not drift into a work Google account by
  default. Owner values may enter any container.
- **Retires.** A `retire` is planned for a value on the card whose governing owner Claim is
  retired or denied. Source-only disagreements are never retired by the push: survivorship
  already settles them in the vault.

**Containers.** The summary groups counts by container, shown as type plus display name on the
owner's terminal and as type plus an ordinal in logs.

**Account note.** If planned deletes are at least 50% of a container's cards and at least 25
cards (both configurable), the per-card deletes for that container are withheld. The plan carries
an `account_note` recommending that the owner turn off Contacts for that account in System
Settings › Internet Accounts, or exclude it (`--exclude-container`). `--per-card-in <container>`
plans the deletes anyway, still under the limits in §7.

**Binding.** Each item stores:
- `pre_digest`;
- `person_id`, `contact_revision`, the lineage sequence and the governing `claim_ids`;
- `forget_epoch`;
- `planned_values`.

The plan stores the options, the `history_token`, the `forget_epoch` and a `plan_digest` over its
items. Plans expire after 7 days.

### 4. Tables (encrypted store; additive; `reset_identity_projection` keeps them)

| Table | Holds | Contact values? |
|---|---|---|
| `push_plans` | `plan_id` (UUID v7), `kind` (`push`, `undo`), `undo_of`, `target`, `options_json`, `history_token`, `forget_epoch`, `plan_digest`, `status`, `created_at`, `expires_at` | no |
| `push_items` | `plan_id`, `item_id`, `seq`, `op`, `depends_on`, `person_id`, `container_id`, `native_id`, `pre_digest`, `contact_revision`, `lineage_seq`, `governing_claims_json`, `planned_json`, `loss_json`, `status`, `reason` | yes (purged by forget) |
| `push_journal` | `journal_seq`, `plan_id`, `item_id`, `phase` (`intent`, `outcome`), `outcome`, `author_tag`, `history_token_before`, `recorded_at`; append-only trigger | no |
| `push_receipts` | `receipt_id`, `plan_id`, `item_id`, `native_id`, `card_id`, `field`, `value_normalized`, `governing_tier`, `governing_claim_ids`, `post_digest`, `written_at`; `field = '_card'` markers map restored cards | yes (purged by forget; markers kept) |
| `push_archives` | `plan_id`, `item_id`, `native_id`, `container_id`, `person_id`, `vcard`, `snapshot_json`, `archived_at` | yes (purged by forget) |
| `push_person_policy` | `person_id`, `policy` (`remove`, `keep`), `decided_at`, `decided_by = 'owner'` | no |

`push_items.status` takes one of: `pending`, `applied`, `skipped`, `in_doubt`, `conflict`,
`failed` or `blocked_loss`.

### 5. Apply, journal, receipts and reconcile (defeats finding 20)

**Apply runs in order.**

1. Run `push apply <plan-id>`. Without `--commit` it re-validates and prints what would happen,
   and writes nothing.
2. Take the vault maintenance lock and reconcile (step 9).
3. **Re-validate each item.** An item is skipped with a typed reason when any check fails:
   - the person is forgotten (`forgotten`);
   - `contact_revision`, the lineage or a governing Claim moved (`stale_local`);
   - the card is gone, or `get(native_id)` digest ≠ `pre_digest` (`stale_remote`);
   - its dependency was not applied (`dependency_skipped`);
   - it carries an unaccepted loss (`blocked_loss`).

   There is no blind retry. The owner re-plans.
4. **Archive** the card's vCard and full snapshot in one local transaction.
5. **Write the intent.** Insert a `push_journal` intent row with `author_tag =
   universal-contacts:<plan_id>:<item_id>` and `history_token_before`, and commit it. Only then
   is the store touched.
6. **Save.** `CNSaveRequest` with `transactionAuthor = author_tag`, one item per request.
7. **Verify and receipt.** `get(native_id)`.
   - When every planned add is present and every retire is absent (or, for a delete, the card is
     gone), one local transaction writes the outcome `applied`, the receipts (one per written
     value, carrying the governing tier and the Claim IDs) and the item status.
   - Apple may reformat a value, so values are matched on normalized form. The exact
     `post_digest` is recorded.
8. **Check the concurrency window.** `changes_since(history_token_before)`: any transaction on
   this card whose author is not ours marks the item `conflict` (`changed_during_write`). The
   archive keeps undo possible. This is the honest mitigation for a store that has no
   compare-and-swap. The window is one save.
9. **Reconcile.** It runs first in every `push plan`, `push apply`, `push undo` and Apple Contacts
   sync. For each intent with no outcome:

   | Current card | Outcome |
   |---|---|
   | Shows the planned state | `applied`; receipts written |
   | Digest equals `pre_digest` | `not_applied` |
   | Change history shows our `author_tag` for it, then other edits | `applied_then_changed`; receipts written, later edits are source edits |
   | Anything else | `unresolved` |

   An `unresolved` item stays `in_doubt` and its card is **held**: sync skips it, so no source
   Claim is recorded. `push status` shows it with `operation_may_have_completed: true` and
   `user_action` naming `push reconcile --accept-current <item>` or `push undo`.

**Read-back provenance.** These rules close the laundering path. When a sync reads a value that
matches a receipt for the same card:

- governing tier `owner` → no new Claim;
- `agent` or `inferred` → no new Claim; the agent Claim still governs;
- `source` → a source Claim from this card, with `params.carried_by = <receipt_id>`.

The third rule covers values moved off a deleted absorbed card. Those values were source data
before the push, so they keep source standing after the absorbed card's source Claims are
retracted.

**Idempotency.** `(plan_id, item_id)` is unique in the journal. Re-running apply skips applied
items and resumes pending ones.

### 6. Loss accounting

For every `delete`, and for every `update` that removes a value, each property of the card is
classified as one of:

- `carried`: written to the survivor;
- `present`: already on the survivor;
- `retired`: an owner retire;
- `lost`.

`lost` covers four cases:
- an unmodelled property (photo, note, non-Gregorian birthday, custom dates, phonetic names,
  relations, unknown labels);
- a modelled value excluded by tier or account rules;
- a value the survivor's container cannot hold (capability table in `capabilities.py`, keyed by
  container type);
- an `unreadable` key.

Any `lost` entry makes the item `blocked_loss` and lists the entries in the plan. The owner has
two choices:
- `--accept-loss <item-id>`, recorded in the plan. The value stays in the vault as a Claim and in
  the archive.
- `--carry <item-id>`, which copies a photo or a note verbatim onto the survivor when the
  survivor's slot is empty. The text is never transformed or concatenated.

### 7. Limits and expiry

| Limit | Default | Override |
|---|---|---|
| Deletes per apply | 25 | `--max-deletes` up to a hard cap of 500 |
| Writes per apply | 100 | `--max-writes` |

Items beyond the limit stay `pending`, and the next `apply` of the same plan continues after
re-validation. An expired plan is refused with `user_action: push plan`.

### 8. Permission prerequisite

Contacts access on macOS is one grant for both read and write. The process that runs the CLI
needs it, and TCC attributes a command-line process to its **responsible app**: the terminal
(Terminal, iTerm, VS Code) that launched it. The existing read path already needs this grant.

Consequences, stated to the owner by `push doctor`:
- every program started from that terminal can read and write contacts;
- an agent host that launches the MCP server passes on its own grant. This is one reason MCP
  never receives a write path.

Like the provider, `push` checks status only. When access is `notDetermined`, it tells the owner
to run `push doctor --request` in the foreground, which issues the one prompt.

Alternatives considered:
- **A signed helper** with its own bundle ID and its own grant (post-1.0, if the owner wants a
  grant scoped to this tool).
- **AppleScript or JXA, or Shortcuts.** Rejected: a separate Automation grant, unified-only
  view, no author tag, no change history, and slow.

### 9. Undo

`push undo <plan-id>` builds an undo plan from the archives and the receipts, applied in reverse
order through the same journal. Like apply, it is a dry run until `--commit`.

| Applied item | Undo |
|---|---|
| Deleted card | Re-created in its original container from `snapshot_json`, including the photo and the note |
| Updated card | Reverted to the archive only if its digest still equals the receipt's `post_digest`; otherwise skipped as `changed_since_push`, with `push archive export` offered |

A re-created card gets a new `native_id`, and on Google a new UID. A `_card` receipt marker maps
the old ID to the new one, so the next sync re-binds the card to the same `person_id` through
`stable-person-ids` anchors.

An undo of an undo is refused; the owner re-plans instead.

### 10. Forget

- A forgotten person is never written.
- Forget purges that person's `push_items` values, `push_archives` and value receipts. Its
  coverage list gains these tables. Undo of those items then reports `forgotten`.
- The address book is the owner's. Forget does not delete cards there. The next `push plan`
  reports how many cards still hold forgotten identifiers, and `--include-forgotten` plans their
  deletion.

### 11. Surfaces and reporting

- **CLI** (all commands take `--json`): `push plan`, `show`, `apply`, `status`, `undo`,
  `remove`, `keep`, `reconcile`, `doctor`, `archive export`, `archive prune`.
- **MCP.** MCP may preview a stored plan's summary and items, with `content_warning`. The
  catalogue placement belongs to `agent-mcp-surface-v1`, and the authorization row (preview
  only, never commit, not delegable) belongs to `vault-security`. No MCP tool creates, applies
  or undoes a plan.
- **Logs and the audit log** record counts, item IDs, container types and outcomes only. They
  never record names, values, account names or digests.
- **The owner-readable summary** lists, per account:
  - updates, deletes and merges;
  - values added and retired;
  - skips by reason;
  - blocked losses;
  - account notes.

  `push show` prints names and values on the owner's terminal only.

## Risks / Trade-offs

- **A concurrent edit inside one save** is detected after the fact (§5 step 8), not prevented.
  The archive bounds the damage.
- **Change history from PyObjC is unverified.** If spike 1.2 shows it cannot be used, the
  `applied_then_changed` row falls to `unresolved` (the card is held) and step 8 becomes a
  re-fetch digest check. Both are safe. The design is amended before apply.
- **Undo cannot restore a card's identity.** Devices see a new card.
- **Propagation to iCloud and Google is outside our control** and may lag. The tool never claims
  a server state.
- **The terminal-wide permission grant** is broader than ideal (§8).

## Migration Plan

1. Add the tables with idempotent DDL.
2. Add the forget coverage.
3. Add the sync hook that reconciles before ingest.

There is no backfill. Existing stores have no plans.
