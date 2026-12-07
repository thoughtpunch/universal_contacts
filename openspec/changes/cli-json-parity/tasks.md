# Tasks

## 0. Preconditions
- [ ] 0.1 `agent-mcp-surface-v1` archived (`mcp_contract.py`, catalogue, error envelope)

## 1. Verbs
- [ ] 1.1 New verbs `status`, `compare`, `guide`, `observe`, `update`; `changes list` in row 1b's group
- [ ] 1.2 Reshape `resolve`, `show`, `history` onto the contract functions, keeping human output per surface
- [ ] 1.3 `review` as a group: bare form = interactive walk; `review list`, `review decide`
- [ ] 1.4 `preview merge|unmerge|forget`
- [ ] 1.5 Agent principal `cli-agent`; CLI rows for the parity verbs on row 2b's matrix

## 2. Contract
- [ ] 2.1 Error objects and exit codes (D4)
- [ ] 2.2 `ucontacts schema --json`

## 3. Tests (synthetic only; 100% line and branch coverage of new and changed modules)
- [ ] 3.1 Parity per tool: in-memory MCP client vs `CliRunner` on the same seeded vault, equal payloads
- [ ] 3.2 Parity per error code and exit code
- [ ] 3.3 Collision test over the Click tree (D2)
- [ ] 3.4 Privileged verbs commit nothing; `ucontacts decide <token>` with the printed token commits as owner
- [ ] 3.5 `schema --json` lists all fourteen tools with their CLI command

## 4. Docs
- [ ] 4.1 README CLI section: verb map, `--json`, exit codes; release notes for reshaped verbs
- [ ] 4.2 `openspec validate --all --strict`
