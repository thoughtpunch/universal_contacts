## 0. Preconditions and verification

- [ ] 0.1 Record the owner's licence and channel decision (ROADMAP owner decision 2); until then the channel is a private index, TestPyPI or a tag release asset and ClawHub publishing is blocked
- [ ] 0.2 `agent-permissions-and-receipts`, `store-encryption`, `name-folding-and-scorer-v3`, `identity-eval-and-calibration`, `agent-mcp-surface-v1` and `cli-json-parity` archived (token files, optional key custody, `ucontacts decide`, `anyascii`, `synthetic-10k`, tool names, canonical guide sections, `schema --json`)
- [ ] 0.3 Verify and record in `design.md`: Hermes skills dir and plugin enable flag; OpenClaw `plugins install` from a repo subdir; Claude Code marketplace install; Codex skills dir and `codex mcp add` syntax (what each client forwards to the model was recorded by `agent-mcp-surface-v1`; re-check it in the manual acceptance)

## 1. Distribution

- [ ] 1.1 `pyproject.toml`: classifiers, URLs, package data for `agent/templates/**`, optional `[agent]` extra (PyYAML); test the wheel contains templates and both scripts
- [ ] 1.2 Licence audit step from the lockfile; record the `nameparser` exception; test it fails on a GPL runtime dependency without a recorded exception and that `unidecode` is absent
- [ ] 1.3 `release.yml`: RC tag → build → hashes in `release/X.Y.Z.json` → stage on the recorded channel; promotion job copies the same bytes after hash check and four acceptance records; test the promotion guard with fixture records
- [ ] 1.4 Test: run the generated `uvx --from "universal-contacts @ <url>#sha256=<hash>"` command in a clean environment with a 0600 test key file and empty home; `contacts_status` over stdio; a hash mismatch refuses to install (verify uv enforces it, else switch to `uv tool install --require-hashes`)

## 2. Templates and bundle

- [ ] 2.1 Templates: skill sections, references (`errors.md`, `downstream-ids.md` on keying by `person_id` and following `contacts_changes`), `plugin.json`, `mcp.json` with `$schema`, Claude manifests
- [ ] 2.2 Renderer with shared, claude, codex, hermes, openclaw variants and the install spec from `--source`; unit tests per variant and source kind
- [ ] 2.3 `ucontacts agent bundle --out DIR`; commit `plugin/`; freshness test
- [ ] 2.4 Vendor Agent Plugins 1.0.0 schemas; manifest validation tests; test no `env`, no `cwd`, server `contacts`
- [ ] 2.5 Renderer embeds `agent-mcp-surface-v1`'s canonical guide sections verbatim; equality test against `contacts_guide` per topic

## 3. Skill content

- [ ] 3.1 Write the skill per design D4 around the embedded guide sections (four worked examples, `fields`, errors, pitfalls); paired MCP and `cli-json-parity` examples
- [ ] 3.2 Tests: name and description limits, ≤500 lines, ≤5,000-token estimate, mandatory sentences, `skills-ref validate` on the shared variant, client schema checks on Hermes/OpenClaw variants, only `example.com` and `+1 555 01xx` data

## 4. Skills installer

- [ ] 4.1 `ucontacts skills install|uninstall` with repeatable `--agent`, `--dir`, `--force`, `--json`
- [ ] 4.2 Marker tests: fresh, upgrade, hand-edited skipped, `--force`, uninstall keeps unmarked files, `CLAUDE_CONFIG_DIR`/`CODEX_HOME`/`HERMES_HOME`, no client home found

## 5. Agent setup

- [ ] 5.1 `--print` for the four clients with `--source`, `--allow-*`, `--delegate-*`, `--read-only` and key-provisioning text; golden files for every combination
- [ ] 5.1a Tests: every rendered config installs the hash-pinned wheel (no `git+`, no range); `--token-file` present whenever `--allow-*`/`--delegate-*` is; no `UNIVERSAL_CONTACTS_DB_KEY=` or key value in any output
- [ ] 5.2 `--check` over fixture configs: configured/not, pinned and stale versions, families, old tool names, skill missing/stale/hand-edited, `key_reachable` true/false, Hermes `unchecked` without PyYAML; exit codes; no file modified
- [ ] 5.3 README "Use with your agent": one command per client, setup, optional encryption (when it is worth it; key provisioning by keychain, or `UNIVERSAL_CONTACTS_DB_KEY_FILE` for headless), token files for elevated families, `single_instance`, `ucontacts decide`

## 6. Drift test, listing and acceptance

- [ ] 6.1 `tests/test_skill_drift.py` per design D7, plus a negative test proving a renamed argument fails it
- [ ] 6.2 ClawHub metadata generator; equality test with the OpenClaw rendering
- [ ] 6.3 `tests/acceptance/three_questions.yaml` and its stdio replay from the staged wheel (phone, "Bob from Acme", compare, owner-committed merge, dry-run then committed update)
- [ ] 6.4 Opt-in `--real-agents` tier (skipped by default)
- [ ] 6.5 `docs/acceptance/TEMPLATE.md`: client, version, prerequisites, install command, key-provisioning method, per-question pass/fail and tool calls (aggregates, synthetic vault)

## 7. Joint 1.0 gates

- [ ] 7.1 `tests/perf/test_stdio_latency.py`: staged wheel over stdio on `synthetic-10k`; ≥ 1,000 timed calls each of `contacts_resolve`, `contacts_compare`, `contacts_get` after warm-up; p95 ≤ 250 ms each; cold start ≤ 3 s; report with evaluation stamp and CPU; promotion guard
- [ ] 7.2 `tests/acceptance/test_upgrade.py`: committed synthetic pre-1.0 plaintext store upgraded by the one-command migration; same `person_id`s; three-question script passes
- [ ] 7.3 Ordered archive rehearsal script (scratch branch, archive every row in roadmap order, `openspec validate --all --strict` after each); promotion guard
- [ ] 7.4 Promotion requires 7.1–7.3 green plus the four manual client records

## 8. Coverage and docs

- [ ] 8.1 100% line and branch coverage of new and changed modules (`universal_contacts/agent/**`, the `skills` and `agent` CLI groups)
- [ ] 8.2 README install section (channels, RC and promotion), AGENTS.md layout entries for `agent/` and `plugin/`, release notes
- [ ] 8.3 `openspec validate --all --strict` passes
