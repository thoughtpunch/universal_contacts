# Tasks: Agent evidence adapters (row 4b)

## 1. Decide and pin
- [ ] 1.1 Owner answers the open question (msgvault listing route)
- [ ] 1.2 Pin msgvault's minimum `api_schema_version` and its participant listing route against v0.26; record them in design.md §2
- [ ] 1.3 Confirm rows 4a and 7b (`observe`, bridge hold) are archived first

## 2. msgvault
- [ ] 2.1 `providers/msgvault.py`: `agent` manifest, version gate, API key from `SecretStore`, profiles and participants routed through `observe`
- [ ] 2.2 `httpx.MockTransport` tests: name-only participants, a new phone stored as an agent Claim, version gate, missing credentials

## 3. JSONL push
- [ ] 3.1 `signals_jsonl.py`: validation, preview / `--yes`, `observe` routing, bridge hold, idempotent re-push
- [ ] 3.2 `docs/signals-jsonl.md` with a JSON Schema

## 4. Prove and document
- [ ] 4.1 A test for every scenario in the delta
- [ ] 4.2 100% line and branch coverage of new and changed code; hermetic, no network
- [ ] 4.3 README: msgvault as evidence; the push format. AGENTS.md: agent-authority sources never link
- [ ] 4.4 `openspec validate --all --strict`; ruff on touched files; quote the commit measured at
