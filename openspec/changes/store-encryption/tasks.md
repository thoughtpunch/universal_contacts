## 1. Preconditions
- [ ] 1.1 Rows 1a, 1b, 2b and 8b are archived and synced; owner answers the open questions in proposal.md
- [ ] 1.2 Spike: pinned `sqlcipher3` wheel on the supported CPython matrix (macOS, Linux); confirm FTS5 with `secure-delete`, JSON1, WAL, backup API and `sqlcipher_export`; record versions in design.md

## 2. Backend and encryption
- [ ] 2.1 `DBConnection`, `DB_ERROR` tuples; migrate every store annotation and `except sqlite3.*`; AST gate test
- [ ] 2.2 SQLCipher branch of `connect_store` (marker, header check, key, `cipher_integrity_check` on open) with failing tests first; a home without the marker behaves exactly as before and imports nothing from the `encryption` extra
- [ ] 2.3 Key custody: key file under 2b's private-file rule, refusal of `UNIVERSAL_CONTACTS_DB_KEY`, keychain via `keyring`, `vault key show`; keychain mocked at the `keyring` boundary plus one opt-in real-keychain test
- [ ] 2.4 Encrypted test mode (`UC_TEST_ENCRYPTED=1`) as a required CI job; the default job stays plain

## 3. Migration, backup, restore
- [ ] 3.1 `vault encrypt` (checkpoint, staged export per store file, verify, journal, durable rename, marker, recovery); fault injection at every step; test with a live reader holding the store
- [ ] 3.2 `vault backup` on plain and encrypted homes; replace every `sqlite3 … .backup` hint (`cli._snapshot_hint`, AGENTS.md, README)
- [ ] 3.3 `vault restore` (verify, `StoreMismatchError`, journal, swap, migrations, `feed.reset_epoch`); fault injection at every step

## 4. Prove
- [ ] 4.1 100% line and branch coverage for new and changed code; `uv run ruff check` clean on touched files
- [ ] 4.2 Owner (optional) runs `vault backup` then `vault encrypt` on the real store; only table row counts before and after are reported

## 5. Docs
- [ ] 5.1 README: when encryption is worth it (backups, synced folders, shell-capable agents; FileVault covers a lost laptop), key file vs keychain, key loss, `vault` commands
- [ ] 5.2 AGENTS.md: encryption is optional; backup and restore commands
- [ ] 5.3 Threat model: what encryption does not protect against (a local attacker with the key, old backups, OS snapshots, downstream copies)
- [ ] 5.4 `openspec validate --all --strict`
