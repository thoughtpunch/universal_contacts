# Proposal: add-read-only-mcp

## Why

Hermes, the owner's assistant, needs to look people up (for example `whois("Kei")` returning every phone number, email and WhatsApp ID for that person) but must never merge, split or edit contacts. Today `universal-contacts mcp` always registers its write tools.

## What Changes

- Add `universal-contacts mcp --read-only`. With it, only the read tools are registered: `search_people`, `get_person`/`whois`, `list_identifiers`, `list_candidates` and `explain_match`.
- `whois` results include each identifier's kind and normalized value (E.164 phone numbers, emails). A caller can then search other archives by phone number or WhatsApp ID (`<digits>@s.whatsapp.net`) without extra logic.
- Nothing else changes. The 20-source adapter work in `add-universal-source-adapters` is not needed for this and stays where it is.

## Capabilities

### New Capabilities
- `mcp-server`: the MCP front end's read-only mode.

## Impact

`src/universal_contacts/mcp_server.py` and `cli.py`, plus tests. There is no schema change.
