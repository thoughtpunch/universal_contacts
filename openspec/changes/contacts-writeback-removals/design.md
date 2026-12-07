# Design: Reviewed removals pushed to the address book

## Context

`AppleContactsProvider` reads every container (fail-closed) and stores each **unified** card in
`directory_cards` (`source = apple_contacts`, `card_id` = unified `CNContact.identifier`). Many
directory cards are never activated into a person. `person-id-registry` (1a) binds record keys
`rec:apple_contacts:<card id>` to a `person_id` in `person_records` and offers an explicit-target
rebind; it also gives `connect_store` and the maintenance lock. Nothing here needs encryption
(the optional row 6 lands later and encrypts these tables with the rest of the store);
`agent-permissions-and-receipts` (2b) gives the CLI-only `push.*` policy table (owner commit, no
MCP, not delegable), `operation_receipts` and the audit log. `writeback-feasibility-spike` (0s)
gives a per-macOS-major, per-container-type verdict for `delete`.

The governing risks: a delete that loses a foreign edit made just before it (0s), and two commit
boundaries (address book and vault) with a crash or a sync between them.

## Goals / Non-Goals

**Goals:** the owner's reviewed removals leave Contacts, iCloud and Google; nothing is lost that the
archive cannot restore; crash-safe and resumable; restore binds to the original person; honest
per-account status.

**Non-Goals:** any field value write (W2); merges (W2); forgotten-person cleanup (W3); MCP surfaces.

## Decisions

### 1. Target and store protocol

`ContactStore` protocol: `containers()`, `fetch(container_id)` (non-unified), `get(native_id)`,
`unified_id_for(native_id)`, `save(request, author)` (delete and, for undo, create),
`history_token()`, `changes_since(token, keys)`. `AppleContactStore` implements it with PyObjC;
`FakeContactStore` implements it for tests with containers by type, native and unified IDs,
injectable unified-ID churn, ordered history with authors and payloads, a history-unavailable mode,
foreign edits injectable between any two steps, and faults at every step.

"Applied" means committed to the local Contacts store (`local_commit`). Upload is Apple's sync,
checked separately (§9).

### 2. Native-card inventory

`push inventory` (and the first step of `push plan`) reads every container non-unified and builds
`native_card_inventory` rows: `container_id`, `container_type`, `native_id`, `unified_id`,
`card_digest`, `directory_card` key, `person_id` (current survivor through the registry, or NULL),
`state`:

| State | Meaning |
|---|---|
| `mapped` | its directory card is bound to a live person |
| `unactivated` | a directory card exists, no person was activated from it |
| `unmapped` | no directory card (for example a container excluded from sync) |
| `stale` | the directory card was last seen before the current sync |
| `held` | an unresolved push intent, or an open card review item (`owner-bridge-review`) |
| `protected` | the Me card, or any card of the owner |

`card_digest` is the SHA-256 of a canonical serialization of every fetched key (modelled fields,
note, image hash, dates, relations, phonetic names, labels, postal addresses); a key the store
refuses becomes `unreadable:<key>`. All push bookkeeping keys on `native_id`, never on the unified
ID, because Apple may re-key unified contacts when linking changes. The inventory is `DERIVED`:
rebuilt on every run, purged by forget.

### 3. Removal policy

`push remove|keep <ref>` writes `push_removal_policy` (append-only): `policy_revision` (global,
monotonic), `target_kind` (`person` | `card`), `person_id` or `(container_id, native_id)`,
`policy`, `decided_by = owner`, audit row. A `person` mark covers every card of that person in every
container; a `card` mark covers one native card and is how unactivated and unmapped cards are
removed. `--from-file PATH` takes one ref per line (person ID, record key, or a card ref printed by
`push inventory`) and reports `matched`, `unmatched`, `protected` (refused) and `already` counts.
Marks on the owner or the Me card are refused with a typed error.

### 4. Plan

`push plan`, under the writer lock (§6): reconcile → normal Apple Contacts sync → `history_token`
→ inventory → items. Item kind: `delete` only, one per native card whose current policy is `remove`
(card mark, or person mark covering it), excluding `protected` and `held`. Each item binds
`pre_digest`, the token it was read at, `person_id` + `contact_revision` (1a) when mapped,
`policy_revision`, `forget_epoch`, and its **mode** from `feasibility.mode(container_type, "delete",
macos_major)`: `automated` or `owner_operated`.

**Loss report.** For every item, each property is `kept_elsewhere` (the same value is on another
card of the same person that stays, or held by the person in the vault) or `lost`. Lost classes:
`modelled_unique`, `photo`, `note`, `unmodelled`, `unreadable`. An item with any `lost` entry is
`blocked_loss` until the owner records `push accept-loss <plan> [--item ID | --class C
[--container X]]`; each decision bumps `plan_revision` and the digest. The archive keeps everything
regardless, so acceptance means "gone from the address book, restorable from the archive".

**Account note.** If planned deletes reach both 50% and 25 cards of one container, its items are
withheld and the plan recommends turning that account's contacts off; `--per-card-in <container>`
plans them anyway. Summaries group by container (type + display name on the owner's terminal, type
+ ordinal in logs).

**Approval.** `plan_digest` covers options, every item and binding, and every loss decision. Plans
expire after 7 days.

### 5. Apply (automated items)

`push apply <plan> --commit --approve <digest>`, owner-only, under the writer lock, idempotent
through `operation_receipts` (`push.apply`, key `<plan_id>:<plan_revision>`). Without `--commit`
it re-validates and prints outcomes only. Per item:

1. **Re-validate**, skipping with a typed reason, never retrying blindly: `plan_changed` (digest
   mismatch, nothing written), `forgotten`, `stale_local` (person revision or lineage moved),
   `policy_changed`, `stale_remote` (card gone or digest ≠ `pre_digest`), `blocked_loss`,
   `owner_operated` (never deleted here).
2. **Archive**: in one transaction, store the vCard and full snapshot (photo bytes, note) and record
   `T0 = history_token()`; re-read the card; if its digest moved, discard the archive and skip
   `stale_remote`.
3. **Intent**: commit `push_journal(plan_id, item_id, attempt, phase=intent)` with
   `author_tag = universal-contacts:<plan_id>:<item_id>:<attempt>` and `T0`.
4. **Save**: one delete per `CNSaveRequest`, `transactionAuthor = author_tag`.
5. **Verify and prove**: the card is gone; read `changes_since(T0)` through our tagged transaction
   with every archived key. No foreign transaction touched the `native_id` → `applied`. A foreign
   add/update did → append its full payload to the archive, outcome `conflict_preserved`, and the
   plan lists the item for `push undo --item`. History unavailable or token expired → the item
   ends `held_no_conditional` and the card's state is recorded for the owner.
6. **Outcome**: one transaction writes the outcome row and item status.

Limits: 25 deletes per apply by default, `--max-deletes` up to 500; the rest stay `pending` for the
next apply of the same plan after re-validation.

### 6. Writer lock and reconcile

`<home>/db/.addressbook.lock` (`fcntl.flock`, exclusive) is held by every push command and every
Apple Contacts sync for its whole run; a second holder waits 30 seconds then fails
`AddressBookBusyError` naming the running command. It is in addition to 1a's maintenance lock.

**Reconcile** runs first in every push command and every Apple Contacts sync. For each intent with
no outcome:

| Situation | Outcome |
|---|---|
| Card gone, tagged delete in history since `T0`, proof passes | `applied` |
| Card gone, proof finds a foreign edit | `conflict_preserved` (payload archived) |
| Card digest = `pre_digest`, no tagged transaction since `T0` | `not_applied` (next apply is a new attempt) |
| Restore: exactly one tagged add since `T0` | `applied`; new `native_id` taken from that event |
| Restore: no tagged add | `not_applied` |
| Restore: several tagged adds, or one without payload | `ambiguous_create` (held) |
| Anything else | `unresolved` (held) |

A held `native_id` is skipped by sync (not ingested, not retracted), shown in `push status` with
`operation_may_have_completed: true`, and its `user_action` names `push reconcile --accept-current
<item>` or `push undo --item`.

### 7. Owner-operated mode

For `owner_operated` items: `push export-checklist <plan> PATH` writes (mode 0600) a list grouped by
account with display name, the account, and a short card ref, plus the archives as one vCard file;
archives are taken at export time with `T0`, exactly as in §5 step 2. The owner deletes the cards in
Contacts.app. On every later reconcile, an `owner_operated` item whose card is gone becomes
`removed_by_owner` (the 0s verdict means we cannot prove no foreign edit was lost, so the plan says
so and the archive taken at export is the restore point); a card still present stays `pending`; a
card whose digest moved becomes `stale_remote` and needs a fresh plan.

### 8. Undo and restore

`push undo <plan> [--item ID]` builds an undo plan (kind `undo`) applied through the same lock,
approval, journal and proofs. Each `applied`, `conflict_preserved` or `removed_by_owner` item is
re-created in its original container from its **latest** archived state (including any preserved
foreign payload). The restored card's values are the address book's own former values, written back
verbatim; no vault value is written. Its new `native_id` comes from the tagged add event, never a
guess. Its record key is bound to the item's original `person_id` through 1a's explicit-target
rebind, as a recorded operation with the undo item as cause. An undo of an undo is refused.

### 9. Per-account sync verification

`push verify <plan> [--account <container>] [--snapshot DIR]`:

- with a read-only vdir snapshot directory of that account (the owner runs vdirsyncer; we only read
  `.vcf` files), each deleted card is `verified` when its server identity (recorded by 0s as
  available, else the archived card's digest over name + identifiers) is absent from the snapshot,
  and each restored card when it is present;
- `push verify --attest <account>` records the owner's confirmation from another device:
  `attested`;
- otherwise `unverified`.

Verification never writes to the address book and holds no contact values outside the
store.

### 10. Tally

`push status --removals [--json]` derives from the policy, items and verification rows: of the
current reviewed removal set (all cards covered by a `remove` mark), counts of `removed_verified`,
`removed_attested`, `removed_local`, `removed_by_owner`, `pending`, `owner_operated`, `held`,
`skipped` by reason, `blocked_loss`, `protected`, and `kept_after_review`, per account. It is
recomputed from durable rows, so it survives restarts and spans plans and batches.

### 11. Forget (until W3)

A forgotten person is never planned; an item whose person is forgotten after planning is skipped
`forgotten`. Forget purges that person's `push_items` rows, archives and inventory rows. W1
registers these purgers with the existing forget path and, when 2c's purger registry is present,
in that registry. Deleting a forgotten person's cards is W3.

### 12. Tables

All in the store (encrypted iff row 6 is enabled), additive DDL, categorized, with `created_at`/`updated_at`; a projection
reset keeps all but the derived inventory.

| Table | Category | Holds | Contact values? |
|---|---|---|---|
| `push_plans` | `STATE_META` | `plan_id` (UUID v7), `kind`, `undo_of`, `options_json`, `history_token`, `forget_epoch`, `plan_revision`, `plan_digest`, `status`, `expires_at` | no |
| `push_items` | `STATE_META` | `plan_id`, `item_id`, `seq`, `op`, `mode`, `person_id`, `container_id`, `native_id`, `pre_digest`, `contact_revision`, `policy_revision`, `loss_json`, `loss_decision`, `status`, `reason` | yes (purged) |
| `push_journal` | `LOG_APPEND` | `(plan_id, item_id, attempt, phase)`, `outcome`, `author_tag`, `t0_token`, `target_container`, `new_native_id` | no |
| `push_archives` | `STATE_META` | `plan_id`, `item_id`, `native_id`, `container_id`, `person_id`, `vcard`, `snapshot_json`, `history_payloads_json` | yes (purged) |
| `push_removal_policy` | `LOG_APPEND` | `policy_revision`, `target_kind`, `person_id`, `container_id`, `native_id`, `policy`, `decided_by` | no |
| `push_verifications` | `LOG_APPEND` | `plan_id`, `item_id`, `container_id`, `status`, `method`, `checked_at` | no |
| `native_card_inventory` | `DERIVED` | §2 columns | yes (purged; rebuilt) |

### 13. Surfaces and permission

CLI only, all with `--json`: `push inventory`, `remove`, `keep`, `plan`, `show`, `accept-loss`,
`apply`, `status`, `reconcile`, `undo`, `verify`, `export-checklist`, `archive export|prune`,
`doctor [--request]`. No MCP tool, preview or resource. Logs and audit rows hold counts, plan and
item IDs, container types and outcomes only. Contacts authorization is checked without prompting;
`push doctor --request` prompts in the foreground and explains that the grant belongs to the app
that launched the CLI.

## Risks / Trade-offs

- **Owner-operated items cannot be proven loss-free.** The archive taken at export is the restore
  point; the plan says so. That is the price of a `not_proven` verdict.
- **Verification depends on the owner** running vdirsyncer or confirming on a device; unverified is
  shown as unverified, never as done.
- **Undo cannot restore a card's identity**; devices see a new card, rebound to the same person.

## Migration Plan

1. Additive tables, registered in the table-category contract; purgers registered.
2. Sync hook: lock, reconcile, skip held native cards before unification.
3. No backfill. The owner imports the reviewed list with `push remove --from-file`.
