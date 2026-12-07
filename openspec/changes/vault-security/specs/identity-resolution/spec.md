## MODIFIED Requirements

### Requirement: Owner facts, entity classification, and forget suppression
The engine SHALL enforce that owner-asserted facts outrank inferred data and survive rebuilds, SHALL require explicit owner confirmation for owner-scoped operations, SHALL prevent the owner from being forgotten or demoted, and SHALL make a forget erase the forgotten lineage's values from every store the package writes and block their return, scoped so that no current holder of a transferred or shared value loses it.

#### Scenario: Standing owner corrections survive re-ingest and rebuild
- **WHEN** the owner calls `correct_person(field='preferred_name')`, `remove_identifier()`, `add_identifier()`, `record_identifier_release()`, `record_identifier_transfer()`, or `assert_entity_kind()`
- **THEN** an append-only row is written to `corrections` (and `entity_kind_assertions` for entity kind), standing identifier removals block signal re-attachment until superseded by a later `identifier_add`, releases/transfers maintain half-open intervals re-applied during `project_identities()`, and `reclassify_entity_kinds()` never overwrites owner-asserted entity kinds
- **AND** a preferred-name correction or entity-kind assertion made on a person later merged into another stays attached to its original canonical ID and is read through the merge lineage: an unopposed assertion applies to the survivor (entity kind stamped `owner_lineage`, each applied or withdrawn value recorded as a `system` audit row), conflicting assertions are held and none is newly applied, and undoing the merge restores the survivor's exact prior name and entity-kind stamp

#### Scenario: Explicit owner confirmation and conflict holding
- **WHEN** `confirm_owner()` is called with a `CanonicalID` or `OwnerCandidate`
- **THEN** it stamps `is_owner = 1`, `owner_source = 'user_confirmed'`, and `owner_confirmed_at` on exactly one person so `require_confirmed_owner()` succeeds
- **AND** if any source, whatever its trust, emits `is_self = True` for a canonical other than the established owner, `_apply_owner_projection()` folds it into the owner (an `owner_fold` merge event through `execute_merge`) only when the stamp itself carries a usable hard identifier that the owner alone holds as of the observation; otherwise it merges nothing, emits an `owner_stamp_blocked` health issue, and queues an owner-paired review candidate skipped by automated LLM adjudication
- **AND** a vetoed owner pair is neither folded nor queued again, and a source's repeated unproven self-stamp lands on the one record already held for review rather than a new record per sync

#### Scenario: Forget and unforget semantics
- **WHEN** the owner commits `forget_person()` through the CLI or the in-process API on a non-owner `person_id` F
- **THEN** in one transaction over F's lineage (F and every `person_id` redirecting to F) it records key tombstones for every identifier interval the lineage held (over `key_family`, with that interval's tenure and an `exclusive` flag) and record tombstones for every lineage record, runs every registered purger (identifiers of the lineage, name variants, name candidates, FTS rows, claims about the lineage and relationship values referencing it, lineage findings and directory cards with their projection state, review candidates, exclusive enrichment and key-bound veto rows, operation receipts, evaluation labels), scrubs `persons`, `merge_log` and `corrections` values to blanks with reason `'scrubbed by forget'`, hashes the lineage's record keys, writes a `'forget'` correction, and checkpoints the WAL
- **AND** a test that decrypts a copy of the store after the forget finds none of the lineage's synthetic names or identifier values in any table, FTS shadow table, or the WAL
- **AND** `search()`, `resolve()`, `resolve_batch()`, `get_active_person()` and `find_or_activate_person()` answer for a forgotten value exactly as for an unknown one, and `is_forgotten_identifier()`, which reads the tombstones, is the only lookup that tells them apart
- **AND** this promise covers lookup only: the change feed and baseline carry the forgotten person's opaque retired `person_id` (a `forgotten` event, a `status: forgotten` row) and nothing else about the person
- **AND** a record whose record key matches a record tombstone, or that carries an exclusive tombstoned value observed within its tenure and is attributable to no live person, is dropped on every ingest path (sync, import, activation, replay, observe) and counted `dropped_forgotten`; attaching such a value to another person fails closed with `IdentifierConflictError` that names nobody
- **AND** forget is never committed over MCP or by a delegated agent; calling `forget_person()` or `demote_person()` on the owner fails closed with `OwnerCannotBeForgottenError` or `PersonNotFoundError`
- **AND** `unforget_person()` is CLI-only, deletes the lineage's tombstones, writes an `'unforget'` correction and advances `forget_epoch()`, restores nothing, and leaves the `person_id` retired

#### Scenario: Forget never takes a value from its current holder
- **WHEN** F held `+1555-0101` until it was transferred to live person L, and F is forgotten
- **THEN** L keeps the number, L's records and findings are untouched, and a later record carrying the number observed after the transfer resolves to L
- **AND** when F and live person M shared a household line `+1555-0102` during overlapping intervals, M keeps it and every record attributable to M proceeds, while a record carrying only that line and attributable to no live person is held for owner review without naming F

#### Scenario: An open block is released only by the owner
- **WHEN** an exclusive value of F later belongs to someone new
- **THEN** records carrying it stay blocked until the owner transfers it to a named person with `ucontacts transfer-key`, which closes the tombstone's tenure at the transfer time

#### Scenario: Name-only boundary
- **WHEN** a record never seen before carries only the name of a forgotten person and no tombstoned value
- **THEN** it is ingested like any new record, and the forget preview states this limit

#### Scenario: Existing reversible tombstones
- **WHEN** a store holds forget tombstones made before this change
- **THEN** their current suppression keeps working, `health` reports how many are pending, and `ucontacts vault forget-migrate --yes` applies the erasure above to each (`--dry-run` reports counts without writing)
