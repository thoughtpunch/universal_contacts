## 1. Decide
- [ ] 1.1 Owner decides the open question in proposal.md (merge_log through projection reset) — implemented "keep all events" meanwhile (a reset and the CLI `rebuild` delete no merge event, veto or correction; a `rebuild` marker separates history from re-derived merges; see proposal.md); awaiting the owner's confirmation

## 2. One merge primitive
- [x] 2.1 `merge.execute_merge` (BEGIN IMMEDIATE, live/owner/veto checks, `MergeSnapshot` v1, soft delete, exact `seq` repoint, FTS, projection, one `merge_log` event)
- [x] 2.2 Route owner merge, confirmed same-person merge, `accept_merge`, the automatic hard-key merge, and the owner fold through it; remove `storage.delete_person` from merge paths
- [x] 2.3 Additive `merge_log` migration + indexes; legacy event IDs
- [x] 2.4 Lineage CTEs and `merges_since` skip undone merges and undo rows

## 3. Undo
- [x] 3.1 `preview_undo` / `undo_merge` with the conflict table and a state-bound token checked under the write lock
- [x] 3.2 Restore person, identifiers, names, vetoes; reopen candidates; record the undo veto; append undo events
- [x] 3.3 `override_veto` on `preview_merge` / `confirm_merge`

## 4. Surfaces
- [x] 4.1 Engine `list_merges`, `get_person_merge_provenance`
- [x] 4.2 MCP `list_merges`, `preview_undo`, `undo_merge`; `get_person` adds `merge_provenance`
- [x] 4.3 CLI `merges`, `undo-merge`; `history` and `show` show provenance

## 5. Prove
- [x] 5.1 The nine-part test plan in proposal.md, including determinism and re-import after undo
- [x] 5.2 `openspec validate --all --strict`
