## MODIFIED Requirements

### Requirement: Whole-source deletion truth and sync watermarks
Complete-read providers SHALL retract absent source records through `SourceRecordRetractor` and `DirectoryCardSink`, and the engine SHALL persist per-source sync watermarks in `sync_state`. Apple Contacts sync SHALL hold the address-book writer lock, reconcile the push journal first, and, per native card before unification, skip held cards and tag values that match the push write ledger.

#### Scenario: Retracting deleted source records without owner-removal side effects
- **WHEN** a complete-read provider passes its full `seen_values` set to `retract_absent_source_records(identifier_type, seen_values, now)`
- **THEN** stale rows of that `identifier_type` absent from `seen_values` are deleted from `identifiers` and affected canonicals have their `identity_projection_state` invalidated
- **AND** no `identifier_remove` correction is written, so a re-created source record re-links normally, and providers skip retraction on empty reads to avoid wiping pointers on read failure

#### Scenario: Recording and querying sync watermarks
- **WHEN** `record_provider_sync(source, now, watermark)` is called
- **THEN** `sync_state` upserts `(source, watermark, last_sync_at)` and `source_sync_status(sources)` returns each source's `last_sync_at` (or `None` if never synced), raising rather than swallowing errors if the store is uninitialized

#### Scenario: Sync after an interrupted push
- **WHEN** an Apple Contacts sync starts while a push intent has no outcome
- **THEN** reconcile runs first, a native card it cannot resolve is dropped before unification (not ingested and not retracted), and the sync reports the held count

#### Scenario: Written value read back
- **WHEN** a sync reads a native card carrying a value that matches a push write-ledger row for that native card
- **THEN** the value is tagged with the row's tier and original Claim IDs before unification, and no Claim of higher authority is recorded for it
