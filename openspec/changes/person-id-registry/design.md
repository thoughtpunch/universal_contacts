# Design: Person ID registry

## Context

`persons.id` is the canonical ID, minted with `uuid4()` in `resolution._create_person`, stub
creation, `merge.split_person` and `PeopleEngine.merge_persons_split_person`.
`storage.reset_identity_projection` deletes `persons` and the other derived tables, appends a
`rebuild` marker to `merge_log`, and the replay re-mints every ID. IdentitySignals carry no record
ID; card identity arrives as `apple_contact_id` identifiers and `directory_cards(source, card_id)`.

## Decisions

### D1. The registry is the identity of a person

```
person_id_registry(person_id PK, status, redirect_to, contact_revision INTEGER NOT NULL
                   DEFAULT 0, minted_at, status_changed_at, cause, created_at, updated_at)
  status ∈ live | merged | dormant | forgotten
```

`persons.id` stays the projection key and equals a registry `person_id`; an insert trigger
rejects a `persons` row with no registry row. Tables of later rows (`claims`, review decisions,
owner bindings) declare `REFERENCES person_id_registry(person_id)`. `veto_pairs` and
`corrections` keep their columns; their values stay valid because rebuild no longer changes IDs.

`contact_revision` lives here, so a rebuild never resets it. It is the **only** per-person
revision: `registry.bump_revision(conn, person_id)` is the one writer, called in the transaction
of any merge, undo, split or explicit bind (claim writes join in 3a). ETags, decision tokens (2b)
and the feed (1b) read it.

`ids.mint_person_id(now, rand)` is the only minting function: RFC 9562 v7, 48-bit millisecond
from the injected clock, a 12-bit counter in `rand_a` (§6.2 method 1) that increments within one
millisecond, so IDs from one process are monotonic even under a frozen test clock. A value already
in the registry is regenerated.

### D2. Membership by durable source record

```
person_records(record_key, person_id, bound_at, released_at, release_reason,
               created_at, updated_at)   -- partial UNIQUE(record_key) WHERE released_at IS NULL
record_key = 'rec:<source>:<card id>'   apple_contact_id, directory_cards row, vCard/JSContact UID
           | 'obs:<finding id>'         otherwise
           | 'rec:owner:<correction_id>' a person created by an owner action
release_reason ∈ merged_away | split | forget | source_deleted
```

`record_key(finding)` is a pure function of the stored finding and holds no email or phone value.
Every person has at least one record. Membership changes only through recorded operations: ingest
of a new record, merge, undo, split, explicit bind, forget, whole-source deletion.

### D3. Explicit-target binding (for a restored card)

`registry.bind_record(conn, record_key, target_person_id, *, cause, now)` binds a record to a
named person without running resolution. It exists so an owner operation can put a record back
where it belongs: W1 recreates a deleted native card (which gets a new card ID) and binds it to the
person the card was archived from.

- The target collapses through its redirect chain to the live end; a forgotten or never-issued
  target raises `PersonNotFoundError` (same as an unknown ID); a dormant target is reactivated.
- An open binding of the same key to the target is a no-op. An open binding to another person
  raises `RecordBoundElsewhereError`: moving a bound record is a split or a merge, not a bind.
- The bind bumps the target's `contact_revision`. A later projection of a finding with that key
  lands in the target, because membership wins over resolution.
- Engine API only here; W1 adds the CLI verb, and 2b's CLI-only table governs it (`push.*`).

### D4. Lifecycle

| Operation | Registry | Membership |
|---|---|---|
| New record, new person | insert `live` | bind |
| Merge A→B (`execute_merge`) | A `merged`, `redirect_to=B`; bump B | move A's records to B (`merged_away`) |
| Undo of A→B | A `live`; bump both | move the snapshot's records back |
| Split of P | new ID N; bump both | move the named records |
| Explicit bind | dormant target → `live`; bump | bind |
| All of P's records deleted at source | P `dormant` | release (`source_deleted`) |
| A dormant ID's own record reappears | P `live` | rebind |
| Forget P | P `forgotten` | release (`forget`) |

Reactivation by ingest needs the same `record_key`; a new record that only shares an email or
phone with a dormant ID resolves like any new record. Redirects collapse on read; a chain ending
in `forgotten` resolves as unknown. `staged-rebuild-and-feed` (1b) appends one change event per row
of this table; erasure on forget is `forget-erasure` (2c).

### D5. Split by records

`preview_split(person_id, record_keys)` lists the records that move. The commit moves them to a
new ID N in one transaction (release `split`, open binding to N), writes one `merge_log` row
(`merge_type = 'split'`) and bumps both revisions. If the moving records are exactly the records a
standing merge `X → P` moved (its snapshot), the split raises `UseUndoError` naming that merge
event: the exact reversal is `undo_merge`, which restores X. The owner is never split.

There are no claims yet. `contact-facts-core` (3a) adds `claims.source_record_id`, its own
`claim_allocations` table and the ambiguous-claim step of `preview_split`.

### D6. Rebuild keeps membership

`project_identities(reset=True)` and `ucontacts rebuild` keep their current shape (reset, then
replay), with one change: each finding whose `record_key` has an open binding projects into that
member's `person_id`; findings with no binding resolve normally and mint new IDs. Where the replay
would **join** two members or **split** one, membership wins and the disagreement is queued as a
review candidate (`held_joins`, `held_splits` counts). Owner decisions need no rebinding pass
because they are keyed on registry IDs; `rebind_key_vetoes` and `_rebind_owner_decisions` retire
once the seed migration has run. Making the rebuild staged and atomic is 1b.

### D7. Ordered migrations

`migrations.MIGRATIONS` is an append-only tuple of `(version, name, apply)`. `run_migrations(conn)`
reads `PRAGMA user_version`, runs each pending step in its own `BEGIN IMMEDIATE` transaction and
sets `user_version` in the same transaction. A stored version above the newest known step raises
`SchemaTooNewError` ("upgrade universal-contacts"); a failing step rolls back and raises
`MigrationError` naming it. Step 1 is the existing idempotent additive `create_tables` DDL (a
store at version 0 runs it); step 2 is this change's seed (D8). Every later row appends steps and
never edits or reorders shipped ones (a test pins shipped names and versions).
The runner runs under the exclusive maintenance lock (D10).

### D8. Seed migration

One transaction, guarded by an empty registry:

1. Registry rows: `live` for active untombstoned `persons`, `merged` (redirect) for soft-deleted
   rows, `forgotten` for tombstoned rows; `minted_at = persons.created_at`.
2. Membership: each finding with an `identity_projection_state.canonical_id` binds its
   `record_key` to the live end of that ID's chain; activated `directory_cards` bind too. A key
   projected into two live IDs is bound to neither and counted `held` for owner review.

IDs minted before the newest rebuild marker no longer exist and resolve as unknown.

### D9. Table categories

| Table | Category | On reset / rebuild |
|---|---|---|
| `person_id_registry` | `STATE_META` | kept; rows are never deleted |
| `person_records` | `STATE_META` | kept; rows only gain `released_at` |
| `vault_meta` | `STATE_META` | kept; rows are never deleted |

All three have `created_at`/`updated_at` and `PeopleDB.TABLE_CATEGORIES` entries.

### D10. One store connection and the maintenance lock

```
connect_store(path, *, read_only=False) -> sqlite3.Connection      (replaces connect_user_store)
  ":memory:"                       → stdlib sqlite3, no lock (tests)
  take <home>/db/.store.lock SHARED (fcntl.flock) for the life of the connection
  any maintenance journal present  → StoreMaintenanceError (names the finishing command)
  PRAGMA temp_store = MEMORY; secure_delete = ON; foreign_keys = ON
  FTS5 with secure-delete missing  → StoreBuildError (no LIKE fallback)
  pending migrations → run_migrations under LOCK_EX | LOCK_NB, else StoreBusyError
  read_only → PRAGMA query_only = ON
```

Every SQLite file we write that holds person data opens through it: the people store, staging
files, backups, and any later store (row 8b's labels store). An AST test fails on a
`sqlite3.connect` outside `schemas/db.py` and the read-only external-source readers. Maintenance
that replaces a store file or migrates it takes `LOCK_EX | LOCK_NB` and fails with
`StoreBusyError` if any opener holds the lock. The seam is plain SQLite today; the optional
`store-encryption` change (row 6) adds SQLCipher behind this same call when the owner enables
encryption, so no caller changes. `secure_delete` and FTS5 `secure-delete` are plain SQLite
features that forget (2c) relies on whether or not the store is encrypted.

`vault_meta(key PK, value, created_at, updated_at)` holds store-wide settings; the seed step
writes a random `vault_id`. Row 2b adds `decision_key`, row 2c `forget_salt`. The `vault_` prefix
names the product's store, not encryption.

## Review responses (condensed)

- **New 7 (two revision owners).** D1: the registry column is the only revision.
- **Codex 7 (rebuild merges outside `execute_merge`).** D6: a rebuild never merges; a proposed
  join becomes a review candidate.
- **agy 20 (table categories).** D9.
- **Owner decision 2026-12-07 (no vault).** The maintenance lock, the one connection seam and
  `vault_meta` moved here from the former `vault-encryption-and-lock`; encryption itself became the
  optional, later `store-encryption` (row 6). No row before it depends on encryption.
- **Order review (Codex P1-6, agy 2, 7, 12).** `claim_allocations` and `claims.source_record_id`
  moved to 3a, which is their sole owner; explicit-target binding added (D3) for W1's restore;
  `PRAGMA user_version` runner added (D7); feed and staged rebuild split out to 1b.
