# Proposal: add-read-only-mcp

## Prior art

Reuse the official MCP Python SDK (MIT, about 25,100 GitHub stars), Click
(BSD-3-Clause, about 17,900 stars), and the engine's existing name parser,
identifier normalization, and SQLite records. Add the contacts-specific tool
allowlist and lookup rules because the SDK only knows about tool registration.
[MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk) ·
[Click](https://github.com/pallets/click)

## Why

Hermes, the owner's assistant, needs to look up people by nickname and find their
phone numbers, emails and WhatsApp IDs. Today `universal-contacts mcp` always
registers write tools, including tools that merge, split and edit contacts.

## What Changes

- Add `universal-contacts mcp --read-only`. With it, only the read tools are registered: `search_people`, `get_person`/`whois`, `list_identifiers`, `list_candidates` and `explain_match`.
- `whois` results include each identifier's kind and normalized value (E.164 phone numbers, emails). A caller can then search other archives by phone number or WhatsApp ID (`<digits>@s.whatsapp.net`) without extra logic.
- CLI and MCP `whois` look up canonical names, first names, recorded variants, nicknames and identifiers without regard to case or accents. An ambiguous lookup returns up to five candidates.
- Document and verify the existing `UNIVERSAL_CONTACTS_PHONE_REGION` setting and `--phone-region` override.
- Nothing else changes. The 20-source adapter work in `add-universal-source-adapters` is not needed for this and stays where it is.

## Capabilities

### New Capabilities
- `mcp-server`: the MCP front end's read-only mode.

## Impact

The CLI and MCP front ends share the engine's lookup rules. Existing SQLite schemas are preserved.
