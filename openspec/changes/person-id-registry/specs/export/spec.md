## MODIFIED Requirements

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
- **AND** `search()` queries `persons_fts` with no `LIKE` fallback (a store without FTS5 `secure-delete` does not open), appends matches from `name_variants`, and excludes forgotten canonical IDs

#### Scenario: Privacy-safe forgotten person read model
- **WHEN** a consumer calls `get_forgotten()`
- **THEN** the engine returns `ForgetRecord` models containing `canonical_id`, a display-safe `label` (human preferred name, domain-scoped `"Someone from <domain>"`, or generic placeholder — never a raw email, phone, or handle), `forgotten_at`, `reason`, and `scope`
