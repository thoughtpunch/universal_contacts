## ADDED Requirements

### Requirement: Atomic baseline snapshot
The engine SHALL provide `baseline_snapshot(kinds=None)` that returns, from one read transaction, every registry row (`person_id`, `status`, `redirect_to`, `contact_revision`), a signed `cursor` minted by the feed codec for that filter, and a `watermark` equal to the highest `change_events.seq` at that moment.

#### Scenario: Baseline under concurrent writes
- **WHEN** a merge commits while a baseline is being read
- **THEN** the baseline either reflects the merge and its watermark is at or above the merge's event `seq`, or reflects neither; it never shows the redirect without the matching watermark

#### Scenario: CLI baseline
- **WHEN** the owner runs `ucontacts changes baseline --out FILE`
- **THEN** FILE is JSONL whose first line holds `watermark` and whose other lines hold one registry row each, with no names or identifier values

### Requirement: One change feed with one cursor codec
The engine SHALL expose `changes_since(cursor=None, *, limit=100, kinds=None)` over `change_events`, with one cursor codec shared by the engine, the CLI and MCP that is the only way to mint a cursor, a per-walk upper sequence, `has_more` computed over events eligible under the filter, and `complete_through` equal to the delivered boundary that `next_cursor` signs.

#### Scenario: Starting from a baseline
- **WHEN** a consumer calls `changes_since(cursor)` with the signed cursor returned by `baseline_snapshot` and then follows `next_cursor` until `has_more` is false
- **THEN** it receives every event with `seq > watermark` up to the upper sequence captured on the first page, exactly once, in ascending `seq` order, each with `seq`, `event_id`, `kind`, `person_id`, `related_ids`, `contact_revision`, `fields`, `cause` and `recorded_at`

#### Scenario: Writes landing mid-walk
- **WHEN** new events are appended while a consumer is between pages
- **THEN** the current walk stops at its captured upper sequence with `has_more: false`, and the next call with the final `next_cursor` starts a new walk that delivers the new events

#### Scenario: complete_through is the delivered boundary
- **WHEN** any page is returned, including an empty page or a page shortened by `limit`
- **THEN** `complete_through` is the `seq` of the last event in the page, or the walk's upper sequence when no eligible event remains, and `next_cursor` signs exactly that boundary

#### Scenario: Filtered walk ends when nothing eligible remains
- **WHEN** a consumer walks with `kinds = ["forgotten"]` and the last `forgotten` event at or below the upper sequence has been delivered, while other kinds follow it
- **THEN** that page has `has_more: false`, and the next call starts a new walk instead of returning empty pages

#### Scenario: A surface trims a page
- **WHEN** the MCP layer keeps only the first n events of an engine page to fit its response budget and calls `page.truncate(n)`
- **THEN** `next_cursor` and `complete_through` point at the n-th event, `has_more` is true, and the next call delivers the dropped events; no event is skipped

#### Scenario: Ordinary agent write
- **WHEN** an agent's `observe`-family claim changes a card
- **THEN** the `claim_changed` event has `cause = "agent"`

#### Scenario: Unusable cursor
- **WHEN** a cursor fails its HMAC check under `feed_meta.cursor_key`, has an unknown version, carries another epoch, was minted for another `kinds` filter, or points past the newest `seq`
- **THEN** `changes_since` raises `InvalidCursorError` with `code = "invalid_cursor"` and a `user_action` telling the consumer to take a new baseline, and returns no events

#### Scenario: Event kinds and contents
- **WHEN** events are returned
- **THEN** `kind` is one of `person_created`, `merged`, `unmerged`, `split`, `forgotten`, `claim_changed`, `dormant`, `reactivated`; `claim_changed` carries the person's new `contact_revision` and the changed field names; `cause` is one of `ingest`, `owner`, `agent`, `review`, `agent_delegated`, `undo`, `split`, `forget`, `source_deleted`; no event carries a name, identifier value, note or reason text

#### Scenario: No rebuild event
- **WHEN** a rebuild publishes
- **THEN** no `rebuild` event exists; only `person_created` events for people created from never-projected records are appended

#### Scenario: Restore and migration
- **WHEN** the store is restored from a backup whose newest `seq` is below a consumer's cursor, or a migration resets the feed epoch
- **THEN** that consumer's next call returns `invalid_cursor`, and a consumer that takes a new baseline converges on the restored state

#### Scenario: Fresh and incremental consumers converge
- **WHEN** one consumer applies every page as mutations happen and another takes a baseline afterwards and walks from its watermark
- **THEN** both end with the same `person_id` → status, redirect and `contact_revision` mapping

#### Scenario: CLI access
- **WHEN** the owner runs `ucontacts changes --cursor C --limit N --json`
- **THEN** the CLI prints the object `changes_since` returns, with the same cursor strings

### Requirement: Person ID is the exported uid
Every file export SHALL carry `uid = urn:uuid:<person_id>`, and every other surface SHALL carry the bare `person_id`.

#### Scenario: Exports
- **WHEN** a person is exported
- **THEN** vCard output has `UID:urn:uuid:<person_id>`, JSContact output has `"uid": "urn:uuid:<person_id>"`, CSV and JSON output have a `person_id` column or key with the bare string, and no merged-away, dormant or forgotten `person_id` is written as an exported record's uid

## MODIFIED Requirements

### Requirement: Downstream merge-event stream
The engine SHALL keep `merges_since(min_seq)` as a deprecated view over `merge_log` until it is removed in release 1.0.0, SHALL emit a `DeprecationWarning` naming `baseline_snapshot` and `changes_since` on every call, and SHALL keep its existing output for events recorded before this change.

#### Scenario: Incremental merge-event consumption
- **WHEN** a downstream consumer calls `merges_since(min_seq)` with its last processed `merge_log.seq`
- **THEN** the engine returns events with `seq > min_seq` ordered by `seq ASC`, each carrying `seq` and `event`, where a merge that still stands is `{seq, event: "merge", merged_from, merged_into}`
- **AND** a `DeprecationWarning` naming `baseline_snapshot` and `changes_since` is emitted

#### Scenario: An undone merge reaches a consumer that already applied it
- **WHEN** a merge the consumer already read (`seq <= min_seq`) is undone afterwards
- **THEN** the next call returns `{seq, event: "undo", undoes_seq, restored, survivor}`
- **AND** a consumer whose watermark is below that merge is shown neither the undone merge nor its undo

#### Scenario: A rebuild tells consumers to start over
- **WHEN** the newest rebuild marker after the consumer's watermark was recorded before this change was migrated
- **THEN** the call returns `{seq, event: "rebuild"}` first, then the merges recorded after it
- **AND** a rebuild recorded after migration produces no `rebuild` entry and hides no earlier event, because it changed no `person_id`
