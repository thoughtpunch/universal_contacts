# Design: Vault security

## Context

All writes to the store go through `schemas.db.connect_user_store`, which returns a stdlib
`sqlite3.Connection`; read-only access uses `schemas.db.connect_readonly` (`mode=ro` URI,
also used for external source databases). Engine modules annotate `sqlite3.Connection` and
catch `sqlite3.*` errors, and `universal_contacts/__init__.py` installs beartype import hooks
that enforce those annotations at call time. `mcp_server.create_server` registers every tool
on `FastMCP` unless `read_only=True`. `correction_idempotency_keys` keys on a global
`idempotency_key`. Forget is a reversible tombstone on `persons`
(`storage.set_person_forgotten`), lost when a rebuild deletes `persons`.

## Decisions

### D1. One database backend type

`schemas/db.py` gains `DBConnection` (a `typing.Protocol` covering the methods we use, which
both `sqlite3.Connection` and `sqlcipher3.dbapi2.Connection` satisfy) and the tuples
`DB_ERROR`, `DB_OPERATIONAL_ERROR`, `DB_INTEGRITY_ERROR` containing the stdlib and
`sqlcipher3` classes. Every annotation of a vault connection and every `except sqlite3.*` in
vault code moves to these names. External source readers (`connect_readonly` on a provider's
own database) keep stdlib `sqlite3`. A test walks the AST of `src/` and fails on a
`sqlite3.Connection` annotation or `except sqlite3.` outside `schemas/db.py` and the provider
readers. The whole test suite also runs in an encrypted mode (`UC_TEST_ENCRYPTED=1`: on-disk
keyed stores in a temp dir), with beartype hooks on, as a required CI job.

### D2. Opening a store

```
connect_user_store(path, *, read_only=False) -> DBConnection
  ":memory:"                      → stdlib sqlite3 (tests)
  take maintenance lock SHARED    (D4); journal present → VaultMaintenanceError
  header == b"SQLite format 3\0"  → PlaintextStoreError (fix: ucontacts vault encrypt)
  key = vault_key.load(home)      (D3)
  conn = sqlcipher3.connect(path); PRAGMA key = "x'<hex>'"   -- raw key, no KDF
  PRAGMA temp_store = MEMORY; PRAGMA secure_delete = ON
  SELECT count(*) FROM sqlite_master                         -- wrong key fails here
  read_only → PRAGMA query_only = ON
```

Every SQLite file we write that holds person data opens through it: the people store, the
evaluation labels store, staging files, backups. A start-up check requires FTS5 with the
`secure-delete` option (SQLite ≥ 3.44 in the bundled build) and raises `VaultBuildError`
rather than falling back to `LIKE` search.

### D3. Key custody

One 32-byte raw key per data home (`UNIVERSAL_CONTACTS_HOME`), shared by every store in it.
Lookup: `UNIVERSAL_CONTACTS_DB_KEY_FILE` (a regular file owned by the user with no group or
other permission bits, containing 64 hex chars) if set; else keychain service
`universal-contacts`, account `vault:<absolute home>`. Neither → `VaultKeyError` naming both.
The key is never accepted as an argument or as an environment variable value, and is never
logged. There is no raw-key variable: if `UNIVERSAL_CONTACTS_DB_KEY` (or
`UNIVERSAL_CONTACTS_AGENT_TOKEN`) is set, startup fails with `VaultKeyError` (`AgentTokenError`)
naming the `_FILE` variable, so a generated config can never rely on it silently; `health --json` reports `key_source: file | keychain`. Headless agents (uvx, CI) use
the key file, which avoids keychain prompts for each new interpreter binary.
`vault init` creates the key; `vault key show --yes` prints it to a TTY only. Losing the key
loses the vault; each command that creates a key says so once.

### D4. Maintenance lock and `vault encrypt`

`<home>/db/.vault.lock`, `fcntl.flock`. Every vault opener holds `LOCK_SH` for the life of its
connection. `vault encrypt` takes `LOCK_EX | LOCK_NB`; if any opener holds the lock it fails
with `VaultBusyError` and changes nothing. Under the exclusive lock:

1. Open the plaintext store, `PRAGMA wal_checkpoint(TRUNCATE)` outside any transaction,
   confirm the WAL is empty, close.
2. Open again, `ATTACH` a staged file `people.db.encrypting` with the key,
   `SELECT sqlcipher_export('enc')`, `DETACH`, close.
3. Reopen the staged file alone with the key; verify `cipher_integrity_check` is empty,
   `integrity_check` is `ok`, the `sqlite_master` schema text equals the source's, and every
   table's row count matches; close; `fsync` it.
4. Write and `fsync` `people.db.encrypt-journal` (`{"step": "swap"}`); rename the plaintext to
   `people.db.plaintext-old`; rename the staged file to `people.db`; `fsync` the directory.
5. Delete `people.db.plaintext-old` (kept with mode 0600 under `--keep-plaintext`) and its
   `-wal`/`-shm`; delete the journal; `fsync` the directory.

Any opener that finds the journal refuses with `VaultMaintenanceError` ("run `ucontacts vault
encrypt` to finish"); a rerun resumes from the journal's step. A failure before step 4 leaves
the plaintext byte-for-byte unchanged and removes the staged file. The command lists, without
deleting, other files in the home that start with the plaintext header, and states that OS
snapshots are out of reach. An encrypted store makes it a no-op.

`vault backup [PATH]` holds `LOCK_SH`, copies with the SQLite backup API into a keyed staged
file, verifies it as in step 3, renames it into place (default
`<home>/backups/people-<UTC stamp>.db`, dir 0700, file 0600). Restore is a documented copy
under `LOCK_EX` (`vault encrypt`'s lock), followed by a new feed baseline for consumers.

### D5. Authorization matrix

Principals: `owner` (CLI and in-process API), `token:<token_id>` (MCP with an agent token),
`mcp-anonymous` (MCP without a token). The rows are exactly the families of the
`agent-mcp-surface-v1` catalogue; operations with no MCP tool have no MCP row and are CLI-only.

| Family (MCP tools) | CLI | MCP, default | `--allow-<family>` + token granting it | plus `--delegate-<family>` |
|---|---|---|---|---|
| `read` (`contacts_status`, `_resolve`, `_get`, `_compare`, `_history`, `_changes`, `_review`, `_guide`) | commit | commit | commit | — |
| `observe` (`contacts_observe`, `contacts_update`) | commit | commit (agent claims) | commit | — |
| `review` (`contacts_decide`) | commit | none | preview | commit, `agent_delegated` |
| `merge` (`contacts_merge`, `contacts_unmerge`) | commit | none | preview | commit, `agent_delegated` |
| `admin` (`contacts_forget`) | commit | none | preview | never |

CLI-only owner operations, never registered over MCP: set owner, import, export, promote,
unforget, `transfer-key`, rebuild and every `vault` command. A new MCP tool needs a family
here first; a test fails if the catalogue and this table disagree.

- `--allow-*` is the ceiling and a token must also grant the family; an `--allow-*` flag
  without a token refuses to start (`agent_token_required`). `--read-only` disables
  `observe`. Tools of families that are `none` are not registered.
- Every MCP call re-reads its token row: revoked or expired → `agent_token_revoked` /
  `agent_token_expired`, no effect; the server keeps serving `read`.
- An agent-delegated decision is recorded as `decided_by: agent_delegated` and stays
  undoable. Forget is never delegable and never committed over MCP.

### D5a. Decision tokens: one TTL, requester and committer bound separately

`vault.policy.DECISION_TTL = 24 hours` is the only expiry for a preview. `agent-mcp-surface-v1`'s
`pending_decisions.expires_at` and `agent-identity-api`'s preview both take it from here; the
engine's evidence-bound review token has no time expiry of its own (staleness is the revision
check). 24 hours lets the owner answer the next day; the revision binding stops a stale commit.

A decision token binds: vault ID, **`requested_by`** (the principal that previewed, e.g.
`token:<id>`), operation, canonical payload digest, the registry `contact_revision` of every
person involved, policy version and `expires_at`. The committer is a separate principal,
**`decided_by`**: `owner` via `ucontacts decide <token>`, or the requesting token itself under
delegation. Commit order:

1. the committer's authority under the matrix;
2. the requester's agent token is still valid (a revoked token's previews die with it);
3. a matching receipt (D7) → replay;
4. token signature, then known and unconsumed;
5. expiry;
6. payload digest, revisions and policy version.

The audit row and the receipt record both `requested_by` and `decided_by`.

### D5b. Error mapping (owned here; other changes import `vault.errors`)

| Condition | `code` | Class |
|---|---|---|
| `--allow-*` without a token | `agent_token_required` | `AgentTokenRequiredError` |
| token file fails permission check, unknown secret, raw-token variable set | `agent_token_invalid` | `AgentTokenError` |
| token revoked / expired | `agent_token_revoked` / `agent_token_expired` | `AgentTokenError` |
| `--delegate-admin` or any forget delegation | `never_delegable` | usage error |
| a principal commits what the matrix lets it only preview | `owner_decision_required` | `AuthorizationError` |
| decision token malformed or bad signature | `decision_invalid` | `DecisionTokenError` |
| decision token unknown or already consumed | `decision_unknown` | `DecisionTokenError` |
| decision token past `DECISION_TTL` | `decision_expired` | `DecisionTokenError` |
| a bound revision, payload or policy version changed | `stale_review` | `StaleDecisionError` |
| direct write with a stale `expected_revision` | `revision_conflict` | `RevisionConflictError` |
| same principal, operation and key, other digest | `idempotency_key_reused` | `IdempotencyError` |

No other code names these conditions; `review_token_invalid`/`review_token_expired` and
`token_revoked`/`token_expired` are retired in favour of the rows above. Every error carries
`user_action` and `fix_commands` from fixed templates (D10).

### D6. Agent tokens

`agent_tokens(token_id PK, name UNIQUE, secret_sha256, families_json, created_at, expires_at,
revoked_at, last_used_at, updated_at)`; the principal is `token:<token_id>`, so a revoked
name reused later is a different principal. `ucontacts vault token create --name N --family F…
[--expires 30d]` prints `uct_` + 43 base64url chars once. `mcp --token-file PATH` (or
`UNIVERSAL_CONTACTS_AGENT_TOKEN_FILE`) reads it; the file passes the same permission check as
the key file. An option value that starts with `uct_` is refused. SHA-256 without salt is
enough for a 256-bit random secret; comparison uses `hmac.compare_digest`. Configuration that
any tool generates (client configs, acceptance setups) references the key and the token only
by file: `UNIVERSAL_CONTACTS_DB_KEY_FILE` and `--token-file` / `UNIVERSAL_CONTACTS_AGENT_TOKEN_FILE`.

### D7. Operation receipts

```
operation_receipts(vault_id, principal, requested_by, operation, idempotency_key,
                   request_digest, receipt_json, committed_at, expires_at, created_at, updated_at,
                   PRIMARY KEY (vault_id, principal, operation, idempotency_key))
```

This is the **one** idempotency-receipt table in the store; `contact-facts-ledger`,
`agent-identity-api` and `agent-mcp-surface-v1` write and read receipts only through
`vault.receipts`. `principal` is the committing principal (`owner`, `token:<id>`); the receipt
also records `requested_by`. There is no `cli` principal.

On a write with an `idempotency_key`: (1) check authority (D5a steps 1–2); (2) look up the
receipt: same `request_digest` → return the stored receipt with `replayed: true` before any
freshness or stale-token check; different digest → `idempotency_key_reused`, no write;
(3) otherwise execute and store the receipt in the same transaction. Receipts expire after 30
days. **Migration:** every `correction_idempotency_keys` row was written by the in-process
owner API (`PeopleEngine.put_correction_idempotency`; no MCP or HTTP path calls it), so each
migrates with `principal = 'owner'`, `requested_by = 'owner'`, operation = its endpoint, and a
`request_digest` of `NULL`. A `NULL` digest keeps the old key-only rule for that row: an
owner retry with the same operation and key replays it, as before the upgrade, until it expires
with the other receipts after 30 days. The old table is then read-only and dropped in 1.0.0.

### D8. Audit log

```
audit_log(seq INTEGER PK AUTOINCREMENT, recorded_at, principal, surface, operation, family,
          phase, decided_by, outcome, error_code, person_ids_json, counts_json,
          created_at, updated_at)
  surface = cli | mcp | api ; phase = preview | commit ; outcome = ok | denied | error | conflict
```

`BEFORE UPDATE/DELETE` triggers abort. One row per write commit and per preview that mints a
token, written in the write's transaction (or its own on failure). `person_ids_json` holds
`person_id`s; `counts_json` integers. Arguments, names, identifier values and hashes of them
are never stored. Reads are not audited. `ucontacts vault audit --json --since SEQ`.

### D9. Forget

**Scope.** The lineage of F is F and every `person_id` whose redirect ends at F; its records
are their `person_records` rows (`stable-person-ids`).

**Key families.** `key_family(type)` maps every member of `EMAIL_FAMILY_IDENTIFIER_TYPES` to
`email`, every type whose normalized value is E.164 to `phone`, and any other type to itself;
it is the same equivalence `storage.lookup_identifier` uses for exact lookup.

**Tombstones.** `forget_tombstones(tombstone_id PK, person_id, kind, key_hmac, tenure_from,
tenure_to, exclusive, created_at, updated_at)`, `key_hmac = HMAC-SHA256(forget_salt,
family ":" normalized_value)` for `kind = key`, or of the record key for `kind = record`.
`forget_salt` (32 bytes) lives in `vault_meta(key PK, value, created_at, updated_at)`. One key
tombstone per identifier interval the lineage held, with that interval as tenure (open if F
held it at forget time); `exclusive` is false when another live person held the same family
value during an overlapping interval. One record tombstone per lineage record.

**Block, at every ingest path** (sync, import, activation, replay, observe), one function:

1. The record's key matches a record tombstone → suppressed (also covers name-only records
   seen before).
2. Else, for a hard key with a key tombstone whose tenure contains the observation time:
   - the record is attributable to a live person (its record key is a member of that person,
     or it carries another hard key that person currently holds) → proceeds for that person;
   - else if the tombstone is `exclusive` → suppressed, counted `dropped_forgotten`;
   - else (a shared value, unattributed) → held for owner review without naming F.
3. Observations after a closed tenure (the value moved to someone else) proceed normally. An
   open exclusive block is released only by an owner transfer of the value to a named person
   (`ucontacts transfer-key`, which closes the tenure at the transfer time).

**Erase** in one transaction, through a registry `FORGET_PURGERS` that every store holding
person-scoped rows must join (a test fails on a table with a person column that no purger
covers). This change lands second, before `contact-facts-ledger`; that change registers the
purger for `claims` and uses `vault.receipts`, so the erase list below names its tables too:

- delete the lineage's `identifiers` rows (never another holder's), `name_variants`,
  `name_candidates`, `persons_fts` rows, claims about the lineage, the relationship value of
  other people's claims that reference the lineage, findings and directory cards of lineage
  records with their projection state, review candidates, `soft_match_log` and
  `family_candidate_suggestions` naming the lineage, `phone_enrichment` and key-bound
  `merge_veto` rows for exclusive values, and operation receipts naming the lineage;
- scrub: `persons.preferred_name = ''`, `birth_year = NULL`; `merge_log` snapshot columns
  `NULL` and `reason = 'scrubbed by forget'`; `corrections` values `NULL` and the same
  reason; `person_records.record_key` replaced by `fgt:<hmac>`;
- keep: registry row (`forgotten`), row skeletons, `veto_pairs`, tombstones, audit and feed.

**Stores in other files** (today only `eval/labels.db`) cannot share that transaction:
SQLite in WAL mode commits attached databases atomically only one file at a time. They are
purged through a durable job:

```
forget_jobs(job_id PK, person_id, store, label_keys_json, created_at, updated_at)  -- people.db
```

1. Before the erase, read the labels store's salt and compute the HMACs of the lineage's
   record keys as that store keys them (no plaintext leaves either store).
2. In the erase transaction above, insert one `forget_jobs` row per external store with those
   HMACs.
3. In one labels-store transaction, delete every label with either key in the set, recompute
   the `derived` transitive labels, and checkpoint.
4. Delete the job row.

A crash before step 2 leaves nothing forgotten; after step 2 the job is pending. Recovery:
every opener of an external store and `ucontacts health` run pending jobs for that store
(steps 3–4, idempotent) before the store serves anything; a job that fails leaves the store
refusing reads with `ForgetPendingError` (`fix_commands: ["ucontacts vault forget-resume"]`).
An external store joins `FORGET_PURGERS` with `kind = external` and must implement step 3.

Then `PRAGMA wal_checkpoint(TRUNCATE)` on every touched file. With `secure_delete = ON` and FTS5 `secure-delete`,
freed pages and index segments no longer hold the values. Forget reports the number of files
in the backup directory; copies outside the vault are out of reach.

**Boundary.** A record never seen before that carries only a name of a forgotten person
matches no tombstone and is ingested like any new record (names are not tombstoned because
they collide between people). The forget preview and docs state this.

**Privacy promise, scoped.** After forget, every lookup (`resolve_person_id`, identifier
lookup, search, the MCP read tools) answers a forgotten value or ID exactly like an unknown one.
The feed (`forgotten` event) and baseline (`status: forgotten`) still carry the opaque retired
`person_id`, and the audit log keeps it; they hold no name, value or reason.

**Unforget** (CLI only) deletes the lineage's tombstones; nothing is restored and the
`person_id` stays retired.

**Existing reversible tombstones** keep their current suppression until the owner runs
`ucontacts vault forget-migrate --yes` (with `--dry-run` counts first), which applies this
erasure to each; `health` reports how many are pending.

### D9a. Table categories and reset behaviour

Each new table has `created_at` and `updated_at` and a `PeopleDB.TABLE_CATEGORIES` entry.
`reset_identity_projection()` and the staged rebuild touch none of them.

| Table | Category | On reset / rebuild | Other removal |
|---|---|---|---|
| `agent_tokens` | `STATE_META` | kept | never deleted; revoke sets `revoked_at` |
| `operation_receipts` | `STATE_META` | kept | pruned after 30 days; forget deletes the lineage's |
| `audit_log` | `LOG_APPEND` | kept | never (triggers) |
| `forget_tombstones` | `STATE_META` | kept | unforget deletes the lineage's |
| `vault_meta` | `STATE_META` | kept | never |
| `forget_jobs` | `STATE_META` | kept | deleted when the job completes |

The labels store's own tables are categorized by `identity-eval-and-calibration`.

### D10. Error text

`review.error_payload` builds `message` and `user_action` from fixed templates and IDs; no
contact-supplied text is interpolated. The `content_warning` field on results is specified by
`agent-mcp-surface-v1`.

## Review responses

- **Codex 4/5, agy 8 (forget leaks and over-reach).** Adopted as D9: record- and tenure-scoped
  tombstones over key families, a purger registry with a coverage test, FTS and WAL erasure,
  and a stated boundary for unseen name-only records. Anchors no longer hold email or phone
  values (`stable-person-ids` membership is by record key).
- **Codex 8, agy 7 (migration race; sqlcipher3 is not a drop-in).** Adopted as D1 and D4.
- **Codex 12, agy 6 and 15 (authorization, retries).** Adopted as D5–D7. agy 15 proposed a
  composite key on `correction_idempotency_keys`; we use a new receipts table keyed by vault,
  principal, operation and key instead, because the old rows have no principal.
- **agy 6(c) (MCP `unforget`).** Removed: unforget is CLI only.
- **agy 16 (headless key, eval store).** Adopted: key file; the labels store is encrypted.
- **agy 29(c) (`user_version` never set).** Correct; verification compares schema text.
- **Codex 26 (`content_notice`).** Removed here; the field is `content_warning`, owned by MCP.
- **Round 2 (verify review).** New 10: D5a sets the one TTL (24 hours) and binds requester and
  committer separately; D5b is the one error mapping; D7 is the one receipt table with migrated
  principal `owner`. 15: file references only, raw variables refused. PARTIAL 4: D9 purges the
  labels store through `forget_jobs` with recovery. agy 8: D9 scopes the promise to lookup.
  agy 6: D5 rows follow the MCP catalogue; set owner, import, promote and unforget have no MCP
  row. agy 20: D9a.
- **Rejected: agy 8's alternative of hiding or expiring `forgotten` events.** Downstream
  stores need the event to erase their own rows; it carries only an opaque ID (see
  `stable-person-ids` design, Review responses).
