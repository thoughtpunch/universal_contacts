## ADDED Requirements

### Requirement: One change feed for downstream stores
The engine SHALL expose `changes_since(cursor, limit)` over `change_events`, returning events of kind `person_created`, `merged`, `unmerged`, `split`, `forgotten` and `claim_changed` in commit order with an opaque cursor, `has_more`, `next_cursor` and `complete_through`, and SHALL reject an unusable cursor with `invalid_cursor` so the consumer restarts from zero.

#### Scenario: Walking the feed from zero
- **WHEN** a consumer calls `changes_since(None, limit)` and then repeats with each returned `next_cursor` until `has_more` is false
- **THEN** it receives every event exactly once in ascending `seq` order, each with `event_id`, `kind`, `person_id`, `related_ids`, `fields`, `cause` and `recorded_at`
- **AND** `limit` defaults to 100, values above 500 are clamped to 500, and `has_more` is computed by reading one row past the page

#### Scenario: Empty page and completeness
- **WHEN** a consumer calls `changes_since(cursor)` with no newer events
- **THEN** it gets `events: []`, `has_more: false`, `next_cursor` equal to the input position, and `complete_through` equal to the `recorded_at` of the newest committed event

#### Scenario: Incremental and fresh consumers converge
- **WHEN** one consumer applies the feed page by page as mutations happen and another walks it from zero afterwards
- **THEN** both see the same ordered event list, including a `merged` event followed by its `unmerged` event, and end with the same ID mapping

#### Scenario: Unusable cursor
- **WHEN** the cursor is malformed, has an unknown version, carries an epoch other than `feed_meta.epoch`, or points past the newest `seq`
- **THEN** `changes_since` raises `InvalidCursorError` with `code = "invalid_cursor"` and `details.user_action` telling the consumer to restart with no cursor, and returns no events

#### Scenario: Events carry no personal data
- **WHEN** any event is returned
- **THEN** it contains only `person_id`s, event IDs, field names, a `cause` from a closed set (`ingest`, `owner`, `review`, `undo`, `split`, `rebuild`, `forget`, `backfill`) and timestamps; no name, identifier value, note or reason text

#### Scenario: Rebuild is not an event
- **WHEN** a rebuild completes
- **THEN** no `rebuild` event is appended; only differences in person identity are reported, as `person_created`, `merged` or `split` events with `cause = "rebuild"`

#### Scenario: CLI access
- **WHEN** the owner runs `universal-contacts changes --since <cursor> --limit N --json`
- **THEN** the CLI prints the same object `changes_since` returns

### Requirement: Person ID is the exported uid
Every export SHALL carry the `person_id` as the record's stable identifier so consumers key on it.

#### Scenario: vCard, JSContact, CSV and JSON exports
- **WHEN** a person is exported
- **THEN** vCard output carries `UID:urn:uuid:<person_id>`, JSContact output carries `"uid": "urn:uuid:<person_id>"`, and CSV and JSON output carry a `person_id` column or key
- **AND** a merged-away or forgotten `person_id` is never written as the uid of an exported record

## MODIFIED Requirements

### Requirement: Downstream merge-event stream
The engine SHALL keep `merges_since(min_seq)` as a deprecated view over `merge_log` until it is removed in release 1.0.0, SHALL emit a `DeprecationWarning` on each call, and SHALL provide `change_cursor_for_merge_seq(seq)` so a consumer can move its watermark to `changes_since`.

#### Scenario: Incremental merge-event consumption
- **WHEN** a downstream consumer calls `merges_since(min_seq)` with its last processed `merge_log.seq`
- **THEN** the engine returns all standing `merge_log` entries with `seq > min_seq` ordered by `seq ASC`, each containing `seq`, `merged_from`, and `merged_into`, with `undo` entries as defined by `storage.merge_feed_since`
- **AND** a `DeprecationWarning` naming `changes_since` is emitted

#### Scenario: Rebuilds after migration are not reported as resets
- **WHEN** a rebuild runs after this change is migrated and a consumer calls `merges_since(min_seq)` with `min_seq` below its marker
- **THEN** no `rebuild` entry is returned for that marker, events before it are still returned, and merges recorded by re-anchoring with `cause = "rebuild"` appear as ordinary `merge` entries

#### Scenario: Moving a watermark to the change feed
- **WHEN** a consumer calls `change_cursor_for_merge_seq(seq)` with its `merges_since` watermark
- **THEN** it receives a cursor such that `changes_since(cursor)` returns exactly the feed events derived from `merge_log` rows with `seq` above the watermark, plus every non-merge event recorded after the newest of those rows
