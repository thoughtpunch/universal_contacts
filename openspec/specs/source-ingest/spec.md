# Source Ingest Specification

## Purpose

Defines the current source ingestion contracts implemented in `universal_contacts`: the generic `IdentitySink` protocol and replay-safe projection pipeline, raw `DirectoryCardSink` indexing and activation, whole-source `SourceRecordRetractor` deletion truth, `sync_state` watermarks, `PhoneEnrichmentSink` local/opt-in enrichment, and the built-in macOS `AppleContactsProvider`.

## Requirements

### Requirement: Generic IdentitySignal ingest contract
Connectors SHALL push identity observations through `IdentitySink.assert_identities(signals: list[IdentitySignal]) -> list[CanonicalID]`, returning one canonical ID per input signal deterministically.

#### Scenario: Strict IdentitySignal validation
- **WHEN** a connector constructs an `IdentitySignal`
- **THEN** Pydantic enforces `frozen=True, strict=True, extra="forbid"`, at least one `RawIdentifier`, a non-blank `co_occurrence_context`, a `source` string, a timezone-aware `observed_at` datetime, an optional typed `IdentityName`, and a deterministic boolean `is_self`
- **AND** `RawIdentifier` validates shape invariants (`+E.164` for `phone_e164`, 3-6 digits for `service_shortcode`, `@` suffix for WhatsApp JID types)

#### Scenario: Replay-safe digest cache on assert_identities
- **WHEN** `assert_identities()` receives a batch of non-self signals
- **THEN** it computes `identity_signal_input_digest()` per signal (excluding volatile observation timestamps) and bulk-loads matching rows from `identity_projection_state` via `idx_identity_projection_input_digest`
- **AND** rows with `status = 'projected'`, matching `IDENTITY_PROJECTION_VERSION`, and an existing canonical ID return immediately as cache hits (incrementing `replay_hits`) with zero resolver, name-extraction, or candidate-generation work
- **AND** rows with a stored `projection_version > IDENTITY_PROJECTION_VERSION` raise `IdentityProjectionVersionError`, rows pointing to a missing canonical are quarantined (`canonical_id_missing`) and re-resolved, and `is_self = True` signals always bypass the cache

#### Scenario: Chunked projection commits and post-miss hooks
- **WHEN** `assert_identities()` processes cache misses
- **THEN** it pulls matching dormant directory cards before resolution, commits misses in chunks of `PROJECTION_COMMIT_BATCH` (100) signals (running deterministic `NameExtractor`, appending to `identity_candidate_findings`, running `resolution.process_signal()`, applying `_apply_owner_projection()`, and stamping `identity_projection_state`), runs post-projection `generate_name_collision_merge_candidates()`, revives demoted non-forgotten persons, and enqueues name-poor email-backed non-owner persons into `name_candidates`

### Requirement: Durable candidate log and projection replay
The engine SHALL support forward projection and full reset-rebuilds from `identity_candidate_findings` through `project_identities(now, reset=...)`.

#### Scenario: Forward projection and deterministic reset rebuild
- **WHEN** `project_identities(reset=True)` is invoked
- **THEN** it seeds the current owner's identifiers into `identity_candidate_findings`, resets derived projection tables via `reset_identity_projection()`, replays all findings in chunks of `PROJECTION_COMMIT_BATCH`, runs `reclassify_entity_kinds()` to re-apply classifier results and durable `entity_kind_assertions`, and calls `reapply_identifier_transfers()` so recorded ownership boundaries survive rebuild

### Requirement: Raw directory indexing and pull-driven activation
Address-book providers SHALL ingest cards into `directory_cards` and `directory_identifiers` via `DirectoryCardSink` and MUST NOT mint canonical persons for cards that have not been activated.

#### Scenario: Digest-gated directory upsert and interaction activation
- **WHEN** `upsert_directory_cards(cards, now)` ingests a complete directory snapshot
- **THEN** cards are upserted in chunked transactions keyed by `(source, card_id)` using `content_digest` change detection, already-activated changed cards re-assert their updated identifiers, and dormant cards sharing a normalized identifier with an existing canonical person activate automatically with `activation_provenance = 'interaction'`

#### Scenario: Relation-web seeding, owner pick, and reversible demotion
- **WHEN** `activate_relation_web(now)` or `activate_card_by_owner_pick(card_id, now)` runs
- **THEN** matching dormant directory cards activate with `activation_provenance = 'relation_seed'` or `'owner_pick'` (failing closed if a bare `card_id` exists in multiple sources)
- **AND** `demote_person(canonical_id, now)` sets the person inactive and clears card activation stamps without creating a forget tombstone, allowing automatic revival on a later genuine interaction

### Requirement: Whole-source deletion truth and sync watermarks
Complete-read providers SHALL retract absent source records through `SourceRecordRetractor` and `DirectoryCardSink`, and the engine SHALL persist per-source sync watermarks in `sync_state`.

#### Scenario: Retracting deleted source records without owner-removal side effects
- **WHEN** a complete-read provider passes its full `seen_values` set to `retract_absent_source_records(identifier_type, seen_values, now)`
- **THEN** stale rows of that `identifier_type` absent from `seen_values` are deleted from `identifiers` and affected canonicals have their `identity_projection_state` invalidated
- **AND** no `identifier_remove` correction is written, so a re-created source record re-links normally, and providers skip retraction on empty reads to avoid wiping pointers on read failure

#### Scenario: Recording and querying sync watermarks
- **WHEN** `record_provider_sync(source, now, watermark)` is called
- **THEN** `sync_state` upserts `(source, watermark, last_sync_at)` and `source_sync_status(sources)` returns each source's `last_sync_at` (or `None` if never synced), raising rather than swallowing errors if the store is uninitialized

### Requirement: Free local and opt-in paid phone enrichment intake
The engine SHALL expose `PhoneEnrichmentSink` via `PhoneEnrichmentEngine` to aggregate phone metadata, cache results in `phone_enrichment`, and keep all paid remote providers strictly opt-in and disabled by default.

#### Scenario: Cache-first aggregation and identity signal emission
- **WHEN** `enqueue_enrichment(number, context_messages, source)` receives a phone number
- **THEN** it normalizes the number via `normalize_phone_e164()`, returns cached results younger than `ENRICHMENT_STALE_DAYS` (180 days) that carry a display name or manual override, and otherwise executes configured providers (running always-run providers and spam detection before skippable paid lookups), aggregates name by source priority plus offline `phonenumbers` geo/carrier/line-type fields, saves to `phone_enrichment`, and emits an `IdentitySignal`

#### Scenario: Paid remote providers remain opt-in and credential-gated
- **WHEN** the package initializes or runs CLI `re-enrich`
- **THEN** only free local providers (`LocalHeuristicsProvider` and caller-configured local WhatsApp DB readers) are wired by default; no module outside `providers/phone_enrichment/` references paid remote providers
- **AND** paid providers (`caller_name`, `reverse_lookup`, `serp`, `truecaller`, `twilio_lookup`) must be constructed explicitly by the caller, read keys only from an injected `SecretStore` (`UNIVERSAL_CONTACTS_SECRET_<KEY>`), return `None` with zero network calls when credentials are absent, and require explicit consent for `TruecallerProvider`

### Requirement: Built-in Apple Contacts connector and current connector boundary
The package SHALL provide `AppleContactsProvider` as the sole built-in connector in the baseline sync registry and SHALL fail closed on permission or partial-container errors.

#### Scenario: Apple Contacts status-only TCC check and fail-closed complete read
- **WHEN** `AppleContactsProvider.sync()` runs on macOS with `pyobjc-framework-Contacts` installed
- **THEN** it checks `CNContactStore` authorization status without issuing a background TCC prompt (raising `ProviderAuthError` if not authorized or `ProviderUnavailableError` if pyobjc is absent)
- **AND** it fetches unified contacts across every container (failing closed if any container fails), coalesces duplicate card IDs into a union card, maps `apple_contact_id`, `email`, `phone_e164`, social URLs/handles, IM handles, `org`, `job_title`, `department`, and `contactRelations`, emits the Me card with `is_self = True`, supports directory mode and naive mode, and retracts absent cards only when at least one card was read

#### Scenario: Current baseline connector inventory
- **WHEN** inspecting `providers.REGISTRY` in the baseline package
- **THEN** only `apple_contacts` is registered; no file importers (vCard, CSV, JSON lines) and no remote connectors (CardDAV, Google, Microsoft, CRMs, chat DBs, Slack, or msgvault) exist in the baseline implementation
