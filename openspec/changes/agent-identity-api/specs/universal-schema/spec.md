## ADDED Requirements

### Requirement: Derived identity retrieval index tables
The store SHALL define `identity_name_keys` and `identity_attribute_keys` as derived tables, each with `person_id`, `kind`, `key` and `source_claim_id` (NOT NULL, the claim or name variant the key came from), categorized as derived in `PeopleDB.TABLE_CATEGORIES`, created by additive idempotent migrations, and cleared by a projection reset and rebuilt with the projection.

#### Scenario: Tables and categories
- **WHEN** `create_tables()` initializes the store
- **THEN** both tables exist with an index on `(kind, key)` and one on `person_id`, `identity_name_keys.kind` is one of `native`, `ordered`, `reversed`, `folded`, `mononym`, `alias`, `identity_attribute_keys.kind` is one of `given@org`, `surname@org`, `given@domain`, `given@city`, `surname@city`, and both are registered as derived

#### Scenario: Projection reset clears them
- **WHEN** a projection reset runs
- **THEN** both tables are emptied with the other projection tables and refilled by the rebuild

#### Scenario: No phone-location city rows
- **WHEN** the attribute index is built for a person with a `phone_location` and no `location`
- **THEN** no `given@city` or `surname@city` row exists for that person

#### Scenario: Forget leaves no index row
- **WHEN** a person is forgotten
- **THEN** no row in either table references any `person_id` of the forgotten lineage
