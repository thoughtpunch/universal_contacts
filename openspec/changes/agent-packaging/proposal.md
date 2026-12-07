# Proposal: agent-packaging

## Prior Art

**Reused:** uv/uvx (93k★, Apache-2.0) to install and run the server from an index or a git
URL; PyPI-style indexes and `pypa/gh-action-pypi-publish` (1.2k★, BSD-3-Clause) for staging
and promotion once the licence allows; the agentskills.io spec and its `skills-ref validate`
(agentskills/agentskills, 28k★, Apache-2.0); the Agent Plugins v1.0.0 JSON Schemas; each
client's own `mcp add` / `plugins install` commands; PyYAML (MIT) as an optional extra for
reading Hermes config.

**Reused as ideas** (research note *msgvault, Hermes, OpenClaw*, sections 1.4, 2.1–2.4,
3.1–3.4, 5.1–5.2, 6): msgvault's `skills install` generation marker, CI skill drift test and
`agent setup --print/--check`; gogcli's skills generated from the command tree; Hermes
`single_instance` for a single-writer SQLite store; OpenClaw's 160-character description and
`metadata.openclaw` install specs; one tree carrying both Agent Plugins and Claude manifests.

**Built, and why:** the renderer and installer (the skill must match our own schemas and no
generic tool renders per-client frontmatter from one template), the drift test, and the
release-candidate acceptance harness.

## Why

The 1.0 gate requires an immutable release-candidate wheel that installs with one command in
Hermes, OpenClaw, Claude Code and Codex from a clean profile, answers the three questions in a
scripted session, and is then promoted unchanged. Today the package runs only from a checkout,
ships no skill, manifest or client configuration, and nothing teaches an agent the owner-commit
rule or that contact text is untrusted.

## What Changes

- **Distribution.** Distribution name `universal-contacts`, scripts `ucontacts` and
  `universal-contacts`. A tag builds one wheel and sdist, records their SHA-256, and stages them
  on the owner-approved channel: a private index, TestPyPI, or a release asset attached to the
  git tag. Acceptance runs
  against that exact wheel; promotion publishes the same bytes. Public PyPI is **not normative**
  while the licence is Proprietary (ROADMAP owner decision 2). Every client path installs that
  hash-pinned wheel (`uvx --from "universal-contacts @ <wheel URL>#sha256=<hash>" ucontacts mcp`);
  no path builds from source. Generated configs reference the vault key file
  (`UNIVERSAL_CONTACTS_DB_KEY_FILE`) and, for elevated families, `--token-file`; never a raw key.
- **Licence audit** of runtime dependencies before any distribution (`unidecode` is GPL-2.0+,
  `nameparser` LGPL-2.1+); a failing audit blocks staging.
- **One bundle tree** `plugin/`, rendered from templates in the wheel and committed: Agent
  Plugins v1 `plugin.json` + `mcp.json` (with `$schema`), Claude `.claude-plugin/plugin.json` +
  `.mcp.json`, and `skills/universal-contacts/SKILL.md`. Server name `contacts`; no `env`, no
  `cwd`; the vault stays at `UNIVERSAL_CONTACTS_HOME` and its key in `vault-security` custody.
- **SKILL.md** teaching the three questions with worked MCP and CLI examples, `content_warning`,
  the owner-commit rule (`ucontacts decide <token>`) and identity-only reads with explicit
  `fields`; name ≤64, description ≤160, body ≤500 lines and ≤5,000 tokens.
- **`ucontacts skills install|uninstall [--agent claude|codex|hermes|openclaw]... [--dir]
  [--force]`** with a generation marker; hand-edited files are left alone.
- **`ucontacts agent setup --print|--check`** for the four clients (Hermes `config.yaml` with
  `single_instance: true`, `openclaw mcp add`, Claude `.mcp.json`/`claude mcp add`, Codex
  `config.toml`), including key provisioning and pre-1.0 tool names. It never edits a client file.
- **CI drift test**: skill examples against `ucontacts schema --json`, the Click tree and a
  synthetic vault; committed `plugin/` equals a fresh render.
- **ClawHub listing metadata** generated; publishing waits for the licence decision.
- **Acceptance**: an automated replay from the staged wheel over stdio, and a recorded
  clean-profile run in all four clients with explicit key provisioning and client versions.

## Capabilities

### New Capabilities
- `agent-integration`: distribution and promotion, bundle, skill, installer, client setup,
  drift test, listing metadata and acceptance.

### Modified Capabilities
- None.

## Impact

New `src/universal_contacts/agent/` (templates, renderer, installer, setup), CLI groups
`skills` and `agent`, committed `plugin/`, `.github/workflows/release.yml`, `pyproject.toml`
metadata and an optional `[agent]` extra (PyYAML). Depends on `agent-mcp-surface-v1` and
`vault-security`.

## Out of scope

Downstream maps for Honcho, OpenClaw Knowledge and msgvault (cut from 1.0; consumers key on
`person_id` and read `contacts_changes`); a Homebrew tap; a Hermes native plugin; MCP export;
HTTP transport; Windows; replacing GPL/LGPL dependencies (owned by the changes that use them).

## Open questions

1. Licence and channel (ROADMAP owner decision 2) decide whether promotion targets public PyPI
   and ClawHub or stays private.
2. Claude Code's one command needs a marketplace: ours (`.claude-plugin/marketplace.json`,
   added once) or a community listing.
