# Tasks: Linkable keys and the holder rule (row 3b)

## 1. Decide
- [ ] 1.1 Owner answers the open question (`issuer_scoped` types)
- [ ] 1.2 Confirm row 3a is archived first

## 2. Validation and keys
- [ ] 2.1 `is_linkable_key` in `normalization.py` (role mailboxes, placeholders, truncated and non-person LinkedIn/Facebook URLs, empty handles); used by every tenure-opening and locating path; a test per rejected shape
- [ ] 2.2 `link_key` (issuer-qualified `scoped_value`, `issuer_missing` fail-closed); `lookup_identifier(value, issuer?, as_of)` with `issuer_required`

## 3. Holder rule
- [ ] 3.1 `key_status` (claimants counted first; shared → held → contested → unheld), exported for rows 7a/7b
- [ ] 3.2 `reconcile_tenure` as the only `identifiers` writer; call sites: every Claim transition, promotion, `migrate origin`, merge, undo, split, forget, replay before attachment; one contested review item per key
- [ ] 3.3 `update_contact`: `identifier_contested` and the shared outcome
- [ ] 3.4 Single-timeline agreement test (card, `lookup_identifier`, scoring, replay) through a correction, transfer, second and third claimant, split and replay

## 4. Remove quarantine stubs
- [ ] 4.1 `_resolve_blocked_hard` without `_quarantine_disputed_identifiers`; contested key + `ambiguous_hard_link` candidate
- [ ] 4.2 Cutover under the maintenance lock: reconcile every key; retire existing stubs' holdings; keep their veto pairs as history; aggregates-only report; rerun is a no-op
- [ ] 4.3 Projection-reset test: rebuilt `identifiers` equal the rows before the reset

## 5. Prove and document
- [ ] 5.1 A test for every scenario in both deltas, using only `example.com` and `+1555-01xx` data
- [ ] 5.2 100% line and branch coverage of new and changed code
- [ ] 5.3 AGENTS.md invariants: one holder rule (`key_status`); issuer-qualified linkable keys; `reconcile_tenure` is the only tenure writer; role mailboxes and placeholders are evidence only
- [ ] 5.4 `openspec validate --all --strict`; ruff on touched files; quote the commit measured at
