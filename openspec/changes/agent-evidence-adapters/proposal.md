# Proposal: Agent evidence adapters (`agent-evidence-adapters`, roadmap row 4b)

Split from `source-adapters-v1` on the 2026-12-07 order review. The msgvault and JSONL adapters
route every record through row 7b's `observe`, so they cannot land with the trusted sources in
row 4a without a cycle. This row lands after row 7b.

## Prior Art

Research: [msgvault](../../../docs/research/2026-12-07-msgvault-hermes-openclaw.md) §1.2 and
§1.5. Checked with `gh api` on 2026-12-07.

**Reused:**
- **msgvault's documented local HTTP API** (`kenn-io/msgvault`, 2,237★, MIT): health with
  `api_schema_version`, the people directory, participants.
- Row 4a's `SourceAdapter` / `AdapterManifest` (`authority = agent`) and lazy registry.
- Row 7b's `observe` (locate by an existing linkable key, store new values as `agent` Claims,
  hold bridges) and row 3b's `link_key`.
- `SecretStore` for the msgvault API key; `httpx` (already a dependency).

**Built, and why:**
- The msgvault mapping.
- The `uc.identity-signal/1` line format, because no standard covers identity observations
  pushed by agents.

## Why

The **Linker** gets more evidence for question 1 from the messages and agent sessions the owner
already has, without ever letting that evidence link or merge on its own (roadmap "Authority").

## What Changes

- **msgvault is an agent-authority evidence source.** Profiles and participants are read
  through its API after a schema-version gate and passed to `observe` with `source = msgvault`.
  They may locate a person by an existing linkable key; every new value is an `agent` Claim;
  display names are candidates; a record reaching two people is held. msgvault's database is
  never opened and msgvault is never written.
- **The JSONL push format** (`uc.identity-signal/1`) carries agent authority:
  `ucontacts import signals-jsonl FILE|-` previews by default and applies with `--yes`. Errors
  are reported per line without values; `is_self` and unknown keys are refused; re-pushing is
  idempotent.
- **The connector inventory is restated** (MODIFIED): row 4a's three trusted adapters plus
  `msgvault` and `signals_jsonl`, both `authority = agent`.

## Capabilities

### Modified Capabilities
- `source-ingest`: msgvault, JSONL push, the connector inventory (MODIFIED).

## Impact

- New `providers/msgvault.py`, `signals_jsonl.py`, `docs/signals-jsonl.md` (with a JSON
  Schema). `cli.py` changes.
- No new dependency.
- Depends on rows 4a and 7b (and through them 1a, 2b, 2c, 3a, 3b). The MCP surface (row 9a) is
  not involved: these are CLI-driven imports.

## Out of scope

Downstream maps for msgvault (after 1.0). Any write to msgvault. Background sync. Signal,
Telegram, Slack, WhatsApp and iMessage readers.

## Open questions

1. msgvault participant enumeration: the documented routes are `/api/v1/people/directory` and
   `/api/v1/participants/{id}`. Should the listing route be pinned against v0.26, or should we
   fall back to the CLI's `--json`?
