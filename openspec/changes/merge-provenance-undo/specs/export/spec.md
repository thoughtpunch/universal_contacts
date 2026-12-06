## MODIFIED Requirements

### Requirement: Downstream merge-event stream
The engine SHALL expose an ordered, typed merge-event watermark stream via `merges_since(min_seq)` so external stores can repoint references away from merged-away canonicals, reverse a merge that was undone, and learn that the store was rebuilt.

#### Scenario: Incremental merge-event consumption
- **WHEN** a downstream consumer calls `merges_since(min_seq)` with its last processed `merge_log.seq`
- **THEN** the engine returns events with `seq > min_seq` ordered by `seq ASC`, each carrying `seq` and `event`
- **AND** a merge that still stands is `{seq, event: "merge", merged_from, merged_into}`

#### Scenario: An undone merge reaches a consumer that already applied it
- **WHEN** a merge the consumer already read (`seq <= min_seq`) is undone afterwards
- **THEN** the next call returns `{seq, event: "undo", undoes_seq, restored, survivor}`, where `undoes_seq` is the `seq` of the reversed merge
- **AND** a consumer whose watermark is below that merge is shown neither the undone merge nor its undo, so a consumer reading incrementally and one reading from zero reach the same state

#### Scenario: A rebuild tells consumers to start over
- **WHEN** the identity projection was rebuilt after the consumer's watermark
- **THEN** the call returns `{seq, event: "rebuild"}` first, no event recorded before that rebuild, and then the merges recorded after it
