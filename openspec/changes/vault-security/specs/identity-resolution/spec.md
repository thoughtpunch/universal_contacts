## MODIFIED Requirements

### Requirement: Owner facts, entity classification, and forget suppression
The engine SHALL enforce that owner-asserted facts outrank inferred data and survive rebuilds, SHALL require explicit owner confirmation for owner-scoped operations, SHALL prevent the owner from being forgotten or demoted, and SHALL make a forget purge the person's values and block their identifiers from re-import, including after a rebuild.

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
- **WHEN** `forget_person()` is called with scope `whole_person` on a non-owner canonical ID
- **THEN** in one transaction over that person and every person whose merge redirect ends at it, it stamps `forgotten_at`/`forgotten_reason`/`forgotten_scope`, writes a `'forget'` correction, records an HMAC-SHA256 tombstone in `forget_tombstones` for every identifier row the lineage ever held, deletes their `identifiers`, `name_variants`, `persons_fts`, naming `merge_candidates`, `soft_match_log` and `family_candidate_suggestions` rows, the `identity_candidate_findings` (with their `identity_projection_state`) and `directory_cards`/`directory_identifiers` that carry a tombstoned key, their `phone_enrichment` rows and their key-bound `merge_veto` rows
- **AND** it blanks `persons.preferred_name` to `''` and `birth_year` to NULL, sets `pre_merge_snapshot_json` and `source_identifiers_snapshot` to NULL and `reason` to `'scrubbed by forget'` on `merge_log` rows naming the lineage (those merges can no longer be undone), and sets `old_value`/`new_value` to NULL and `reason` to `'scrubbed by forget'` on `corrections` rows naming the lineage; `persons` IDs and tombstone columns, `merge_log` and `corrections` row skeletons, `veto_pairs`, `forget_tombstones` and `audit_log` are kept
- **AND** `search()`, `is_forgotten()`, `forgotten_ids()` and `is_forgotten_identifier()` suppress the person; `resolve()`, `resolve_batch()`, `get_active_person()` and `find_or_activate_person()` return no match for a forgotten identifier, so `is_forgotten_identifier()`, which reads `forget_tombstones`, is the only way to tell a forgotten identifier from an unknown one
- **AND** re-observing any tombstoned identifier through ingest, file import, directory indexing, `add_contact` or a single add drops the whole signal, counted as `dropped_forgotten`, creates no person, re-activates nobody and authorizes no merge; attaching it to another person fails closed with `IdentifierConflictError` without naming the forgotten person; this holds after `reset_identity_projection()` and a rebuild
- **AND** calling `forget_person()` or `demote_person()` on the owner fails closed with `OwnerCannotBeForgottenError` or `PersonNotFoundError`
- **AND** `unforget_person()` deletes that person's `forget_tombstones` rows, writes an `'unforget'` correction and advances `forget_epoch()`, restores no purged value and no person; a later observation of the identifiers creates a new person

#### Scenario: Existing reversible tombstones are converted
- **WHEN** a store holding `persons` rows with `forgotten_at` set and scope `whole_person` from before this change is opened
- **THEN** each such person is purged and tombstoned exactly as by `forget_person()`, one audit row per person records the conversion, and `vault forget-migrate --dry-run` reports the counts beforehand without writing
