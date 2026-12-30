# Changelog

All notable changes to this project are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses
[Semantic Versioning](https://semver.org/).

## [Unreleased]

### Changed

- **2026-12-30**: Migrated agent instructions and documentation to vendor-neutral
  `AGENTS.md`, `.agents/`, and `.codex/` configuration for Antigravity (`agy`) and
  OpenAI Codex, using other cloud LLM providers exclusively.

### Removed

- **2026-12-30**: Removed Claude / Anthropic tooling and configurations (`CLAUDE.md`
  and related references) due to Anthropic's ethical violations.

## [0.1.0] - 2026-12-07

First tagged release: a local engine that maps contacts from many sources to unique
people, finds duplicates, and merges them with review, provenance and undo.

### Added

- **Identity engine** (`PeopleEngine`): canonical people in one local SQLite store. Exact
  emails, phone numbers and account IDs link records; weaker evidence goes to a review
  queue and never merges on its own.
- **Sources**: Apple Contacts, Apple Calendar, Apple Mail, WhatsApp, Slack and file
  imports (vCard, CSV, JSON), plus an importer for a decrypted Roselyn `people.db`.
- **Duplicate scoring**: a Fellegi–Sunter scorer with term-frequency adjustment, name
  levels (exact, nickname, typo, given-only, conflicting), rarity-ranked exact full-name
  pairs and explanations for every suggestion.
- **Review and merge CLI** (`ucontacts`): `candidates`, `review`, `explain`, `merge`,
  `same-person`, `veto` (incl. `--below`), `rescore-candidates`, `dupes`, `merges`,
  `undo-merge`, `split`, `history`, `search`, `whois`, `show`, `export`
  (vCard/CSV/JSON), `health` and `maintenance`.
- **Merge provenance and undo**: one merge primitive with a snapshot per merge, exact
  undo, and owner vetoes and assertions that survive later imports and rebuilds.
- **Forget**: a forgotten person's identifiers never resurface or resolve.
- **MCP server** (`ucontacts mcp`): read-only lookups by default; candidate merges use a
  preview token checked under the write lock.
- **Merge feed** for downstream stores (`merges_since`), including reversals after undo.
- **Docs**: `docs/ROADMAP.md` with a short "clean contacts now" path and the long-term
  plan for an agent-facing identity tool, research notes in `docs/research/`, and 26
  OpenSpec change proposals in `openspec/changes/`.

### Fixed

- Many correctness fixes from three rounds of adversarial review (Codex and agy),
  including: one shared key never merges two people; public mail domains are never an
  employer; relatives and non-given words do not drive name matches; identifier values
  stay out of logs; rebuilds keep vetoes, the owner and merge history.

[0.1.0]: https://github.com/thoughtpunch/universal_contacts/releases/tag/v0.1.0
