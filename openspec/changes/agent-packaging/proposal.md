# Proposal: agent-packaging

## Why

The 1.0 gate says `hermes`, `openclaw` and `claude` each install Universal Contacts with one
command and answer the three questions in a scripted session. Today the package exists only
as a checkout (`uv run universal-contacts mcp`), is not on PyPI, ships no skill, no plugin
manifest and no client configuration, and nothing teaches an agent the confirmation rule or
that contact text is untrusted. Downstream memories (Honcho, OpenClaw Knowledge, msgvault)
also have no way to key their rows on our `person_id`.

## What Changes

- **PyPI.** Publish distribution `universal-contacts` (free on PyPI, checked 2026-12-07) by
  trusted publishing from a tag, so `uvx universal-contacts mcp` works. Console scripts stay
  `ucontacts` (primary) and `universal-contacts`. Generated client configs pin the version
  (`uvx universal-contacts@X.Y.Z mcp`). An optional Homebrew tap formula `universal-contacts`
  serves OpenClaw's first-preference installer.
- **One bundle tree** at `plugin/`, generated from templates shipped in the wheel and
  committed: Agent Plugins v1 `plugin.json` + `mcp.json` + `skills/universal-contacts/SKILL.md`
  (Hermes, OpenClaw), and `.claude-plugin/plugin.json` + `.mcp.json` (Claude Code) pointing at
  the same skill. The MCP server is named `contacts`; the vault stays at the user's
  `UNIVERSAL_CONTACTS_HOME`, never in a per-plugin data dir, so every client sees one vault.
- **SKILL.md** teaching the three questions with worked MCP and CLI examples, the
  untrusted-content warning and the confirmation rule ("show the preview, wait for the
  owner's yes; your tool arguments are not approval"). Limits: name ≤64, description ≤160
  (OpenClaw's display limit, inside agentskills.io's 1,024), body ≤500 lines and ≤5,000 tokens.
- **`ucontacts skills install|uninstall [--agent claude|codex|hermes|openclaw]... [--dir PATH]
  [--force]`** renders the skill per client (OpenClaw `metadata.openclaw`, Hermes
  `metadata.hermes`) with a generation marker; files whose marker was removed are left alone.
- **`ucontacts agent setup --print|--check [--agent ...] [--allow-*]`** prints each client's
  config and the client's own add command (Hermes `config.yaml` `mcp_servers` with
  `single_instance: true`; `openclaw mcp add`; Claude `.mcp.json` / `claude mcp add`; Codex
  `config.toml`), or checks an installed setup (server present, version current, flags,
  pre-1.0 tool names in filters, skill marker current). It never edits another tool's config.
- **CI drift test**: every example in the skill is checked against `ucontacts schema --json`
  and the Click command tree, run against a synthetic vault, and the committed `plugin/` must
  equal a fresh render.
- **ClawHub listing** metadata (slug, ≤160-char description, `requires.bins`, `uv`/`brew`
  install specs, `os`).
- **Identity maps** keyed on `person_id`: `ucontacts map honcho|openclaw-knowledge|msgvault`
  (Honcho `userPeerAliases` JSON; Knowledge person-page frontmatter `uid`; vCard with
  `UID` = `person_id` plus retired-ID redirects for msgvault).
- **Acceptance**: an automated scripted session answering the three questions over stdio from
  the installed wheel, plus a recorded manual run per client per release.

## Capabilities

### New Capabilities
- `agent-integration`: distribution, bundle, skill, skills installer, client setup, drift
  test, listing metadata, identity maps and acceptance sessions.

### Modified Capabilities
- None (`mcp-server` behaviour comes from `agent-mcp-surface-v1`).

## Impact

New `src/universal_contacts/agent/` (templates, renderer, installers, setup, maps), new CLI
groups `skills`, `agent`, `map`; committed `plugin/`; `.github/workflows/release.yml`;
`pyproject.toml` metadata (classifiers, URLs, licence, package data). Depends on
`agent-mcp-surface-v1` (tool names and `schema --json`) and `stable-person-ids`.

## Prior Art

**Reused:** uv/uvx (93k★, Apache-2.0) to run the server; PyPI trusted publishing via
`pypa/gh-action-pypi-publish` (1.2k★, BSD-3-Clause); Homebrew's own
`brew update-python-resources` for the formula; the agentskills.io spec and its
`skills-ref validate` (agentskills/agentskills, 28k★, Apache-2.0); the Agent Plugins v1.0.0
JSON Schemas; each client's own `mcp add` command.

**Reused as ideas** (research note *msgvault, Hermes, OpenClaw*, sections 1.4, 2.1–2.4,
3.1–3.4, 5.1–5.2, 6): msgvault's `skills install` generation marker, its CI skill drift test
and `agent setup --print/--check`; gogcli's skills generated from the command tree; Hermes
`single_instance` for a single-writer SQLite store and `metadata.hermes`; OpenClaw's
160-character description and `metadata.openclaw` install specs; one tree carrying both
Agent Plugins and Claude manifests; Honcho's `userPeerAliases`; OpenClaw Knowledge pages
having no identifier home; msgvault adopting a card's UUID `UID` from CardDAV.

**Built, and why:** the renderer and installers (the skill must match our own schema, and no
generic tool renders per-client frontmatter from one template), the drift test, and the
three identity maps, which exist nowhere because no other tool owns a stable person ID.

## Out of scope

A Hermes native `plugin.yaml` and catalog PR; a `/.well-known/skills/` endpoint; MCP over
HTTP; editing client configs in place; Windows.

## Open questions

1. Licence: `pyproject.toml` says Proprietary. Publishing to public PyPI and ClawHub needs an
   owner decision (open licence, or a private index). Every publish task is blocked on it.
2. Claude Code's one command needs a marketplace: our own `.claude-plugin/marketplace.json`
   (one `marketplace add` first) or a community marketplace listing.
3. Honcho peer value: bare `person_id`, or a prefixed peer name.
