## ADDED Requirements

### Requirement: Encrypted store by default
The store SHALL be opened only through `schemas.db.connect_user_store`, which SHALL open every on-disk store with SQLCipher and SHALL refuse to open a plaintext on-disk store.

#### Scenario: New store is encrypted
- **WHEN** the engine initializes a store path that does not exist
- **THEN** the created file does not begin with the bytes `SQLite format 3\0`, it cannot be read by stdlib `sqlite3`, and it opens and passes `PRAGMA cipher_integrity_check` with the vault key

#### Scenario: Plaintext store fails closed
- **WHEN** `connect_user_store` is given an existing file that begins with `SQLite format 3\0`
- **THEN** it raises `PlaintextStoreError` with `details.fix_commands` containing `universal-contacts vault encrypt`, opens no connection, and writes nothing

#### Scenario: Wrong or missing key
- **WHEN** no key is found, or the key does not decrypt the store
- **THEN** `VaultKeyError` is raised before any table is read, its `user_action` names the env var and the keychain item it looked for, and neither the key nor any part of it appears in the error or the logs

#### Scenario: Temporary data stays inside the cipher boundary
- **WHEN** a connection is opened
- **THEN** `PRAGMA temp_store` is `MEMORY`, the WAL file of an open store does not contain the plaintext of a synthetic marker value inserted in the test, and an in-memory store (`:memory:`) is opened unencrypted

#### Scenario: Search index is available under encryption
- **WHEN** an encrypted store is initialized
- **THEN** `persons_fts` is created with FTS5, or initialization raises `VaultBuildError` instead of falling back to `LIKE` search

### Requirement: Vault key custody
The vault key SHALL be 32 random bytes used as a raw SQLCipher key, read from `UNIVERSAL_CONTACTS_DB_KEY` when set and otherwise from the OS keychain through `keyring`, and SHALL never be written to the store, logs, argv or error text.

#### Scenario: Key creation
- **WHEN** a new store is created or `vault encrypt` runs and no key exists
- **THEN** 32 bytes from `secrets.token_bytes` are stored in the keychain item with service `universal-contacts` and account `db:<absolute store path>`, unless `UNIVERSAL_CONTACTS_DB_KEY` is set, and the command states once that losing the key loses the store
- **AND** if the keychain cannot be written, a typed error tells the owner to set `UNIVERSAL_CONTACTS_DB_KEY` and nothing is created

#### Scenario: Lookup order and reporting
- **WHEN** both the env var and a keychain item exist
- **THEN** the env var is used, and `health --json` reports `key_source: "env"` and no key material

#### Scenario: Showing the key for safekeeping
- **WHEN** the owner runs `vault key show --yes` with stdout attached to a terminal
- **THEN** the key is printed as hex; with stdout not a terminal the command refuses and prints nothing secret

### Requirement: One-command plaintext migration
`universal-contacts vault encrypt` SHALL convert a plaintext store into an encrypted store at the same path with all data intact, atomically, and SHALL remove the plaintext copy unless told to keep it.

#### Scenario: Successful migration
- **WHEN** the owner runs `vault encrypt` on a plaintext store that no other process holds
- **THEN** the store at the same path is encrypted, every table in `sqlite_master` has the same row count as before, `user_version` is unchanged, `PRAGMA integrity_check` is `ok`, and the plaintext file and its `-wal` and `-shm` files no longer exist
- **AND** with `--keep-plaintext` the plaintext copy is kept as `people.db.plaintext` with mode 0600 and the output names it

#### Scenario: Interrupted or failed migration leaves the original
- **WHEN** the export or verification step fails, or the process stops before the final rename
- **THEN** the original plaintext store is byte-for-byte unchanged, the command exits non-zero with a typed error, and a later run removes the leftover temporary file and retries

#### Scenario: Other plaintext copies are reported
- **WHEN** the data directory holds other files that begin with `SQLite format 3\0`
- **THEN** the command lists their paths, does not delete them, and states that OS backups and snapshots are outside its reach

#### Scenario: Already encrypted
- **WHEN** `vault encrypt` runs on an encrypted store
- **THEN** it changes nothing and exits 0

#### Scenario: Store in use
- **WHEN** another process holds a lock on the store
- **THEN** the command fails with a typed error naming the step and changes nothing

### Requirement: Backups stay encrypted
`universal-contacts vault backup [PATH]` SHALL write a verified encrypted copy of the store, and no command or message SHALL suggest a plaintext backup.

#### Scenario: Taking a backup
- **WHEN** the owner runs `vault backup` with no path
- **THEN** a file is written to `<data dir>/backups/people-<UTC stamp>.db` with mode 0600 in a 0700 directory, it does not begin with `SQLite format 3\0`, it opens with the vault key, and its table row counts equal the source's

#### Scenario: Snapshot hints
- **WHEN** any command prints a snapshot hint before a write
- **THEN** the hint names `universal-contacts vault backup`, never `sqlite3 … .backup`

### Requirement: MCP write families
Every MCP tool SHALL belong to exactly one family (`read`, `observe`, `review`, `merge`, `admin`), and the server SHALL register only the tools of enabled families, so that a disabled tool is absent from `tools/list` and fails as an unknown tool.

#### Scenario: Default server
- **WHEN** `universal-contacts mcp` starts with no token file
- **THEN** `tools/list` contains exactly the `read` and `observe` tools

#### Scenario: Read-only server
- **WHEN** it starts with `--read-only`
- **THEN** `tools/list` contains exactly the `read` tools

#### Scenario: Token enables families
- **WHEN** it starts with `--token-file` for a valid token whose families are `review` and `merge`
- **THEN** `tools/list` contains the `read`, `review` and `merge` tools and no `observe` or `admin` tool

#### Scenario: Calling a disabled tool
- **WHEN** a client calls `merge_people` on a server where `merge` is not enabled
- **THEN** the call fails as an unknown tool, the store is unchanged, and no audit row is written

#### Scenario: Every tool has a family
- **WHEN** the test suite builds the server with every family enabled
- **THEN** each registered tool name appears in the family table exactly once, and an unmapped tool fails the test

### Requirement: Scoped agent tokens
Agent tokens SHALL be created by the owner with a name, a set of families and an optional expiry, SHALL be shown once and stored only as a SHA-256 hash, and SHALL be presented to the MCP server only through a permission-restricted file.

#### Scenario: Creating a token
- **WHEN** the owner runs `vault token create --name hermes --family review [--expires 30d]`
- **THEN** a secret of the form `uct_` followed by 43 base64url characters is printed once, `agent_tokens` stores `name`, `secret_sha256`, `families_json`, `created_at` and `expires_at`, and no table, log or later output contains the secret

#### Scenario: Listing and revoking
- **WHEN** the owner runs `vault token list --json` and `vault token revoke hermes`
- **THEN** the list shows names, families, timestamps and status but no hash or secret, and after revocation a server started with that token refuses to start

#### Scenario: Presenting a token
- **WHEN** `mcp --token-file PATH` (or `UNIVERSAL_CONTACTS_AGENT_TOKEN_FILE=PATH`) is used
- **THEN** the server reads the secret from the file and compares its hash with `hmac.compare_digest`
- **AND** if the file is not a regular file owned by the user, has any group or other permission bit, holds an unknown secret, or the token is expired or revoked, the server raises `AgentTokenError` and exits non-zero before serving any request

#### Scenario: The secret is never an argument
- **WHEN** a user passes a value starting with `uct_` as any CLI option value
- **THEN** the command refuses it with a message to put the secret in a file

### Requirement: Append-only write audit log
Every write made through MCP or the CLI SHALL append one row to `audit_log` recording actor, surface, tool, family, outcome, error code, affected `person_id`s and counts, and SHALL record no personal data.

#### Scenario: Successful and failed writes are recorded
- **WHEN** an MCP client with token `hermes` accepts a candidate, and later a CLI merge fails with a veto conflict
- **THEN** two rows exist: `actor = "hermes"`, `surface = "mcp"`, `tool = "accept_candidate"`, `family = "review"`, `outcome = "ok"` with the two `person_id`s; and `actor = "owner"`, `surface = "cli"`, `tool = "merge"`, `outcome = "conflict"` with the error code

#### Scenario: No personal data in the audit log
- **WHEN** the audit log is read after a test session that used synthetic names, emails and phone numbers
- **THEN** no column of any row contains any of those strings, any substring of three or more characters of them, or their SHA-256

#### Scenario: Rows cannot be changed
- **WHEN** any statement tries to `UPDATE` or `DELETE` an `audit_log` row
- **THEN** a trigger aborts it

#### Scenario: Reading the log
- **WHEN** the owner runs `vault audit --json --since SEQ`
- **THEN** rows with `seq > SEQ` are printed in ascending order

### Requirement: Forget tombstones survive rebuild
Forget tombstones SHALL be stored as `HMAC-SHA256(forget_salt, identifier_type ":" normalized_value)` in `forget_tombstones`, where `forget_salt` is 32 random bytes kept in `vault_meta`, and neither table SHALL be cleared by `reset_identity_projection()`.

#### Scenario: Block survives a rebuild
- **WHEN** a person is forgotten, the store is rebuilt with `project_identities(reset=True)`, and the same source is imported again
- **THEN** no person holding any of the forgotten identifiers exists, and `is_forgotten_identifier()` is true for each of them

#### Scenario: Tombstones hold no plaintext
- **WHEN** `forget_tombstones` and `vault_meta` are read
- **THEN** they contain no identifier value or name, and the same identifier hashes differently in two stores with different salts

### Requirement: Contact text is labelled untrusted
MCP output that contains contact text SHALL carry a fixed `content_notice`, the server `instructions` SHALL carry the same sentence, and no error message SHALL quote contact text.

#### Scenario: Notice on contact text
- **WHEN** `get_person`, `search_people`, `whois`, `list_candidates`, `explain_match` or `export` returns a result containing a name, note, organisation, title or label
- **THEN** the structured result has a top-level `content_notice` equal to the fixed notice text

#### Scenario: Error text names no contact data
- **WHEN** any tool fails with a domain error while handling a person whose synthetic name contains an instruction-like string
- **THEN** the error's `message` and `details.user_action` contain neither that name nor any identifier value

### Requirement: No network listener
The MCP server SHALL serve over stdio only and SHALL open no listening socket.

#### Scenario: Starting the server
- **WHEN** `universal-contacts mcp` starts in any mode
- **THEN** the process has no listening TCP or UDP socket, and no command-line option selects another transport
