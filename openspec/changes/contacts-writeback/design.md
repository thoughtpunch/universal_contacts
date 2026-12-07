# Design: Push cleanup back to the address book

## Context

Universal Contacts already reads Apple Contacts. `AppleContactsProvider` reads every container
and fails closed if any container fails. It stores each unified card in `directory_cards`
(`source = apple_contacts`, `card_id` = the unified `CNContact.identifier`), and
`stable-person-ids` binds the record key `rec:apple_contacts:<card id>` to a `person_id` in
`person_records`.

After `stable-person-ids` and `contact-facts-ledger`:

- a person has a stable `person_id` and a lineage of absorbed IDs;
- every value is a Claim with an `asserted_by` tier;
- the card is a survivorship projection;
- `contact_revision` moves on every Claim write, merge, undo or split.

`source-adapters-v1` owns the Apple `ContactFields` mapping. This change uses that mapping and
does not re-specify it. `vault-security` owns the maintenance lock, the authorization matrix,
the one idempotency-receipt table (`operation_receipts`) and the forget purgers.

This change writes the outcome of the owner's review back to the macOS address book. Contacts.app
then carries it to iCloud and Google.

Review finding 20 is the governing risk. There are two commit boundaries, the address book and the
vault. A crash between them, or a sync running between them, must never let our own write come
back as new source evidence or with more authority than it had.

## Goals / Non-Goals

**Goals**
- Repeatable plan and apply, owner-only, CLI-only.
- No laundering and no authority increase.
- No destructive write that cannot be proven safe.
- Crash safety at every step.
- Undo.
- Per-account visibility.

**Non-Goals**
- Creating cards for people who have none (the undo restore is the only create).
- Linking contacts.
- Remote targets other than the Contacts framework.
- Scheduling.
- Two-way merge of remote edits: a remote edit is a source Claim, and survivorship decides.
- MCP surfaces of any kind in 1.0.

## Decisions

### 1. One target in 1.0: the Contacts framework

`ContactStore` is a protocol with these methods:

- `containers()`
- `fetch(container_id)`, which returns non-unified cards
- `get(native_id)`
- `unified_id_for(native_id)`
- `save(request, author)`
- `history_token()`
- `changes_since(token, keys)`, which returns ordered events with author, native ID and, for
  add and update events, the full contact payload for `keys`

`AppleContactStore` implements it with PyObjC:

- **Non-unified reads.** It uses `CNContactFetchRequest` with `unifyResults = False` for each
  container. Plain CPython bridges Python callables as blocks.
- **Mapping to unified IDs.** `unifiedContactWithIdentifier_keysToFetch_error_`.
- **Saves.** `CNSaveRequest` with `transactionAuthor`.
- **History.** `CNChangeHistoryFetchRequest` with `additionalContactKeyDescriptors` set to every
  archived key.

The planner, apply and reconcile see only the protocol. `FakeContactStore` implements the same
protocol for tests.

Why this target: Contacts.app keeps iCloud, Google CardDAV, Exchange and On My Mac containers in
sync on every device. One local write path therefore covers both books the owner cares about,
with no credentials and no OAuth.

Honest limits:
- "Applied" means committed to the local Contacts store. Upload to iCloud or Google is Apple's
  sync, so the tool reports it as `local_commit`.
- A Google account that is not added in macOS Internet Accounts is invisible. The plan lists the
  containers it saw.
- Google "Other contacts" are not reachable.

Post-1.0 targets: generic CardDAV with `If-Match`, the Google People API, Microsoft Graph, and a
signed helper (§9).

### 2. Card identity and digest

Each per-container card is a `native_id`. Its unified ID maps it to a `directory_cards` row, then
to its `person_records` member, then to the current survivor through the registry. A native card
with no mapped person is out of scope: it is counted, never written.

`card_digest` is the SHA-256 of a canonical serialization of every fetched key:
- every modelled field;
- the note;
- image presence and the SHA-256 of the image bytes;
- dates, including non-Gregorian ones;
- relations;
- phonetic names;
- labels.

A key the store refuses to return becomes `unreadable:<key>` in the digest and in loss
accounting (§7).

**All push bookkeeping keys on `native_id`, never on the unified ID.** Apple may re-key a unified
contact when linking changes. Holds and the write ledger must survive that churn (§6).

### 3. One address-book writer lock

`<home>/db/.addressbook.lock` (`fcntl.flock`, `LOCK_EX`) serializes every process that reads the
address book into the vault or writes to it:

- `push plan`, `push apply`, `push undo` and `push reconcile` hold the lock for their whole run;
- every Apple Contacts sync holds it from its first read until its last Claim commits.

A second holder waits up to 30 seconds, then fails with `AddressBookBusyError`, whose
`user_action` names the running command. A sync therefore can never run between our journal
intent and our save, or between our save and our terminal outcome. The lock is in addition to
`vault-security`'s shared maintenance lock, which every vault opener already holds.

### 4. Plan (`push plan`)

`push plan` runs in this order, under the lock:

1. Reconcile (§6).
2. Run a normal Apple Contacts sync, so that the vault and the plan see one snapshot.
3. Capture `history_token`.
4. Read every container.
5. Compute the items.

The planner (`planner.py`) is pure. Its input is people, Claims, cards, policy and capabilities,
and its output is items.

**Item kinds.**
- `update` on one `native_id`, with value operations:
  - `add` (field, value, params);
  - `retire` (field, value);
  - `carry_unmodelled` (§7).
- `delete` on one `native_id`.
- `forget_delete` on one `native_id` (§10).

Every item has a `reason`. `retire`, `delete` and `forget_delete` are **destructive** (§5).

**Merges.** For a lineage with two or more cards in one container:
1. Pick a survivor card: an owner `--survivor` choice wins; otherwise the card with the most
   modelled values; on a tie, the lowest `native_id`. The Me card always survives in its
   container.
2. Plan one `update` on the survivor that carries the absorbed cards' values.
3. Plan one `delete` per absorbed card, each with `depends_on` = the survivor update.

**Cross-container duplicates.** The default is one surviving card per container, each enriched
only from its own container, and no deletes across containers. `--home <container>` collapses
them: the home card is enriched first, then the other containers' cards are deleted. Linking is
not offered: there is no public API to link contacts.

**Removals.** `push remove <ref>` and `push keep <ref>` are owner-only CLI decisions in
`push_person_policy`. Each decision increments a global `policy_revision`, and each decision
writes an audit row. Every card of a person whose current policy is `remove` is a `delete`, bound
to that policy row's `policy_revision`.

**Values.**
- A card's value set is the person's survivorship card restricted to `asserted_by in {owner,
  source}`.
- `--include agent[,inferred]` adds those tiers for this plan only, and each such value is
  listed with its tier.
- A `source` value whose supporting cards are all in other containers needs `--cross-account`.
  Owner values may enter any container.
- A `retire` is planned only for a value whose governing owner Claim is retired or denied.

**Containers.** The summary groups counts by container, shown as type plus display name on the
owner's terminal and as type plus an ordinal in logs.

**Account note.** If planned deletes are at least 50% of a container's cards and at least 25
cards (both configurable), the per-card deletes for that container are withheld. The plan carries
an `account_note` recommending that the owner turn off Contacts for that account in System
Settings › Internet Accounts, or exclude it (`--exclude-container`). `--per-card-in <container>`
plans them anyway, still under the limits in §8.

**Binding.** Each item stores:
- `pre_digest` and the `history_token` it was read at;
- `person_id`, `contact_revision`, the lineage sequence and the governing `claim_ids`;
- `policy_revision`, for removals;
- `forget_epoch`;
- `planned_values`.

**Plan revisions and approval.** A plan has a monotonically increasing `plan_revision`.
`push accept-loss <plan-id> <item-id>` and `push carry <plan-id> <item-id>` record decisions on
the plan, bump `plan_revision`, and recompute `plan_digest`. `plan_digest` covers:
- the options;
- every item and its binding;
- every loss decision.

`push show` prints the digest. Plans expire after 7 days.

### 5. Destructive writes are provably safe or held

The Contacts framework has no compare-and-swap. A destructive item therefore commits only when
its outcome can be proven against the store's ordered change history:

1. **Archive.** In one local transaction, take the archive (vCard plus full snapshot) and record
   `T0 = history_token()`. Then re-read the card: its digest must equal `pre_digest`, or the item
   is skipped as `stale_remote` and the archive is discarded.
2. **Intent, then save** (§6).
3. **Prove.** Before any terminal outcome, read `changes_since(T0)` up to and including our
   tagged transaction.
   - **No foreign transaction touched this `native_id` in that window** → the item is
     `applied`. Nothing outside the archive existed, so nothing outside the archive was lost.
   - **A foreign add or update touched it** → its full payload is appended to the archive, and
     the item's terminal outcome is `conflict_preserved`. The plan lists the item, and
     `push undo --item` restores the latest state.

**Holds.** If the spike (task 1.2) or a runtime check shows that history cannot return full
payloads for every archived key, or the token has expired, destructive items are planned as
`held_no_conditional` and never run. Non-destructive `add` items still run.

The proof is part of the terminal journal outcome. No `applied` row is ever written before it.
Reconcile repeats the proof after a crash (§6), including a crash between the digest check and
the save.

### 6. Journal, write ledger and reconcile (defeats finding 20)

**Journal.** `push_journal` is keyed by `(plan_id, item_id, attempt, phase)`, with `phase` in
`intent` or `outcome`. It is append-only. A retry after `not_applied` is a new `attempt`. Each row
carries:
- `author_tag = universal-contacts:<plan_id>:<item_id>:<attempt>`;
- `T0`;
- for creates, the target container.

The journal holds no contact values and no digests.

**Apply** runs under the lock (§3) and requires `--commit --approve <plan_digest>`. Without
`--commit` it re-validates and prints the outcomes, and writes nothing. The apply operation uses
`operation_receipts` (owned by `vault-security`) with `operation = push.apply` and
`idempotency_key = <plan_id>:<plan_revision>`. Per item:

1. **Re-validate.** Any failure skips the item with a typed reason, and there is no blind retry:
   - the approved digest is not the current `plan_digest` → `plan_changed`, and nothing is
     written;
   - the person is forgotten → `forgotten`;
   - `contact_revision`, the lineage or a governing Claim moved → `stale_local`;
   - a removal whose `policy_revision` is no longer current, or whose current policy is not
     `remove` → `policy_changed`;
   - the card is gone, or its digest ≠ `pre_digest` → `stale_remote`;
   - its dependency is not `applied` → `dependency_skipped`;
   - it has an unaccepted loss → `blocked_loss`.
2. **Archive** and record `T0` (§5 step 1).
3. **Intent.** Commit the journal intent locally. Only then is the store touched.
4. **Save.** `CNSaveRequest` with `transactionAuthor = author_tag`, one item per request.
5. **Verify and prove.**
   - Re-read the card. Every add must be present (matched on normalized form) and every retire
     absent, or for a delete the card must be gone.
   - For destructive items, also run §5 step 3.
6. **Outcome.** One local transaction writes the outcome row, the item status and the
   `push_writes` rows.

**Write ledger** (`push_writes`). One row per value written:
- `native_id`, `field`, `value_normalized`;
- `governing_tier`;
- `original_claim_ids`, the Claims that governed the value at plan time;
- `post_digest`.

This is a provenance ledger, not an idempotency receipt. It never expires while the card exists.

**Reconcile** runs first, under the lock, in every `push plan`, `apply`, `undo`, `reconcile` and
Apple Contacts sync. For each intent with no outcome:

| Situation | Outcome |
|---|---|
| Update whose card shows the planned state, and the proof passes | `applied` |
| Card digest equals `pre_digest` and no tagged transaction exists since `T0` | `not_applied` |
| A tagged transaction exists, followed by foreign edits | `applied_then_changed`, with those edits' payloads archived |
| A destructive item whose proof finds a foreign edit | `conflict_preserved` |
| Create: exactly one tagged add event since `T0` | `applied`; the new `native_id` is taken from that event |
| Create: no tagged add event | `not_applied` |
| Create: more than one tagged add event, or one without a payload | `ambiguous_create` (held) |
| Anything else | `unresolved` (held) |

A **held** `native_id` (`unresolved`, `ambiguous_create`) is skipped by sync: no Claim is recorded
from it and it is not retracted. `push status` reports it with `operation_may_have_completed:
true`. Its `user_action` names `push reconcile --accept-current <item>` (the owner declares the
current card source truth) or `push undo --item`.

**Sync ordering.** The Apple Contacts sync reads native cards per container. Before unification
into unified cards, before record keys are formed, and before Claims are stamped, it applies:

1. **Holds:** drop held `native_id`s.
2. **Write-ledger filtering.** A value on a native card that matches a `push_writes` row for that
   `native_id` is tagged with the row's tier and original Claim IDs.

Then it unifies and stamps Claims:

| Tag on the value | Claim recorded |
|---|---|
| `owner`, `agent` or `inferred` | none; the original Claim still governs |
| `source` | a source Claim from the survivor card with `params.carried_from = <original_claim_ids>` and `params.carried_by = <plan_id>:<item_id>` |

Because filtering happens per native card, a unified-ID change between push and sync cannot
detach a value from its ledger row.

**Zero authority increase.** After read-back, no value's governing tier is higher than it was at
plan time. A carried source value keeps exactly source standing and names its original Claims.

### 7. Loss accounting

For every `delete`, and every `update` that removes a value, each property of the card is
classified as one of:

- `carried`: written to the survivor;
- `present`: already on the survivor;
- `retired`: an owner retire;
- `lost`.

`lost` covers four cases:
- an unmodelled property (photo, note, non-Gregorian birthday, custom dates, phonetic names,
  relations, unknown labels);
- a value excluded by tier or account rules;
- a value the survivor's container cannot hold (`capabilities.py`, keyed by container type);
- an `unreadable` key.

Any `lost` entry makes the item `blocked_loss` until the owner records one of two decisions on
the plan:
- `push accept-loss`. The value stays in the vault and in the archive.
- `push carry`, which copies a photo or a note verbatim into an empty slot on the survivor.

Both decisions are bound by `plan_digest`. `forget_delete` items have no survivor: every property
is `lost` by design, and the owner's approval of the item is the acceptance (§10).

### 8. Limits and expiry

| Limit | Default | Override |
|---|---|---|
| Destructive items per apply | 25 | `--max-deletes` up to a hard cap of 500 |
| Writes per apply | 100 | `--max-writes` |

Items beyond the limit stay `pending`, and the next apply of the same plan continues after
re-validation. An expired plan is refused with `user_action: push plan`.

### 9. Permission prerequisite

Contacts access on macOS is one grant for both read and write. The process that runs the CLI
needs it, and TCC attributes a command-line process to its **responsible app**: the terminal that
launched it. The existing read path already needs this grant.

`push doctor` states the consequences:
- every program started from that terminal can read and write contacts;
- an agent host that launches the MCP server passes on its own grant, which is one reason push
  has no MCP surface.

Push checks status only. When access is `notDetermined`, it directs the owner to
`push doctor --request` in the foreground.

Alternatives considered:
- **A signed helper** with its own grant (post-1.0).
- **AppleScript, JXA or Shortcuts.** Rejected: a separate Automation grant, unified-only view,
  no author tag, no change history, and slow.

### 10. Forget

**Normal items.**
- A forgotten person is never written.
- Items of a person forgotten after planning are skipped as `forgotten`.
- Forget's purgers erase that person's `push_items` values, `push_archives` rows and
  `push_writes` rows. Undo of those items reports `forgotten`.

**`forget_delete`: owner-approved cleanup of a forgotten person's cards.** Forget purges the
mapping that normal planning needs, so the cleanup is a separate delete-only item:

- **Key.** The item is keyed by a **record tombstone**: `HMAC(forget_salt, record key)` of the
  native card's `rec:apple_contacts:<unified id>` equals a `kind = record` tombstone. Identifier
  matches alone never qualify.
- **Live-holder rule.** The item is not planned, and is listed as `live_holder`, if either:
  - the card's record key is a current member of a live person; or
  - the card carries a hard key that a live person holds under a current tenure.
- **Binding.** `pre_digest` and the `forget_epoch` at plan time. Apply re-checks both, plus the
  live-holder rule.
- **Opt-in.** Planned only with `--include-forgotten`. Listed without names, since the vault no
  longer holds them: container, field types and count.
- **Archive erasure.** The archive exists only for crash recovery. It is erased with
  `secure_delete` in the same transaction as the item's terminal outcome. If the outcome is held,
  it is erased when the hold is resolved. A `forget_delete` cannot be undone, and the plan says
  so.

### 11. Undo

`push undo <plan-id>` builds an undo plan (kind `undo`) from archives and `push_writes`. It
applies in reverse order through the same lock, approval, journal and proofs.

| Applied item | Undo |
|---|---|
| Deleted card | Re-created in its original container from the latest archived state |
| Updated card | Reverted only if its digest still equals the `post_digest` recorded in `push_writes`; otherwise skipped as `changed_since_push`, with `push archive export` offered |

A re-created card gets a new `native_id`. After a crash, that ID is recovered from the tagged add
event (§6), never guessed.

The new card's record key is bound to the original `person_id` through the `stable-person-ids`
membership ledger, as a recorded operation: ingest of a new record with an explicit target
person, the undo item as cause. It is never left to identifier matching.

An undo of an undo is refused. `forget_delete` items are not undoable.

### 12. Tables

The tables live in the encrypted store and are added with additive DDL. `reset_identity_projection`
keeps all of them. Every table has `created_at` and `updated_at`.

| Table | Category | Holds | Contact values? |
|---|---|---|---|
| `push_plans` | `STATE_META` | `plan_id` (UUID v7), `kind`, `undo_of`, `target`, `options_json`, `history_token`, `forget_epoch`, `plan_revision`, `plan_digest`, `status`, `expires_at` | no |
| `push_items` | `STATE_META` | `plan_id`, `item_id`, `seq`, `op`, `depends_on`, `person_id`, `container_id`, `native_id`, `record_tombstone_id`, `pre_digest`, `contact_revision`, `lineage_seq`, `policy_revision`, `governing_claims_json`, `planned_json`, `loss_json`, `loss_decision`, `status`, `reason` | yes (purged) |
| `push_journal` | `LOG_APPEND` | `(plan_id, item_id, attempt, phase)` primary key, `outcome`, `author_tag`, `t0_token`, `target_container`, `new_native_id` | no |
| `push_writes` | `DERIVED` | `write_id`, `plan_id`, `item_id`, `native_id`, `field`, `value_normalized`, `governing_tier`, `original_claim_ids`, `post_digest` | yes (purged) |
| `push_archives` | `STATE_META` | `plan_id`, `item_id`, `native_id`, `container_id`, `person_id`, `vcard`, `snapshot_json`, `history_payloads_json` | yes (purged; `forget_delete` erased at outcome) |
| `push_person_policy` | `LOG_APPEND` | `policy_revision`, `person_id`, `policy`, `decided_by = 'owner'` | no |

### 13. Surfaces and reporting

- **CLI only in 1.0**, all commands with `--json`:
  - `push plan`, `show`, `accept-loss`, `carry`, `apply`, `status`, `undo`;
  - `remove`, `keep`, `reconcile`, `doctor`;
  - `archive export`, `archive prune`.
- **No MCP surface.** There is no tool, preview or resource. The authorization matrix row
  (`vault-security`) is `push.*: cli = owner commit, mcp = none, not delegable`. A read-only MCP
  preview could be proposed after 1.0 through `agent-mcp-surface-v1`.
- **Logs and audit rows** record counts, plan and item IDs, container types and outcomes only.
- **The owner-readable summary** lists, per account:
  - updates, deletes and merges;
  - values added and retired;
  - skips by reason;
  - blocked losses and held destructive items;
  - account notes.

  `push show` prints names and values on the owner's terminal only.

## Risks / Trade-offs

- **The destructive-write proof depends on change history carrying full payloads.** Without it,
  1.0 push performs adds only. That is safe, but deletes would not ship. The spike decides this
  first.
- **A foreign edit inside one save** is preserved, not prevented. The item ends
  `conflict_preserved` and the owner restores it.
- **Undo cannot restore a card's identity.** Devices see a new card.
- **Propagation to iCloud and Google is outside our control.**
- **The terminal-wide permission grant** is broader than ideal (§9).
- **The writer lock** makes a sync wait while an apply runs (bounded by batch limits).

## Migration Plan

1. Add the tables with idempotent DDL, and register them in the table-category contract.
2. Add the forget purgers.
3. Add the authorization-matrix row.
4. Add the sync hook: lock, reconcile, holds, then write-ledger filtering before unification.

There is no backfill.
