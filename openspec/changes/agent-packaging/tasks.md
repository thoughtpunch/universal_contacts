## 0. Preconditions and verification

- [ ] 0.1 Owner decision on licence and publishing venue (public PyPI/ClawHub or private index); tasks 1.3, 1.4, 7.2 and 7.3 are blocked until recorded
- [ ] 0.2 Confirm `agent-mcp-surface-v1` is on `main` (tool names, families, `ucontacts schema --json`, `contacts_guide`)
- [ ] 0.3 Verify against current client docs and record in `design.md`: Hermes skills directory and plugin enable flag; Hermes MCP tool-name prefix form; OpenClaw `plugins install` from Git; Claude Code marketplace install command; Codex skills directory and `codex mcp add` syntax
- [ ] 0.4 Decide the YAML reading approach for `agent setup --check` (no new runtime dependency unless justified)

## 1. Distribution

- [ ] 1.1 `pyproject.toml`: licence, classifiers, project URLs, keywords, package data for `agent/templates/**`; test that the built wheel contains the templates and both console scripts
- [ ] 1.2 Test: install the built wheel into a clean venv and run `ucontacts mcp` over stdio with an SDK stdio client against an empty temp `UNIVERSAL_CONTACTS_HOME`
- [ ] 1.3 `.github/workflows/release.yml`: tag → `uv build` → TestPyPI → PyPI via `pypa/gh-action-pypi-publish` trusted publishing; fails if `docs/acceptance/<version>.md` lacks Hermes, OpenClaw or Claude Code passes
- [ ] 1.4 Optional Homebrew tap formula with resources from `brew update-python-resources` and a `ucontacts --version` test

## 2. Templates and bundle

- [ ] 2.1 `src/universal_contacts/agent/templates/`: skill body sections, references (`errors.md`, `downstream-ids.md`), `plugin.json`, `mcp.json`, `.claude-plugin/plugin.json`, `.mcp.json`
- [ ] 2.2 Renderer with per-agent frontmatter variants (shared, claude, codex, hermes, openclaw) and the version pin; unit tests per variant
- [ ] 2.3 `ucontacts agent bundle --out DIR`; commit `plugin/`; test that a fresh render equals the committed tree
- [ ] 2.4 Vendor the Agent Plugins 1.0.0 JSON Schemas; test manifests validate; test both MCP manifests declare server `contacts`, `uvx universal-contacts@X.Y.Z mcp`, no `env`, no `cwd`
- [ ] 2.5 Make `contacts_guide` read the same template sections; test equality

## 3. Skill content

- [ ] 3.1 Write the skill: three questions with MCP + CLI worked examples on the synthetic vault, confirmation rule, untrusted-content rule, downstream IDs, errors, pitfalls, verification
- [ ] 3.2 Tests: name regex and ≤64, description ≤160, body ≤500 lines, token estimate ≤5,000, mandatory sentences verbatim, `skills-ref validate` for every variant, no non-`example.com` address and no number outside `+1 555 01xx`

## 4. Skills installer

- [ ] 4.1 `ucontacts skills install|uninstall` with `--agent` (repeatable), `--dir`, `--force`, `--json`; default targets for detected client homes
- [ ] 4.2 Generation marker; tests: fresh install, upgrade of marked file, unmarked skipped, `--force` overwrite, uninstall leaves unmarked files, `CLAUDE_CONFIG_DIR`/`CODEX_HOME`/`HERMES_HOME` honoured, no client home detected

## 5. Agent setup

- [ ] 5.1 `ucontacts agent setup --print` for hermes, openclaw, claude, codex with `--allow-*`/`--read-only`; golden-file tests for every combination
- [ ] 5.2 `--check` over fixture config files: configured/not, version current/stale, families, pre-1.0 tool names in Hermes `tools.include` and OpenClaw `toolFilter`, skill missing/stale/hand-edited; exit codes; test that no file is modified
- [ ] 5.3 README "Use with your agent" section: the one command per client, the setup commands, `single_instance` rationale

## 6. Identity maps

- [ ] 6.1 `ucontacts map honcho` with `--platform`, `pinUserPeer`, `redirects`, `conflicts`; tests for redirect, conflict, forgotten exclusion, owner pin
- [ ] 6.2 `ucontacts map openclaw-knowledge` and `--check DIR`; tests that output has no email or phone, retired and unknown `uid`s reported
- [ ] 6.3 `ucontacts map msgvault --out DIR` using the `source-adapters-v1` vCard export with `UID:urn:uuid:<person_id>` and `redirects.json`; tests for retired IDs and forgotten exclusion
- [ ] 6.4 `references/downstream-ids.md`: keeping a map current from `contacts_changes`

## 7. Drift test, listing and acceptance

- [ ] 7.1 `tests/test_skill_drift.py` per design D6 (MCP examples vs schemas and results, CLI examples vs Click tree and payload parity, limits, bundle freshness); a negative test proving a renamed argument fails it
- [ ] 7.2 ClawHub listing metadata generated from the OpenClaw variant; test equality with the skill
- [ ] 7.3 `tests/acceptance/three_questions.yaml` and its stdio replay from the built wheel in CI
- [ ] 7.4 Opt-in `--real-agents` pytest tier (skipped by default) that drives available clients headless and asserts tool calls
- [ ] 7.5 `docs/acceptance/TEMPLATE.md` for the manual per-client record (aggregates only, synthetic vault)

## 8. Coverage and docs

- [ ] 8.1 100% line and branch coverage for `universal_contacts/agent/**` and the `skills`, `agent`, `map` CLI groups
- [ ] 8.2 README (install via `uvx`/brew, per-client setup, identity maps), AGENTS.md layout entry for `agent/` and `plugin/`, release notes
- [ ] 8.3 `openspec validate agent-packaging --strict` passes
