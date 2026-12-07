## 1. Preconditions
- [ ] 1.1 Row 1a (`person-id-registry`) is archived and synced; owner answers the open question in proposal.md
- [ ] 1.2 Spike: pinned `sqlcipher3` wheel on the supported CPython matrix (macOS, Linux); confirm FTS5 with `secure-delete`, JSON1, WAL, backup API and `sqlcipher_export`; record versions in design.md

## 2. Backend and encryption
- [ ] 2.1 `DBConnection`, `DB_ERROR` tuples; migrate every vault annotation and `except sqlite3.*`; AST gate test
- [ ] 2.2 `connect_user_store` (lock, journal check, header check, key, pragmas, migrations under `LOCK_EX`, `read_only`, build check) with failing tests first; route staging and backups through it
- [ ] 2.3 Key custody: key file with permission checks, refusal of `UNIVERSAL_CONTACTS_DB_KEY`, keychain via `keyring`, `vault init`, `vault key show`; keychain mocked at the `keyring` boundary plus one opt-in real-keychain test
- [ ] 2.4 `vault_meta` with `vault_id`; category and reset test
- [ ] 2.5 Encrypted test mode (`UC_TEST_ENCRYPTED=1`) as a required CI job

## 3. Lock, migration, backup, restore
- [ ] 3.1 Maintenance lock in every opener; `VaultBusyError`, `VaultMaintenanceError`
- [ ] 3.2 `vault encrypt` (checkpoint, staged export, verify, journal, durable rename, recovery); fault injection at every step; test with a live reader holding the store
- [ ] 3.3 `vault backup`; replace every `sqlite3 … .backup` hint (`cli._snapshot_hint`, AGENTS.md, README)
- [ ] 3.4 `vault restore` (verify, `VaultMismatchError`, journal, swap, migrations, `ON_RESTORE` hooks); fault injection at every step; fake hook test
- [ ] 3.5 Remove the `LIKE` search fallback; `VaultBuildError` test

## 4. Prove
- [ ] 4.1 100% line and branch coverage for new and changed code; `uv run ruff check` clean on touched files
- [ ] 4.2 Owner runs `vault backup` then `vault encrypt` on the real store; only table row counts before and after are reported

## 5. Docs
- [ ] 5.1 README: encryption, key file vs keychain, key loss, `vault` commands; POSIX-only platform note
- [ ] 5.2 AGENTS.md: the store is encrypted; backup and restore commands
- [ ] 5.3 Threat model: what encryption does not protect against (a local attacker with the key, old backups, OS snapshots, downstream copies)
- [ ] 5.4 `openspec validate --all --strict`
