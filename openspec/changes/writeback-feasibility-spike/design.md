# Design: Prove Apple Contacts writeback before promising it

## Decisions

### D1. Where the probe may run

The probe refuses to start unless **all** of these hold, and it says which failed:

1. `--i-am-in-a-throwaway-account` is passed **and** the macOS user's home contains the marker file
   `~/.ucontacts-probe-account` created by `probe init`, which also records the account's short
   name; the probe refuses if the running user differs;
2. every card in every container either carries the probe note marker `ucontacts-probe:<run id>`
   or the store is empty at `probe init`;
3. every email in the store is under `example.com` / `example.org` and every phone is in
   `+1555-01xx`.

`probe init` seeds synthetic cards (names like "Probe Person 017") into each container. Any guard
failure aborts before the first write. The probe never reads `~/.universal_contacts`.

### D2. Trials

Each trial is `(macOS major, container type, operation, foreign-edit source, window)`:

| Axis | Values |
|---|---|
| container | `icloud`, `google`, `on_my_mac` (`exchange` = `not_tested`) |
| operation | `delete`, `multivalue_update` (replace the phone list from a read taken before the foreign edit), `restore_create` |
| foreign edit source | `local_process` (second process, different `transactionAuthor`), `remote_device` (second device on the same test account) |
| window | foreign edit after our read and before our save; foreign edit coalesced with a second foreign edit; update-then-delete; add-then-update |

Per trial the probe: reads and archives the card (vCard plus full key snapshot), records `T0`,
triggers the foreign edit, saves ours with an author tag, reads `changes_since(T0)` with every
archived key in `additionalContactKeyDescriptors`, and checks:

- **recoverable**: the foreign edit's event is present, ordered before ours, and its payload equals
  the foreign card state for every archived key (compared by canonical digest);
- **author**: our event carries our tag; the foreign one does not;
- **coalescing**: whether any event was merged away;
- **unreadable keys**: which keys the unsigned process cannot read (for example the note);
- **identity**: native ID before/after, unified ID churn, server identity if exposed;
- **sync**: for `remote_device` trials, whether the delete and a later restore appear on the second
  device, and the time to appear (bounded wait, default 10 minutes).

### D3. Verdict rule

A cell `(macOS major, container, operation)` is `proven` only if, across at least 20 trials per
foreign-edit source and window, every trial is recoverable with full payload, ordering and author
are correct, and no coalescing lost a foreign payload. One failure makes it `not_proven`. Cells not
run are `not_tested` and treated as `not_proven`. Unreadable keys do not decide the verdict; they
are recorded so W1's loss accounting lists them.

### D4. Verdict record and how writeback reads it

`writeback_feasibility.json` (schema version 1):
`{probe_commit, recorded_at, cells: [{macos_major, container, operation, verdict, trials, failures, unreadable_keys, server_identity, sync_seconds_p95}]}`.
It holds no contact data. `writeback/feasibility.py` (added by W1) loads it and answers
`mode(container_type, operation, macos_major) -> automated | owner_operated`; a macOS major or
container not in the file is `owner_operated`. Changing the file is a reviewed commit with the probe
output attached in the decision doc.

### D5. Conditional release gate (wording for the roadmap coordinator)

> Address-book removals (`contacts-writeback-removals`): for every container type whose
> `delete` verdict is `proven`, the crash matrix and history-proof scenarios pass on the fake
> store and one owner plan of at most 10 deletes applies, syncs to the server (per-account
> verification) and undoes. For every other container type, the owner-operated workflow
> (preview, archive, owner deletes in Contacts.app, reconcile, tally, restore) passes on the fake
> store and in one owner run. No automated delete runs on a container type without a `proven`
> verdict.

## Risks / Trade-offs

- **Twenty trials is a sample, not a proof.** A single failure flips the cell; the probe can be
  re-run on each macOS major before release.
- **Remote trials need a second device and test accounts.** If unavailable, `remote_device` cells
  are `not_tested` and the container is `not_proven`, which routes the owner to the safe workflow.
