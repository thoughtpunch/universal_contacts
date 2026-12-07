## ADDED Requirements

### Requirement: Encrypted stores by default
Every on-disk SQLite file the package writes that holds person data (the people store, the evaluation labels store, staging files and backups) SHALL be opened only through `schemas.db.connect_user_store`, which SHALL open it with SQLCipher under the vault key and SHALL refuse a plaintext file.

#### Scenario: New store is encrypted
- **WHEN** the engine initializes a store path that does not exist
- **THEN** the file does not begin with `SQLite format 3\0`, stdlib `sqlite3` cannot read it, and it opens with the vault key and passes `PRAGMA cipher_integrity_check`

#### Scenario: Plaintext store fails closed
- **WHEN** `connect_user_store` is given a file that begins with `SQLite format 3\0`
- **THEN** it raises `PlaintextStoreError` whose `details.fix_commands` contains `ucontacts vault encrypt`, and opens no connection

#### Scenario: Wrong or missing key
- **WHEN** no key is found or the key does not decrypt the file
- **THEN** `VaultKeyError` is raised before any table is read, naming where the key was looked for, and no part of any key appears in the error or the logs

#### Scenario: Connection settings and read-only access
- **WHEN** a vault connection is opened
- **THEN** `temp_store` is `MEMORY` and `secure_delete` is `ON`; with `read_only=True` any write raises; `:memory:` stores open with stdlib `sqlite3` unencrypted

#### Scenario: Required build features
- **WHEN** the bundled SQLCipher lacks FTS5 or FTS5 `secure-delete`
- **THEN** initialization raises `VaultBuildError` instead of falling back to `LIKE` search

### Requirement: One database backend type
Vault code SHALL type connections as `schemas.db.DBConnection` and catch database errors through `DB_ERROR`, `DB_OPERATIONAL_ERROR` and `DB_INTEGRITY_ERROR`, so stdlib and SQLCipher connections pass runtime type checking and error handling alike.

#### Scenario: Static gate
- **WHEN** the test suite runs
- **THEN** an AST check fails on any `sqlite3.Connection` annotation or `except sqlite3.` clause in `src/` outside `schemas/db.py` and the provider readers of external source databases

#### Scenario: Encrypted test mode
- **WHEN** the suite runs with `UC_TEST_ENCRYPTED=1`
- **THEN** every test that uses an on-disk store uses a keyed SQLCipher store with beartype hooks installed, and the suite passes

### Requirement: Vault key custody
The vault key SHALL be 32 random bytes per data home, used as a raw SQLCipher key, read from the file named by `UNIVERSAL_CONTACTS_DB_KEY_FILE` or else from the OS keychain, and SHALL never be accepted as an argument or environment variable value, logged, or stored in a vault.

#### Scenario: Key creation
- **WHEN** `ucontacts vault init` runs, or a first store is created, with no key
- **THEN** 32 bytes from `secrets.token_bytes` are written to the keychain item (service `universal-contacts`, account `vault:<absolute home>`), or to nothing if a key file is configured, and the output says once that losing the key loses the vault
- **AND** if the keychain cannot be written, a typed error tells the owner to create a key file, and no store is created

#### Scenario: Key file permissions
- **WHEN** the key file is not a regular file owned by the user, has any group or other permission bit, or does not hold 64 hex characters
- **THEN** `VaultKeyError` is raised and no store is opened

#### Scenario: References by file only
- **WHEN** `UNIVERSAL_CONTACTS_DB_KEY` or `UNIVERSAL_CONTACTS_AGENT_TOKEN` is set in the environment
- **THEN** startup fails with `VaultKeyError` or `AgentTokenError` naming `UNIVERSAL_CONTACTS_DB_KEY_FILE` or `UNIVERSAL_CONTACTS_AGENT_TOKEN_FILE`, and no store is opened
- **AND** every configuration the tool generates references the key and the agent token only through those file variables or `--token-file`

#### Scenario: Reporting and showing
- **WHEN** the owner runs `health --json`, or `vault key show --yes`
- **THEN** `health` reports `key_source` as `file` or `keychain` with no key material, and `key show` prints the key only when stdout is a terminal

### Requirement: Maintenance lock
Every vault opener SHALL hold a shared cross-process lock on `<home>/db/.vault.lock` for the life of its connection, and maintenance that replaces a store file SHALL take that lock exclusively or fail.

#### Scenario: Maintenance while the vault is open
- **WHEN** `ucontacts vault encrypt` runs while an MCP server, a CLI command or the evaluation runner holds a connection
- **THEN** it fails with `VaultBusyError` naming the step, and nothing changes

#### Scenario: Opening during maintenance
- **WHEN** an opener starts while maintenance holds the exclusive lock, or finds an unfinished `people.db.encrypt-journal`
- **THEN** it raises `VaultMaintenanceError` telling the owner to finish with `ucontacts vault encrypt`

### Requirement: One-command plaintext migration
`ucontacts vault encrypt` SHALL convert a plaintext store into an encrypted store at the same path under the exclusive maintenance lock, with staged export, verification, durable rename and recovery.

#### Scenario: Successful migration
- **WHEN** the owner runs `vault encrypt` on a plaintext store no process holds
- **THEN** the WAL is checkpointed and empty before export, the encrypted store at the same path has the same schema text and per-table row counts and passes `integrity_check` and `cipher_integrity_check`, and the plaintext file and its `-wal` and `-shm` no longer exist
- **AND** with `--keep-plaintext` the plaintext copy is kept as `people.db.plaintext-old` with mode 0600 and named in the output

#### Scenario: Failure before the swap
- **WHEN** export or verification fails, or the process stops before the journal is written
- **THEN** the plaintext store is byte-for-byte unchanged, the staged file is removed, and the command exits non-zero with a typed error

#### Scenario: Crash during the swap
- **WHEN** the process stops after the journal is written and before it is deleted
- **THEN** openers refuse with `VaultMaintenanceError`, and the next `vault encrypt` completes the swap from the journal and leaves exactly one encrypted `people.db`

#### Scenario: Other plaintext copies and repeat runs
- **WHEN** the home holds other files beginning with `SQLite format 3\0`, or the store is already encrypted
- **THEN** the command lists those paths without deleting them and states that OS snapshots are out of reach; on an encrypted store it changes nothing and exits 0

### Requirement: Backups stay encrypted
`ucontacts vault backup [PATH]` SHALL write a verified encrypted copy, and no command or document SHALL suggest a plaintext backup.

#### Scenario: Taking a backup
- **WHEN** the owner runs `vault backup` with no path
- **THEN** a file is written to `<home>/backups/people-<UTC stamp>.db` with mode 0600 in a 0700 directory; it opens with the vault key and has the source's row counts; it does not begin with `SQLite format 3\0`

#### Scenario: Snapshot hints
- **WHEN** any command prints a snapshot hint before a write
- **THEN** the hint names `ucontacts vault backup`, never `sqlite3 … .backup`

### Requirement: Authorization matrix
One policy SHALL decide, for each family (`read`, `observe`, `review`, `merge`, `admin`) and surface (CLI, MCP), whether a principal may commit, only preview, or neither, and every write path SHALL consult it. Its MCP rows SHALL be exactly the families of the `agent-mcp-surface-v1` catalogue, and an operation with no MCP tool SHALL have no MCP row.

#### Scenario: Default MCP server
- **WHEN** `ucontacts mcp` starts with no flags and no token
- **THEN** `read` and `observe` tools commit (observe values become `agent` claims), and no `review`, `merge` or `admin` tool appears in `tools/list` or can be called

#### Scenario: Elevated families need a flag and a token
- **WHEN** the server starts with `--allow-merge` and a token granting `merge`
- **THEN** `merge` tools are listed and return previews only; the owner commits a preview with `ucontacts decide <token>`
- **AND** `--allow-merge` without a token, or with a token that does not grant `merge`, refuses to start with `AgentTokenRequiredError`

#### Scenario: Delegation
- **WHEN** the server also has `--delegate-merge`
- **THEN** a `merge` call commits directly, the decision is recorded with `decided_by = "agent_delegated"`, and it remains undoable
- **AND** no delegation flag exists for `admin`; forget and unforget are never committed over MCP, and unforget is never even previewed there

#### Scenario: Matrix follows the catalogue
- **WHEN** the test suite compares the matrix with the MCP tool catalogue
- **THEN** every catalogue tool maps to one matrix family, `admin` over MCP covers only `contacts_forget`, and set owner, import, export, promote and unforget have no MCP row and no tool

#### Scenario: Preview tokens bind the operation
- **WHEN** a decision token is committed after any involved person's registry `contact_revision` changed, after `DECISION_TTL` (24 hours), with another payload, or under another policy version
- **THEN** the commit is refused with `stale_review` or `decision_expired` and nothing is written

#### Scenario: One TTL
- **WHEN** any surface mints a preview or a pending decision
- **THEN** its expiry is `vault.policy.DECISION_TTL` (24 hours) and no other constant sets a preview expiry

#### Scenario: Requester and committer are bound separately
- **WHEN** an agent with token T previews a merge and the owner commits it with `ucontacts decide <token>`
- **THEN** the token binds `requested_by = "token:<T id>"`, the commit runs as `decided_by = "owner"`, the audit row and the receipt record both, and the commit order is committer authority, requester token validity, receipt replay, token signature and state, expiry, then payload and revisions
- **AND** if T was revoked before the owner commits, the commit fails with `agent_token_revoked` and writes nothing

#### Scenario: One error mapping
- **WHEN** any change raises an authorization, agent-token, decision-token, revision or idempotency error
- **THEN** its `code` is one of `agent_token_required`, `agent_token_invalid`, `agent_token_revoked`, `agent_token_expired`, `never_delegable`, `owner_decision_required`, `decision_invalid`, `decision_unknown`, `decision_expired`, `stale_review`, `revision_conflict` or `idempotency_key_reused`, taken from `vault.errors`

#### Scenario: Token re-checked on every call
- **WHEN** a token is revoked or expires while its server is running
- **THEN** the next preview or commit it authorizes fails with `agent_token_revoked` or `agent_token_expired` and writes nothing, and `read` tools keep working

### Requirement: Scoped agent tokens
Agent tokens SHALL be created by the owner with a name, families and an optional expiry, shown once, stored only as SHA-256, and presented to MCP only through a permission-checked file.

#### Scenario: Create, list, revoke
- **WHEN** the owner runs `vault token create --name hermes --family review`, `vault token list --json` and `vault token revoke hermes`
- **THEN** a secret `uct_` + 43 base64url characters is printed once; the list shows names, families, timestamps and status, never the hash or secret; after revocation the token authorizes nothing

#### Scenario: Presenting a token
- **WHEN** `mcp --token-file PATH` or `UNIVERSAL_CONTACTS_AGENT_TOKEN_FILE=PATH` is used with a file that fails the key-file permission rules or holds an unknown secret
- **THEN** the server raises `AgentTokenError` and exits non-zero before serving
- **AND** any CLI option value starting with `uct_` is refused with a message to use a file

### Requirement: Operation receipts
Writes that carry an `idempotency_key` SHALL store a receipt in the store's one receipt table, `operation_receipts`, keyed by vault, committing principal, operation and key, recording `requested_by`, and a retry SHALL be answered from it after the authority check and before any freshness check.

#### Scenario: Matching retry
- **WHEN** the same principal repeats an operation with the same key and the same request digest after the first commit
- **THEN** authority is checked first, then the stored receipt is returned with `replayed: true`, even if the preview token has since expired or a revision changed, and nothing is written again

#### Scenario: Reused key
- **WHEN** the same principal sends the same operation and key with a different request digest
- **THEN** the call fails with `idempotency_key_reused` and writes nothing

#### Scenario: Keys are scoped
- **WHEN** two principals, or two operations, use the same key string
- **THEN** each gets its own receipt and neither sees the other's

#### Scenario: Retention and migration
- **WHEN** a receipt is older than 30 days, or the store is upgraded
- **THEN** expired receipts are deleted, and each existing `correction_idempotency_keys` row is copied with `principal = "owner"`, `requested_by = "owner"`, operation = its endpoint and a `NULL` digest that replays on key match only for the owner and that operation

#### Scenario: One receipt table
- **WHEN** any change stores or looks up an idempotency receipt
- **THEN** it goes through `vault.receipts` into `operation_receipts`, and no other table in the store holds receipts once the old table is dropped

#### Scenario: Retention and migration
- **WHEN** a receipt is older than 30 days, or the store is upgraded
- **THEN** expired receipts are deleted, and existing `correction_idempotency_keys` rows are copied with principal `owner` and operation = their endpoint

### Requirement: Append-only write audit log
Every commit of a write, and every preview that mints a token, SHALL append one `audit_log` row recording principal, surface, operation, family, phase, `decided_by`, outcome, error code, `person_id`s and counts, with no personal data.

#### Scenario: Recorded rows
- **WHEN** MCP principal `hermes` previews a merge, the owner commits it with `ucontacts decide`, and a later CLI merge fails on a veto
- **THEN** three rows exist: (`hermes`, `mcp`, `merge`, phase `preview`, `ok`), (`owner`, `cli`, `merge`, phase `commit`, `decided_by` `owner`, `ok`, both `person_id`s), and (`owner`, `cli`, `merge`, `commit`, `conflict`, its error code)

#### Scenario: No personal data
- **WHEN** the log is read after a session with synthetic names, emails and phone numbers
- **THEN** no column contains any of those strings, a substring of three or more characters of them, or their SHA-256

#### Scenario: Immutable
- **WHEN** any statement updates or deletes an `audit_log` row
- **THEN** a trigger aborts it

### Requirement: Forget tombstones
Forget tombstones SHALL hold only HMAC-SHA256 values under a per-vault `forget_salt`, over lookup-equivalent key families and record keys, with the tenure of each value, and SHALL survive every rebuild.

#### Scenario: Tombstones hold no plaintext
- **WHEN** `forget_tombstones` and `vault_meta` are read
- **THEN** they contain no identifier value, record key or name, and the same value hashes differently under two vaults' salts

#### Scenario: Key families
- **WHEN** a forgotten person held `alice@example.com` as `email` and a later record carries the same address as `calendar_email`
- **THEN** the later record matches the same tombstone

#### Scenario: Survives rebuild
- **WHEN** a person is forgotten, the store is rebuilt, and the same source is imported again
- **THEN** no person holds any forgotten value and `is_forgotten_identifier()` is true for each

### Requirement: Forget reaches stores in other files
Forget SHALL purge person data held in vault stores outside `people.db`, currently `eval/labels.db`, through a durable `forget_jobs` row written in the forget transaction, and SHALL complete a pending job before that store serves anything.

#### Scenario: Labels purged with the forget
- **WHEN** the owner forgets a person whose records appear in owner gold labels
- **THEN** the forget transaction records a `forget_jobs` row holding only the labels store's HMACs of the lineage's record keys, one labels-store transaction deletes every label with either key in the set and recomputes derived labels, and the job row is deleted

#### Scenario: Crash between the two stores
- **WHEN** the process dies after the forget transaction commits and before the labels purge commits
- **THEN** the next opener of the labels store, or `ucontacts health`, runs the pending job before any read, and if the job fails the labels store refuses reads with `ForgetPendingError` whose `fix_commands` name `ucontacts vault forget-resume`

#### Scenario: Crash before the forget commits
- **WHEN** the process dies before the forget transaction commits
- **THEN** neither store has changed

### Requirement: Vault tables are categorized
Every table this change adds SHALL have `created_at` and `updated_at`, a `PeopleDB.TABLE_CATEGORIES` entry, and a stated reset behaviour.

#### Scenario: Categories and reset
- **WHEN** `assert_table_categories` runs and then `reset_identity_projection()` runs
- **THEN** `agent_tokens`, `operation_receipts`, `forget_tombstones`, `vault_meta` and `forget_jobs` are `STATE_META`, `audit_log` is `LOG_APPEND`, and reset leaves every row of all six unchanged

### Requirement: Error text carries no contact data
Domain errors on every surface SHALL build `message` and `user_action` from fixed templates and IDs only.

#### Scenario: Instruction-like name
- **WHEN** a tool fails while handling a person whose synthetic name contains an instruction-like string
- **THEN** neither `message` nor `details.user_action` contains that name or any identifier value

### Requirement: No network listener
The MCP server SHALL serve over stdio only and SHALL open no listening socket in 1.0.

#### Scenario: Starting the server
- **WHEN** `ucontacts mcp` starts in any mode
- **THEN** the process has no listening TCP or UDP socket
