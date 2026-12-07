## 0. Preconditions and verification

- [ ] 0.1 Record the owner's licence and channel decision (ROADMAP owner decision 2); until then the channel is a private index, TestPyPI or a tag release asset and ClawHub publishing is blocked
- [ ] 0.2 `agent-mcp-surface-v1` and `vault-security` on `main` (tool names, `ucontacts decide`, `schema --json`, `contacts_guide`, key custody)
- [ ] 0.3 Verify and record in `design.md`: Hermes skills dir and plugin enable flag; OpenClaw `plugins install` from a repo subdir; Claude Code marketplace install; Codex skills dir and `codex mcp add` syntax; what each client forwards to the model (feeds the surface budget harness)

## 1. Distribution

- [ ] 1.1 `pyproject.toml`: classifiers, URLs, package data for `agent/templates/**`, optional `[agent]` extra (PyYAML); test the wheel contains templates and both scripts
- [ ] 1.2 Licence audit step from the lockfile; test it fails on a GPL runtime dependency without a recorded exception
- [ ] 1.3 `release.yml`: RC tag → build → hashes in `release/X.Y.Z.json` → stage on the recorded channel; promotion job copies the same bytes after hash check and four acceptance records; test the promotion guard with fixture records
- [ ] 1.4 Test: run the generated `uvx --from "universal-contacts @ <url>#sha256=<hash>"` command in a clean environment with a 0600 test key file and empty home; `contacts_status` over stdio; a hash mismatch refuses to install (verify uv enforces it, else switch to `uv tool install --require-hashes`)

## 2. Templates and bundle

- [ ] 2.1 Templates: skill sections, references (`errors.md`, `downstream-ids.md` on keying by `person_id` and following `contacts_changes`), `plugin.json`, `mcp.json` with `$schema`, Claude manifests
- [ ] 2.2 Renderer with shared, claude, codex, hermes, openclaw variants and the install spec from `--source`; unit tests per variant and source kind
- [ ] 2.3 `ucontacts agent bundle --out DIR`; commit `plugin/`; freshness test
- [ ] 2.4 Vendor Agent Plugins 1.0.0 schemas; manifest validation tests; test no `env`, no `cwd`, server `contacts`
- [ ] 2.5 `contacts_guide` reads the same template sections; equality test

## 3. Skill content

- [ ] 3.1 Write the skill per design D4 (four worked examples, owner decisions, `fields`, `content_warning`, errors, pitfalls)
- [ ] 3.2 Tests: name and description limits, ≤500 lines, ≤5,000-token estimate, mandatory sentences, `skills-ref validate` on the shared variant, client schema checks on Hermes/OpenClaw variants, only `example.com` and `+1 555 01xx` data

## 4. Skills installer

- [ ] 4.1 `ucontacts skills install|uninstall` with repeatable `--agent`, `--dir`, `--force`, `--json`
- [ ] 4.2 Marker tests: fresh, upgrade, hand-edited skipped, `--force`, uninstall keeps unmarked files, `CLAUDE_CONFIG_DIR`/`CODEX_HOME`/`HERMES_HOME`, no client home found

## 5. Agent setup

- [ ] 5.1 `--print` for the four clients with `--source`, `--allow-*`, `--delegate-*`, `--read-only` and key-provisioning text; golden files for every combination
- [ ] 5.1a Tests: every rendered config installs the hash-pinned wheel (no `git+`, no range); `--token-file` present whenever `--allow-*`/`--delegate-*` is; no `UNIVERSAL_CONTACTS_DB_KEY=` or key value in any output
- [ ] 5.2 `--check` over fixture configs: configured/not, pinned and stale versions, families, old tool names, skill missing/stale/hand-edited, `key_reachable` true/false, Hermes `unchecked` without PyYAML; exit codes; no file modified
- [ ] 5.3 README "Use with your agent": one command per client, setup, key provisioning (keychain, or `UNIVERSAL_CONTACTS_DB_KEY_FILE` for headless), token files for elevated families, `single_instance`, `ucontacts decide`

## 6. Drift test, listing and acceptance

- [ ] 6.1 `tests/test_skill_drift.py` per design D7, plus a negative test proving a renamed argument fails it
- [ ] 6.2 ClawHub metadata generator; equality test with the OpenClaw rendering
- [ ] 6.3 `tests/acceptance/three_questions.yaml` and its stdio replay from the staged wheel (phone, "Bob from Acme", compare, owner-committed merge, dry-run then committed update)
- [ ] 6.4 Opt-in `--real-agents` tier (skipped by default)
- [ ] 6.5 `docs/acceptance/TEMPLATE.md`: client, version, prerequisites, install command, key-provisioning method, per-question pass/fail and tool calls (aggregates, synthetic vault)

## 7. Coverage and docs

- [ ] 7.1 100% line and branch coverage for `universal_contacts/agent/**` and the `skills` and `agent` CLI groups
- [ ] 7.2 README install section (channels, RC and promotion), AGENTS.md layout entries for `agent/` and `plugin/`, release notes
- [ ] 7.3 `openspec validate --all --strict` passes
