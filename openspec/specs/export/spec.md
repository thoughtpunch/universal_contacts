# Export Specification

## Purpose

Defines the current read, structured CLI JSON output, and merge-event streaming surfaces implemented in `universal_contacts.engine` and `universal_contacts.cli`, and documents the baseline absence of dedicated file or remote write-back exporters.

## Requirements

### Requirement: Programmatic PersonResolver read and serialization surface
The engine SHALL expose resolved canonical people, identifiers, search results, and forgotten records through the `PersonResolver` protocol using strict Pydantic models serializable via `model_dump(mode="json")`.

#### Scenario: Exact lookup and batch resolution
- **WHEN** a consumer calls `resolve(identifier)` or `resolve_batch(identifiers)` on `PeopleEngine`
- **THEN** the engine normalizes each identifier through `normalization.normalize()` and performs an `as_of = iso_utc(identifier.observed_at)` lookup in `identifiers`
- **AND** `resolve()` returns `CanonicalID | None` while `resolve_batch()` returns a mapping of `normalized_value -> CanonicalID` for matched entries
- **AND** an identifier held by a forgotten person is answered exactly like an unknown one (`None`, or no key in the batch map), so the forgotten canonical ID is never exposed; a consumer SHALL call `is_forgotten_identifier()` before treating an unresolved identifier as a new person, and SHALL create nothing when it returns true

#### Scenario: Active person, full directory, and fuzzy search queries
- **WHEN** a consumer calls `get_person()`, `get_active_person()`, `get_all_known()`, or `search(query, limit)`
- **THEN** `PersonSummary` objects carry `canonical_id`, `preferred_name`, `identifiers`, and `entity_kind`, with `get_active_person()` returning `None` for merged-away or inactive rows
- **AND** `search()` queries `persons_fts` (falling back to `LIKE` if FTS5 is unavailable), appends matches from `name_variants`, and excludes forgotten canonical IDs

#### Scenario: Privacy-safe forgotten person read model
- **WHEN** a consumer calls `get_forgotten()`
- **THEN** the engine returns `ForgetRecord` models containing `canonical_id`, a display-safe `label` (human preferred name, domain-scoped `"Someone from <domain>"`, or generic placeholder — never a raw email, phone, or handle), `forgotten_at`, `reason`, and `scope`

### Requirement: Structured CLI JSON export surface
The `universal-contacts` CLI SHALL support machine-readable `--json` output across inspection commands while keeping stdout free of log noise.

#### Scenario: Listing and filtering canonical people as JSON
- **WHEN** a user runs `universal-contacts list --json` with optional `--limit`, `--sort` (`name`, `email`, `identifiers`), `--search`, `--source`, and `--hide-automated` flags
- **THEN** the CLI writes a JSON array of person records (`canonical_id`, `preferred_name`, `sources`, `identifiers_by_type`, emails, phones) to stdout via `click.echo` and directs diagnostic logs to file handlers

#### Scenario: Inspecting single records, review queues, and audit logs as JSON
- **WHEN** a user runs `show`, `resolve`, `candidates`, `history`, `corrections`, `name-variants`, `dupes`, `quality`, `coverage`, `stats`, or `health` with `--json`
- **THEN** the CLI outputs valid JSON representing the requested entity, review items, merge provenance, correction audit entries, or aggregate quality diagnostics

### Requirement: Downstream merge-event stream
The engine SHALL expose an ordered merge-event watermark stream via `merges_since(min_seq)` so external stores can repoint references away from merged-away canonicals.

#### Scenario: Incremental merge-event consumption
- **WHEN** a downstream consumer calls `merges_since(min_seq)` with its last processed `merge_log.seq`
- **THEN** the engine returns all `merge_log` entries with `seq > min_seq` ordered by `seq ASC`, each containing `seq`, `merged_from`, and `merged_into`

### Requirement: Baseline file and remote export boundary
The baseline package SHALL NOT claim file-level export or remote write-back capabilities beyond the programmatic read API and CLI JSON output until dedicated export adapters are implemented.

#### Scenario: No built-in contact file or remote write-back exporters in baseline
- **WHEN** a user inspects the baseline `universal-contacts` CLI and `PeopleEngine` public API
- **THEN** no vCard (`.vcf`), CSV, JSON-lines bulk exporter, CardDAV/Google/Microsoft/CRM write-back exporter, or msgvault identity-link exporter is present
