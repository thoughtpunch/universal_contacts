# Design: Forget erasure

## Context

Forget today stamps `persons.forgotten_at` (`storage.set_person_forgotten`) and suppresses
lookups; the values stay and a rebuild drops the stamp. After rows 1a and 2b there is a
registry with `forgotten` status and `person_records`, the one store connection `connect_store`
with `secure_delete` and FTS5 `secure-delete`, `vault_meta`, `pending_decisions` and
`operation_receipts`. Erasure works the same whether or not the optional row 6 later encrypts the
store. This change's capability is `forget`; the former `vault-security` capability name is not
used.

## Decisions

### D1. Scope and key families

The lineage of F is F and every `person_id` whose redirect ends at F; its records are their
`person_records` rows. `key_family(type)` maps every member of `EMAIL_FAMILY_IDENTIFIER_TYPES` to
`email`, every type whose normalized value is E.164 to `phone`, and any other type to itself — the
same equivalence `storage.lookup_identifier` uses.

### D2. Tombstones

```
forget_tombstones(tombstone_id PK, person_id, kind, key_hmac, tenure_from, tenure_to, exclusive,
                  created_at, updated_at)        kind ∈ key | record
```

`key_hmac = HMAC-SHA256(forget_salt, family ":" normalized_value)` for `key`, or of the record key
for `record`. `forget_salt` (32 bytes) is a `vault_meta` row. One key tombstone per identifier
interval the lineage held, with that interval as tenure (open if held at forget time);
`exclusive` is false when another live person held the same family value during an overlapping
interval. One record tombstone per lineage record.

### D3. Block, at every ingest path

`forget.block(record)`, one function called by sync, import, activation, replay and observe:

1. The record key matches a record tombstone → suppressed (covers name-only records seen before).
2. Else, for a hard key with a key tombstone whose tenure contains the observation time:
   attributable to a live person (its record key is a member, or it carries another hard key that
   person currently holds) → proceeds for that person; else `exclusive` → suppressed, counted
   `dropped_forgotten`; else (shared, unattributed) → held for owner review without naming F.
3. Observations after a closed tenure proceed normally. An open exclusive block is released only by
   `ucontacts transfer-key` to a named person, which closes the tenure at the transfer time.

### D4. Erase

One transaction, through `FORGET_PURGERS`, a registry every table with a person column must join
(a test fails on an uncovered table). This change registers purgers for the tables that exist when
it lands; later rows register their own in the same change that creates the table (3a `claims` and
`claim_allocations`, 7b derived indexes, W3 push archives):

- delete: the lineage's `identifiers` rows (never another holder's), `name_variants`,
  `name_candidates`, `persons_fts` rows, findings and directory cards of lineage records with
  their projection state, review candidates, `soft_match_log` and `family_candidate_suggestions`
  naming the lineage, `phone_enrichment` and key-bound `merge_veto` rows for exclusive values,
  `operation_receipts` and `pending_decisions` naming the lineage;
- scrub: `persons.preferred_name = ''`, `birth_year = NULL`; `merge_log` snapshot columns `NULL`
  and `reason = 'scrubbed by forget'` (those merges are no longer undoable); `corrections` values
  `NULL` with the same reason; `person_records.record_key` replaced by `fgt:<hmac>`;
- keep: registry row (`forgotten`, via row 1a), row skeletons, `veto_pairs`, tombstones, audit.

Then `PRAGMA wal_checkpoint(TRUNCATE)` on every touched file. With `secure_delete = ON` and FTS5
`secure-delete`, freed pages and index segments no longer hold the values. Forget reports the
number of files in the backup directory.

### D5. External stores: generic `forget_jobs`

SQLite in WAL mode commits attached databases atomically only one file at a time, so a vault store
in another file is purged through a durable job:

```
forget_jobs(job_id PK, person_id, store, keys_json, attempts, last_error_code,
            created_at, updated_at)                  -- in people.db
```

An external store joins `FORGET_PURGERS` with `kind = external` by implementing
`ExternalForgetStore`: `name`; `keys_for(record_keys) -> list[str]` (its own salted keys, computed
before the erase so no plaintext leaves either store); `purge(conn, keys)` (idempotent, in one
transaction of its own file, opened through `connect_store`).

1. Before the erase, call `keys_for` for each registered external store.
2. In the erase transaction, insert one job per store with those keys.
3. Run `purge`, checkpoint, delete the job row.

A crash before step 2 leaves nothing forgotten; after it the job is pending. Every opener of an
external store and `ucontacts health` run pending jobs for that store before it serves anything;
a job that fails leaves the store refusing reads with `ForgetPendingError`
(`fix_commands: ["ucontacts vault forget-resume"]`). This change tests the protocol with a fake
store in `testing/`; `owner-gold-set-audit` (8b) registers the labels store.

### D6. Boundaries and promise

A record never seen before that carries only a forgotten person's name matches no tombstone and is
ingested like any new record; the forget preview and docs say so. After forget, every lookup
answers a forgotten value or ID exactly like an unknown one. The feed and baseline (row 1b) and
the audit log keep the opaque retired `person_id` and nothing else.

### D7. Unforget and old tombstones

`unforget` (CLI-only, 2b's `CLI_ONLY`) deletes the lineage's tombstones; nothing is restored and
the `person_id` stays retired. Existing reversible tombstones keep their suppression until the
owner runs `ucontacts vault forget-migrate --yes` (`--dry-run` counts first); `health` reports
how many are pending.

### D8. Table categories

| Table | Category | On reset / rebuild | Other removal |
|---|---|---|---|
| `forget_tombstones` | `STATE_META` | kept | unforget deletes the lineage's |
| `forget_jobs` | `STATE_META` | kept | deleted when the job completes |

`forget_salt` is a `vault_meta` row (1a's table).

## Review responses (condensed)

- **Codex 4/5, agy 8 (forget leaks and over-reach).** D2–D4: record- and tenure-scoped tombstones
  over key families, a purger registry with a coverage test, FTS and WAL erasure, a stated
  boundary for unseen name-only records. Record keys hold no email or phone value (row 1a).
- **PARTIAL 4 (labels store).** D5, now generic.
- **agy 8 (privacy promise).** D6 scopes it to lookup. Rejected: hiding or expiring `forgotten`
  events; downstream stores need them, and they carry only an opaque ID.
- **Order review (agy 3, 11, 12, 13; Codex P1-6).** No forward dependency on 8b: the external-store
  protocol is generic and tested with a fake store, and 8b adopts `forget_jobs`,
  `ForgetPendingError` and `vault forget-resume`. 3a registers its own `claims` and
  `claim_allocations` purgers; W3 and 7b likewise. The duplicate "Retention and migration"
  scenario is gone (receipts moved to 2b). Missing `universal-schema` and `export` MODIFIED
  deltas added.
