## MODIFIED Requirements

### Requirement: Enrichment cache, sync watermarks, family suggestions, FTS, and provenance views
The store SHALL maintain `phone_enrichment`, `sync_state`, `family_candidate_suggestions`, the `persons_fts` full-text index, and provider-grain provenance views, and SHALL require FTS5 with the `secure-delete` option.

#### Scenario: Phone enrichment cache and sync state tables
- **WHEN** `create_tables()` initializes state metadata tables
- **THEN** `phone_enrichment` defines `normalized_number` (PK), `entity_type`, `category`, `display_name`, `confidence`, `evidence_json`, `providers_used_json`, `geo_country`, `geo_region`, `carrier`, `timezones_json`, `line_type`, `provisional`, `name_source`, `enriched_at`, `stale`, `created_at`, and `updated_at` (indexed on `entity_type` and `stale`)
- **AND** `sync_state` defines `source` (PK), `watermark`, `last_sync_at`, `created_at`, and `updated_at`

#### Scenario: Family candidate suggestions table
- **WHEN** owner-confirmable family suggestions are generated from directory cards
- **THEN** `family_candidate_suggestions` stores `id` (PK), `card_id`, `source` (DEFAULT `'apple_contacts'`), `display_name`, `suggested_relation`, `score`, `evidence_json`, `evidence_digest` (UNIQUE), `status` (`pending` | `confirmed` | `rejected`), `resolved_at`, `created_at`, and `updated_at`

#### Scenario: FTS5 index and provider-grain provenance views
- **WHEN** `PeopleEngine.initialize()` finishes initialization
- **THEN** virtual table `persons_fts` (`canonical_id UNINDEXED`, `preferred_name`, `identifier_values`) exists with FTS5 `secure-delete` enabled, and a build without FTS5 or `secure-delete` fails with `VaultBuildError` instead of skipping the index
- **AND** views `identifiers_by_source`, `name_variants_by_source`, and `identity_candidate_findings_by_source` alias `source` as both `provider` and `source_id`
- **AND** every table is registered in `PeopleDB.TABLE_CATEGORIES` with additive, idempotent migrations (`BaseDB.add_column_if_missing`) so existing databases open without data loss
