# Proposal: agent-packaging

Roadmap row **10**, which also runs the joint 1.0 gates. Depends on `agent-permissions-and-receipts`
(2b), `store-encryption` (6, only to document and test encryption as an option), `name-folding-and-scorer-v3` (7a),
`identity-eval-and-calibration` (8a), `agent-mcp-surface-v1` (9a) and `cli-json-parity` (9b).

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
  no path builds from source. Generated configs reference the key file
  (`UNIVERSAL_CONTACTS_DB_KEY_FILE`) only when the owner has turned on the optional encryption, and,
  for elevated families, `--token-file`; never a raw key. Encryption is documented as an option
  (worth it when the store is backed up or synced off the Mac, or a shell-capable agent shares the
  account); the default install is a plain store protected by FileVault.
- **Licence audit** of runtime dependencies before any distribution: `unidecode` (GPL-2.0+) must
  be absent (`name-folding-and-scorer-v3` replaced it with `anyascii`), and `nameparser`
  (LGPL-2.1+, imported unmodified) needs a recorded owner exception; a failing audit blocks
  staging.
- **One bundle tree** `plugin/`, rendered from templates in the wheel and committed: Agent
  Plugins v1 `plugin.json` + `mcp.json` (with `$schema`), Claude `.claude-plugin/plugin.json` +
  `.mcp.json`, and `skills/universal-contacts/SKILL.md`. Server name `contacts`; no `env`, no
  `cwd`; the store stays at `UNIVERSAL_CONTACTS_HOME`, and its key (if encryption is on) in
  `store-encryption` custody.
- **SKILL.md** embedding `agent-mcp-surface-v1`'s canonical guide sections verbatim (three
  questions, `content_warning`, the owner-commit rule with row 2b's `ucontacts decide <token>`,
  `location` vs `phone_location`) plus worked MCP and `cli-json-parity` examples and
  identity-only reads with explicit
  `fields`; name ≤64, description ≤160, body ≤500 lines and ≤5,000 tokens.
- **`ucontacts skills install|uninstall [--agent claude|codex|hermes|openclaw]... [--dir]
  [--force]`** with a generation marker; hand-edited files are left alone.
- **`ucontacts agent setup --print|--check`** for the four clients (Hermes `config.yaml` with
  `single_instance: true`, `openclaw mcp add`, Claude `.mcp.json`/`claude mcp add`, Codex
  `config.toml`), including key provisioning and pre-1.0 tool names. It never edits a client file.
- **CI drift test**: skill examples against `cli-json-parity`'s `ucontacts schema --json`, the Click tree and a
  synthetic vault; committed `plugin/` equals a fresh render.
- **ClawHub listing metadata** generated; publishing waits for the licence decision.
- **Acceptance**: an automated replay from the staged wheel over stdio, and a recorded
  clean-profile run in all four clients with explicit key provisioning and client versions.
- **Joint 1.0 gates owned here**: MCP stdio latency on `synthetic-10k` with a numeric budget
  (p95 ≤ 250 ms per call for `contacts_resolve`, `contacts_compare` and `contacts_get`, warm
  server; cold start to the first `contacts_status` ≤ 3 s); a pre-1.0 → 1.0 upgrade test; and
  the ordered archive rehearsal.

## Capabilities

### New Capabilities
- `agent-integration`: distribution and promotion, bundle, skill, installer, client setup,
  drift test, listing metadata and acceptance.

### Modified Capabilities
- None.

## Impact

New `src/universal_contacts/agent/` (templates, renderer, installer, setup), CLI groups
`skills` and `agent`, committed `plugin/`, `.github/workflows/release.yml`, `pyproject.toml`
metadata and an optional `[agent]` extra (PyYAML), `tests/acceptance/`, `tests/perf/`.

## Out of scope

Downstream maps for Honcho, OpenClaw Knowledge and msgvault (cut from 1.0; consumers key on
`person_id` and read `contacts_changes`); a Homebrew tap; a Hermes native plugin; MCP export;
HTTP transport; Windows; replacing dependencies (`name-folding-and-scorer-v3` replaced
`unidecode`); the canonical guide text (`agent-mcp-surface-v1`); CLI verbs (`cli-json-parity`).

## Open questions

1. Licence and channel (ROADMAP owner decision 2) decide whether promotion targets public PyPI
   and ClawHub or stays private.
2. Claude Code's one command needs a marketplace: ours (`.claude-plugin/marketplace.json`,
   added once) or a community listing.

## Review history (condensed)

Two review rounds are answered in `design.md`. The 2026-12-07 order review (Codex P2 item 8,
agy): the client-rendering investigation and the guide text moved to `agent-mcp-surface-v1`, so
that row no longer depends on this one; this row embeds the guide and keeps real-client runs
and immutable-wheel promotion joint; the orphaned MCP stdio latency gate gets a numeric budget
on `synthetic-10k` here; a pre-1.0 → 1.0 upgrade test and the ordered archive rehearsal are
added; the `nameparser` exception is recorded; stale phase numbers are replaced by row names.
