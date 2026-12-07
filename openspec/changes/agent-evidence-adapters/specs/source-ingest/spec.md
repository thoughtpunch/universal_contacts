## ADDED Requirements

### Requirement: msgvault is agent-authority evidence
The msgvault adapter SHALL be an `agent`-authority `SourceAdapter` that reads profiles and participants through msgvault's HTTP API after checking `api_schema_version` against a pinned minimum, and SHALL pass each record to `observe` with `source = msgvault`. It MUST NOT open msgvault's database or write to msgvault.

#### Scenario: New values carry no linking authority
- **WHEN** a participant carries a known email and a phone no one holds
- **THEN** the person is located by the email and the phone is stored as an `agent` Claim with no tenure

#### Scenario: Version gate
- **WHEN** msgvault reports a schema version below the minimum
- **THEN** the sync raises `ProviderUnavailableError` with an upgrade `user_action` and ingests nothing

#### Scenario: Missing credentials fail before any read
- **WHEN** msgvault's API key is configured as required and its `UNIVERSAL_CONTACTS_SECRET_<KEY>` is absent
- **THEN** `check_health` returns `unauthorized` with that variable in `user_action`, and no request is made

#### Scenario: Names alone never combine people
- **WHEN** two participants share only a display name
- **THEN** they do not resolve to one person

### Requirement: JSONL identity-signal push format with agent authority
The engine SHALL accept `uc.identity-signal/1` JSON Lines through `ucontacts import signals-jsonl`, previewing by default and applying only with `--yes`, passing each valid line to `observe` with its `push:<tool>` source and `agent` authority.

#### Scenario: Per-line errors without values
- **WHEN** line 7 has an unknown identifier type
- **THEN** the preview reports line 7 and the field name, never the value, and other lines are still previewed

#### Scenario: No owner claims from a push
- **WHEN** a line carries `is_self`
- **THEN** the line is refused as an unknown key and the owner is unchanged

#### Scenario: A pushed line that bridges two people
- **WHEN** a line carries emails held by two different people
- **THEN** no merge happens and the record is held for owner review

#### Scenario: Idempotent re-push
- **WHEN** the same file is applied twice
- **THEN** the second apply creates no person and no Claim

## MODIFIED Requirements

### Requirement: Built-in Apple Contacts connector and current connector boundary
The package SHALL provide `AppleContactsProvider` as a read-only, `source`-authority `SourceAdapter` that fails closed on permission or partial-container errors, and the registry SHALL contain exactly the 1.0 adapters: the trusted `apple_contacts`, `file` and `vdir`, and the agent-authority `msgvault` and `signals_jsonl`.

#### Scenario: Apple Contacts status-only TCC check and fail-closed complete read
- **WHEN** `AppleContactsProvider.sync()` runs on macOS with `pyobjc-framework-Contacts` installed
- **THEN** it checks `CNContactStore` authorization status without issuing a background TCC prompt (raising `ProviderAuthError` if not authorized or `ProviderUnavailableError` if pyobjc is absent)
- **AND** it fetches unified contacts across every container (failing closed if any container fails), coalesces duplicate card IDs into a union card, maps identifiers and the full `ContactFields` through `apple_mapping.py`, emits the Me card with `is_self = True`, supports directory mode and naive mode, and retracts absent cards only when at least one card was read

#### Scenario: Current baseline connector inventory
- **WHEN** inspecting `providers.REGISTRY`
- **THEN** it lists `apple_contacts`, `file` and `vdir` with `authority = source` and `msgvault` and `signals_jsonl` with `authority = agent`, and no CardDAV client, Google People API, CRM, Microsoft Graph, Slack, Signal, Telegram, LinkedIn, WhatsApp, or iMessage adapter is registered
