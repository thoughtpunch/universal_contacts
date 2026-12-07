# Roadmap to 1.0: the contacts vault for agents

**Goal:** the best identity searcher, linker and fact-rememberer for agents in the world.

Universal Contacts 1.0 is to people what msgvault is to messages: a local-first vault that
agents such as Hermes, OpenClaw, Claude Code and Codex consult and update. It answers three
questions that no agent memory system answers well today:

1. **"Is this this person?"** Given a handle, an address, a name or a partial description,
   which person in the vault is it, how sure are we, and why?
2. **"Are these two the same person? How confident?"** A calibrated answer with reasons for
   and against, which abstains when the evidence is too thin.
3. **"Update what we know about this person's contact data."** Record a new number, a new
   employer or a retired address with its source and the time it was true, never losing the
   old value and never letting an agent's guess override what the owner said.

It is **not a CRM**. It stores who a person is and how to reach them: names, identifiers,
handles, organisation and title, addresses, dates, URLs and owner-stated relationships
that bear on identity. It does not store interactions, notes, deals, tasks, cadence or
scores. Those belong in a consumer (Hermes memory, a CRM, OpenClaw Knowledge) that keys its
rows on our stable person ID. We can power CRM-like uses and identity mapping. We are not
one.


## Now: clean contacts (no new changes needed)

The owner's goal today is a clean address book on every device. Codex and agy, asked independently
on 2026-12-07, agreed that **none of the changes below are needed for that**; the existing tool
plus Contacts.app and Google Contacts get there in an afternoon:

1. **Back up**: a Contacts.app archive and a Google Contacts export.
2. **Remove the reviewed dead cards**: the tool's removal list is turned into a Contacts.app group
   ("To Delete") by a script the owner runs in Script Editor; the owner spot-checks the group and
   deletes it. Contacts.app syncs the deletes to iCloud and Google; the archive is the undo.
3. **Apply the merges and name fixes in Contacts.app** (Merge Selected Cards, Card ▸ Look for
   Duplicates) and Google Contacts (Merge & fix), using `ucontacts merges --json` and
   `ucontacts dupes --json` as the worklist. Do not round-trip through the tool's vCard export:
   it carries only names, emails and phones and would drop photos, notes, birthdays and titles.
4. **Check** both web accounts and the phone.

Everything below is the **long-term roadmap** for the agent-facing identity tool. It has no date.
Pick a change up only when a real consumer needs it; the first candidates are `owner-name-fixes`
(if merging keeps happening in the tool) and a read-only pilot of the existing MCP server in
Hermes. Both reviewers called the full plan over-engineered for a single user; treat its scope
as a ceiling, not a commitment.

## Roles

| Role | What it means here | 1.0 change |
|---|---|---|
| Identity searcher | `resolve` and `search` find the person behind any reference, ranked, with a match level, a probability and a reason | `agent-identity-api` |
| Linker | `observe` links new evidence to a person; hard identifiers link, everything else is a reviewed candidate | `agent-identity-api` |
| De-duper | Fellegi–Sunter review queue with evidence-bound review tokens, veto, undo, split | `agent-identity-api`, `name-folding-and-scorer-v3` (existing scorer) |
| Source of truth | Stable person IDs that survive merge, undo, split and rebuild; one store connection and maintenance lock; a change feed downstream stores follow | `person-id-registry`, `staged-rebuild-and-feed` |
| Gatekeeper | Agents look up and propose; the owner commits in the terminal with `ucontacts decide <token>`; receipts make retries safe; an audit log without personal data | `agent-permissions-and-receipts` |
| Forgetter | Forget erases a person's values from every store we write and keeps them from coming back on re-import | `forget-erasure` |
| Fact-rememberer | Contact facts stored as sourced claims with valid time and recorded time; survivorship decides the card | `contact-facts-core`, `linkable-keys-and-holder-rule` |
| Librarian | Provenance for every value, `history` for every person, audits, and an evaluation set that proves accuracy | `identity-eval-and-calibration`, `owner-gold-set-audit` |
| Exporter | vCard 4.0, JSContact, CSV, JSON files keyed by `person_id` | `trusted-sources-and-exports` |
| Cleaner | The owner's reviewed deletes, merges and enrichments pushed back to the macOS address book (and through it to iCloud and Google) as a reviewable, crash-safe, undoable plan | `contacts-writeback-removals`, `contacts-writeback-updates-and-merges`, `contacts-writeback-forget` |

## Prior art: what we reuse and what we build

The research behind this section is summarised in [research notes](#research-notes).

**Reused, unchanged:** the official MCP Python SDK; Click; the Apple Contacts framework through
PyObjC (the existing `macos` extra); python-phonenumbers;
email-validator; nameparser; nicknames; RapidFuzz; vobject; SQLite with FTS5.

**Reused as ideas, not code:**

- **msgvault** (2.2k★, MIT): observed identifiers kept apart from curated people; "names
  alone never combine people"; review tokens bound to an evidence snapshot; merge with
  revisions and idempotency keys; retired UIDs that redirect; write families that are off by
  default and hidden until enabled; an opaque-cursor change feed with `has_more` and
  `complete_through`; `operation_may_have_completed`; skills installed with a generation
  marker and a CI drift test.
- **Senzing**: `why`/`how` explanations, a match key such as `+EMAIL+NAME-PHONE`, a small
  closed set of match levels, demoting identifiers shared by many people, search by
  attributes, and what-if resolution of a record that is never stored.
- **Graphiti (Zep)**: bitemporal facts (when it was true, when we learned it) and
  invalidation instead of deletion.
- **Reltio / MDM practice**: merged-away IDs redirect to the survivor and are never reused;
  scores order the queue, rules decide merges; per-field survivorship.
- **JSContact (RFC 9553, updated by RFC 9982)**: the export and wire shape for a contact card.
- **Binette et al. (2024)** and B-cubed metrics: how to evaluate entity resolution from a
  sample of resolved people.
- **Agent Plugins v1.0.0 and agentskills.io**: one package installs in Hermes and OpenClaw.

**Not adopted:** Splink (measured: slower ingest, +195 MB, no accuracy gain at a few thousand
people; see the closed `feat/splink-linkage` experiment). Senzing (proprietary, 500-record
cap without a licence). Any LLM-decided merge: an LLM may propose, never merge.

**Built here, because nothing else does it:** a person-identity layer for agents that
combines hard-identifier linking, a calibrated and explainable same-person probability that
can abstain, reversible merges with vetoes, owner assertions that outrank inference,
field-level provenance with valid time, forget that survives re-import, stable IDs with a
change feed, and an MCP surface small enough for an agent's context. The research found no
open project with this combination, and no benchmark that measures person-identity accuracy;
we build that benchmark too.

## Principles

1. **Never guess a merge.** Only a valid, unambiguous hard identifier or an owner decision
   merges. Everything else is a ranked, explained candidate.
2. **Abstain out loud.** "Not enough evidence" is an answer with its own level, not a low
   score.
3. **Owner beats source beats agent beats inference.** An agent's write is a sourced claim;
   it never silently overrides what the owner said.
4. **Nothing is lost.** Values are superseded or retracted, never overwritten. Merges are
   undoable. A forgotten person stays forgotten across re-import.
5. **Stable IDs.** A person ID handed to an agent keeps working: after a merge it redirects,
   after a rebuild it is the same ID.
6. **Small surface.** About fifteen tools, responses under 12,000 characters, cursors for the
   rest.
7. **Identifiers are validated before they link.** A placeholder or truncated value (a bare
   `linkedin.com/in`, an old `/pub/` URL, `info@`) is evidence at most, never a hard key.
8. **Contact text is untrusted.** Names and notes can carry prompt injection. Tool output
   says so; the skill says so.
9. **Local and private.** No network unless a source needs it, aggregates only in logs. The
   store relies on FileVault; at-rest encryption is an owner option (row 6), not a default.
10. **Earn complexity.** Each change states the agent question it serves. Anything that does
   not serve the three questions waits until after 1.0.

## Shared vocabulary (every 1.0 change uses these exact terms)

### Person ID
`person_id`: an opaque, stable string (UUID v7 form for new people; existing canonical IDs are
kept as they are). Exports carry it as `uid` = `urn:uuid:<person_id>`; everywhere else it is
the bare string. A merged-away `person_id` resolves to its survivor with `redirected_from`. A
forgotten `person_id` resolves exactly like an unknown one. IDs live in a durable registry that
no rebuild deletes; claims, vetoes and decisions reference the registry, not the projection.

### Match level
A closed set, returned by `resolve`, `compare` and the review queue:

| Level | Meaning | Basis |
|---|---|---|
| `same` | Already one person, or the owner bound this exact reference to them | `identifier`, `owner` |
| `likely_same` | Probability ≥ 0.95, not yet merged | `scored` |
| `possibly_same` | 0.20 ≤ probability < 0.95, or the scorer's exact-full-name exception | `scored` |
| `unlikely_same` | Probability < 0.20 with some shared evidence | `scored` |
| `different` | The owner vetoed the pair, or established negative evidence (a contested or conflicting hard identifier) | `owner`, `conflict` |
| `insufficient_evidence` | Nothing beyond a common name or a first name | `insufficient` |

Precedence, first match wins: a standing veto or contested identifier (`different`) beats
hard agreement; then `same`; then the scored bands; then `insufficient_evidence`. An owner
alias is retrieval evidence, not a binding, unless the owner bound that exact reference and no
competing evidence exists.

`0.20` is the scorer's existing review threshold. `0.95` is a **new** agent decision
threshold introduced by `agent-identity-api` and validated by
`identity-eval-and-calibration`. `probability` is the scorer posterior, published as a
calibrated number only for populations the evaluation has validated, and `null` when the basis
is not `scored`.

### Explanation
Every answer about identity carries `match_key` (Senzing-style, e.g. `+EMAIL+NAME-PHONE`),
`reasons_for`, `reasons_against` (plain sentences) and `basis`.

### Claim
A contact fact: `{claim_id, person_id, field, value, source, asserted_by, valid_from,
valid_to, recorded_at, retracted_at, supersedes}`. `asserted_by` is one of `owner`,
`source`, `agent`, `inferred`. The person card is a projection of active claims under the
survivorship policy.

### Change event
One feed for downstream stores: `merged`, `unmerged`, `split`, `forgotten`, `claim_changed`
(with `contact_revision`), `person_created`, `dormant`, `reactivated`. A consumer starts from
an atomic baseline snapshot that carries a sequence watermark, then walks the feed. One cursor
codec for engine, CLI and MCP; each walk captures an upper sequence; `complete_through` is the
last **delivered** sequence, never a timestamp; `invalid_cursor` means restart from the
baseline.

### Authority (who may make an identifier link)
Only **trusted sources** gain linking authority: the owner, and address-book sources the owner
configured (Apple Contacts, file imports, a vdir snapshot). **Agent evidence** — `observe`,
agent JSONL pushes, msgvault participants, MCP `update` — may use an existing linkable key to
*locate* a person, but every new value it brings is stored as an `agent` claim with no linking
authority until the owner promotes it. Authority is stamped at the ingestion boundary and kept
through replay and migration. Every ingest path (sync, import, activation, replay, observe)
holds a record that would bridge two distinct live people for owner review instead of merging.

### Owner decisions over MCP
A tool argument or a confirmation token is not human approval. Merge, split, undo, veto
override and review accept/reject are **previewed** over MCP and committed by the owner through
the CLI (`ucontacts decide <token>`), unless the owner started the server with an explicit
per-family delegation flag, in which case the decision is recorded as `decided_by:
agent_delegated` and stays undoable. Forget is never delegable. Ordinary contact updates are
attributable `agent` claims and need no owner step.

### Write families and scopes
`read` (always), `observe` (agent evidence and agent claims), `review` (queue decisions),
`merge` (merge, split, undo), `admin` (forget, set owner, import, promote). One authorization
matrix in `agent-permissions-and-receipts` (row 2b) decides, per family and per surface, whether a call may preview,
commit, or neither; scoped tokens are re-checked for expiry and revocation at commit, not only
at launch. Families other than `read` and `observe` are hidden from `tools/list` until
enabled.

### Untrusted content
Tool output marks contact-supplied text with one wire field, `content_warning`.

## Long-term changes and order

Order rule: **owner value first, on a safe foundation, with no change depending on a later one.**
Each row is one OpenSpec change (one landing unit). Rows marked ∥ can run in parallel with the
row above. Revised 2026-12-07 after Codex and agy reviewed the order (both found a 4→7→5→4
cycle, contracts owned twice, and the owner's removals waiting behind work they don't need), and
again the same day when the owner dropped the "vault" bundle (see [Why no vault](#why-no-vault)).

```
Phase 0  Now          0a owner-name-fixes ∥ 0s writeback-feasibility-spike → 0b close-out
                      (incl. the stricter bridge rule) → 0c owner-bridge-review
Phase 1  Foundation   1a person-id-registry (incl. store connection + maintenance lock) →
                      2b agent-permissions-and-receipts
Phase 2  First owner  W1 contacts-writeback-removals (the ~477 removals, if the spike proves safe)
         release      ∥ 2c forget-erasure → 1b staged-rebuild-and-feed
Phase 3  Full owner   3a contact-facts-core → 3b linkable-keys-and-holder-rule →
         release      4a trusted-sources-and-exports → 5 location-enrichment →
                      W2 contacts-writeback-updates-and-merges ∥ W3 contacts-writeback-forget
Phase 4  Agents       7a name-folding-and-scorer-v3 → 7b agent-identity-api →
                      4b agent-evidence-adapters ∥ 8a identity-eval-and-calibration →
                      8b owner-gold-set-audit ∥ 9a agent-mcp-surface-v1 → 9b cli-json-parity →
                      6 store-encryption (optional, off by default) →
                      10 agent-packaging + joint 1.0 gates
```

| # | Change | Scope | Depends on |
|---|---|---|---|
| 0a | `owner-name-fixes` | Merge picks the best name in the merge transaction (owner assertion > corroborated full source name > fragment/handle; conflicting credible names, incl. former names, are asked); undo restores a merge-induced name without losing later owner edits; `accept_merge` inherits owner assertions; `rename` wraps `correct … preferred_name` and keeps the old name as a variant | — |
| 0s | `writeback-feasibility-spike` | Synthetic Contacts on the target macOS and account types (iCloud, Google, On My Mac): can a foreign edit made just before a delete or multivalue update be recovered with full payload from change history? Decides whether automated deletes ship (W1) or the owner gets a removal preview plus an owner-operated workflow | — |
| 0b | Close out baseline | Owner confirms `merge-provenance-undo` task 1.1; archive `probabilistic-matching` and `add-read-only-mcp` independently; rebase and land the stricter bridge rule (`fix/ingest-hardening-review3-full`), keeping undo tests for historical import merges | 0a |
| 0c | `owner-bridge-review` | A card whose identifiers touch two existing people is held as **one item per card**: shows which fields point to each person; actions attach to A / attach to B / keep separate / defer; bound to the card revision; disputed values kept as evidence; a rejection is scoped to the card. Replaces the current "are A and B the same?" pair | 0b |
| 1a | `person-id-registry` | Registry, `person_records` (incl. explicit-target rebind for a restored card), `contact_revision`, lifecycle, migration runner; the one store connection `connect_store` (plain SQLite; SQLCipher only once row 6 is enabled), cross-process maintenance lock, `vault_meta`, `secure_delete` and FTS5 `secure-delete` | 0b |
| 2b | `agent-permissions-and-receipts` | Policy matrix for the tools that exist (MCP rows updated in 9a) plus a separate CLI-only table (`push.*`), scoped agent tokens under a private-file rule, decision tokens + `pending_decisions` + `ucontacts decide <token>`, one error table, `operation_receipts`, audit log | 1a |
| W1 | `contacts-writeback-removals` | Native-card inventory (incl. unactivated and unmapped cards, protected Me card, losses by account); `push remove/keep`; delete-only `plan/apply/undo` with archive (in the store), journal, receipts, reconcile, restore to the original person; per-account sync verification. Writes no field values, so it needs no claims | 0s, 1a, 2b |
| 2c | `forget-erasure` | Tombstones, purger registry, generic `forget_jobs` protocol for external stores (fake store tested; eval labels plug in at 8b), transfer-key | 1a, 2b |
| 1b | `staged-rebuild-and-feed` | Staged atomic rebuild on the store connection (encrypted or not), change events, signed cursor, baseline snapshot, `feed.reset_epoch` | 1a, 2c |
| 3a | `contact-facts-core` | `claims` (field set incl. `location`, `phone_location`), sole owner of `claim_allocations`, bitemporal survivorship, `update_contact`, CLI-only promotion, authority backfill + `ucontacts migrate origin`; emits `claim_changed` through 1b's feed | 1a, 1b, 2b, 2c |
| 3b | `linkable-keys-and-holder-rule` | Identifier validation, issuer-scoped `link_key`, `key_status`, tenure reconcile driving `identifiers` | 3a |
| 4a | `trusted-sources-and-exports` | Apple mapping (incl. postal addresses and labels), file/vCard 4.0/JSContact, vdir snapshots, `person_id` exports | 1a, 2c, 3a, 3b |
| 5 | `location-enrichment` | `location` from owner/source, `phone_location` derivation, `ucontacts enrich location`, engine read model only | 1a, 2c, 3a, 4a |
| W2 | `contacts-writeback-updates-and-merges` | Per-native-card sync hook, `push_writes` read-back ledger, field updates from claims, in-account dedupe, `--home` cross-account merges, loss accounting; inferred values never pushed | W1, 3a, 3b, 4a, 5 |
| W3 | `contacts-writeback-forget` | `forget_delete` keyed by record tombstone + archive erasure | W1, 2c, 3a |
| 7a | `name-folding-and-scorer-v3` | `anyascii` replaces `unidecode` (modifies the baseline normalization spec), compound/reversed/short names, scorer fs-2026.12-3 | 3b |
| 7b | `agent-identity-api` | Retrieval indexes (city from `location`; `phone_location` on opt-in), resolve/compare/observe/how/why, review tokens, shared schemas | 1a, 2b, 2c, 3b, 5, 7a |
| 4b | `agent-evidence-adapters` | msgvault and JSONL evidence through `observe` | 4a, 7b |
| 8a | `identity-eval-and-calibration` | Synthetic families + frozen FEBRL + calibration + `ucontacts eval run --gate`; wrong-attachment counting | 5, 7b |
| 8b | `owner-gold-set-audit` | Owner labels (encrypted iff the store is) wired to 2c's `forget_jobs`, report-only audit | 1a, 2c, 8a |
| 9a | `agent-mcp-surface-v1` | The 14 tools, wire schemas from the engine, matrix rows, guide text, budget guard | 1b, 2b, 2c, 3a, 5, 7b, 8a |
| 9b | `cli-json-parity` | `ucontacts <verb> --json` parity with every tool, `ucontacts schema --json` | 9a |
| 6 | `store-encryption` | **Optional, off by default.** SQLCipher at rest behind `connect_store`, turned on per home by `vault encrypt`; key file/keychain (refuses a raw key env var); `vault backup/restore` (restore calls `feed.reset_epoch`). No earlier row depends on it | 1a, 1b, 2b, 8b |
| 10 | `agent-packaging` | Wheel + licence audit, skills, plugin, four-client acceptance (plain and encrypted homes), encryption documented as an option, stdio p95 latency on synthetic-10k, upgrade test, ordered archive rehearsal | 2b, 6, 7a, 8a, 9a, 9b |

The MCP stdio latency gate and the client acceptance run are joint gates measured after 9a and 10
both land, so no change depends on a later one.

**Single owners for shared contracts:** row 1a (`person-id-registry`) owns the person_id
registry and its `contact_revision`, the one store connection `connect_store`, the maintenance
lock and `vault_meta`; row 2b (`agent-permissions-and-receipts`) owns the
authorization matrix, decision tokens, `pending_decisions` and `ucontacts decide <token>`, the
one error table and `operation_receipts`; row 2c (`forget-erasure`) owns forget
(tombstones, the purger registry, `forget_jobs`); row 3a (`contact-facts-core`) owns `claims` and
`claim_allocations`; row 3b (`linkable-keys-and-holder-rule`) owns the identifier tenure, holder
and issuer rule (contest, sharing, issuer scoping); row 7b (`agent-identity-api`) owns match
levels, bands and `review_eligible`; row 9a (`agent-mcp-surface-v1`) owns the MCP catalogue and
wire schemas, imported from the engine schemas; row 6 (`store-encryption`) owns the optional
SQLCipher branch of `connect_store`, key custody and `vault encrypt/backup/restore`.

**One requirement, four modifiers:** rows 0b (through the `probabilistic-matching` archive), 0c
(`owner-bridge-review`), 3b (`linkable-keys-and-holder-rule`) and 7b (`agent-identity-api`) each
MODIFY the identity-resolution requirement "Hard-identifier auto-merge and ambiguity
fail-closed". They are reconciled in archive order **0b → 0c → 3b → 7b**: each later delta is
rebased on the requirement text the earlier archive synced, so no archive drops another's
scenarios.

An ordered archive rehearsal (archive every row in order on a scratch branch, `openspec
validate --all --strict` after each) is part of the release gate.

### Why no vault

"Vault" bundled three things; the owner unbundled them on 2026-12-07 under principle 10.
**Permissions** (2b) and **forget** (2c) are required as soon as agents connect: agents look up
and propose, the owner commits, retries are safe, and a forgotten person stays forgotten.
**At-rest encryption** is optional (row 6) because FileVault already covers a lost laptop; it
matters mainly when the file leaves the Mac (backups, sync) or a shell-capable agent could read it
directly. So nothing on the owner path depends on it, and it lands after the first owner release.
The product's store keeps the names `vault_meta` and the `ucontacts vault …` command group.

### Cut from 1.0 on review (2026-12-07)

- **Direct CardDAV and Google People API write targets** and their OAuth lifecycle. 1.0 ingests
  non-Apple books from an owner-managed, read-only vdir snapshot (vdirsyncer, BSD-3, ~1.9k★)
  through the existing file importer. Write-back itself is **in** 1.0 by owner directive
  (2026-12-07) as rows W1–W3 (`contacts-writeback-removals`,
  `contacts-writeback-updates-and-merges`, `contacts-writeback-forget`; split from the former
  `contacts-writeback`), through the one local Contacts framework target, which Contacts.app
  syncs to iCloud and Google, and only as far as row 0s's verdict allows; its journal, receipts and reconcile close the
  second-commit-boundary risk that caused the original cut.
- **Downstream-specific mappers** (Honcho, OpenClaw Knowledge, msgvault maps): consumers key
  on `person_id` and read the feed; the maps come after 1.0.
- **Fitting a calibration map on the owner's labels**: 1.0 reports calibration on the owner
  sample and fits only on synthetic and public data.
- **Bulk MCP export and resource templates**: export stays a local CLI command.

## 1.0 release gate

1.0 ships when all of these hold, measured at a named commit:

- The changes above are archived in order and their specs synced.
- **Zero wrongful automatic merges**, counted at the moment each merge commits against
  source-record truth (not after later undo), with explicit zero-false-merge scenarios for
  bridges, recycled identifiers, shared values and vetoes, and a minimum sample per family.
- On the synthetic benchmark and a frozen public FEBRL regression, reported **per family**:
  `resolve` returns a correct `resolved` answer for ≥ 0.98 of answerable queries with resolved
  precision ≥ 0.995, abstains on ≥ 0.95 of unanswerable ones (these three are gated
  separately), and expected calibration error of published probabilities ≤ 0.05.
- Retrieval: "Bob from Acme"-style name-plus-organization queries, mononyms, family-first and
  cross-script names are release scenarios; blocking recall@20 and p95 end-to-end latency are
  gated on a named 10,000-person fixture.
- On the owner's own audited sample (kept outside the repo): the same metrics are reported,
  aggregates only, never gating.
- A person ID survives merge, undo, split and rebuild end to end; the historical card, the
  current card and the linking index agree after a correction, a number transfer, a split and
  a replay.
- Forget erases the person's values from every store we write (claims, anchors history,
  relationships, replay records, receipts, FTS, WAL, evaluation labels) without touching a
  current holder of a transferred or shared value.
- Every default MCP response (serialized, and as the model sees it) is under 12,000
  characters; the default `tools/list` is under 20 KB.
- An immutable release candidate wheel installs with one command in Hermes, OpenClaw, Claude
  Code and Codex from a clean profile and answers the three questions in a scripted session;
  the same artifact is then promoted.
- If the owner enables encryption (row 6): a plaintext store is encrypted by one command under
  the maintenance lock, backups stay encrypted, and the three-question session passes on the
  encrypted store. A plain store (the default) passes everything else above.
- Address-book write-back, **conditional on row 0s's verdict** (`writeback-feasibility-spike`
  design D5):
  - Removals (`contacts-writeback-removals`): for every container type whose `delete` verdict
    is `proven`, on the fake contact store a crash injected at every apply step (after archive,
    after intent, after save, after outcome) followed by a sync yields zero authority increases
    (no written value governed at a higher tier than at plan time, and every carried source
    value naming its original Claim IDs), zero lost archives and the correct reconcile outcome;
    the history-proof scenarios pass; a sync racing a save and a unified-ID change record no new
    Claim; a foreign edit between check and save is preserved; `push undo` restores every
    deleted card of a scripted plan; no delete runs with an unaccepted loss; and on the owner's
    real store one reviewed plan of at most 10 deletes applies, syncs to the server (per-account
    verification) and undoes with zero authority increases, aggregates only. For every other
    container type, the owner-operated workflow (preview, archive, owner deletes in
    Contacts.app, reconcile, tally, restore) passes on the fake store and in one owner run. No
    automated delete runs on a container type without a `proven` verdict.
  - Updates and merges (`contacts-writeback-updates-and-merges`): multivalue updates apply
    automatically only on container types whose `multivalue_update` verdict is `proven`;
    elsewhere they are planned as owner-operated items. The same crash, race and foreign-edit
    scenarios hold for every automated write, and inferred values are never pushed.
  - Forget (`contacts-writeback-forget`): `forget_delete` obeys the same `delete` verdict; where
    it is not `proven` the items are owner-operated.
- Location (`location-enrichment`): no surface shows a `phone_location` as a stated location (it is labelled "area code suggests …"), no `phone_location` reaches `location`, the city index or a write-back plan, and a rerun of `ucontacts enrich location --yes` on an unchanged store writes nothing.
- 100% line and branch coverage; `openspec validate --all --strict` passes.

## After 1.0 (not now)

Locale-aware nicknames (Spanish and Portuguese diminutives), CRM adapters (HubSpot,
Salesforce, Twenty, Monica), Signal and Telegram, Microsoft Graph, active learning that
re-estimates match weights from review decisions, an HTTP transport beyond loopback, and an
optional LLM adjudicator that proposes but never decides.

## Open owner decisions

1. Product name for 1.0 (keep "Universal Contacts", or "contacts vault"), CLI name, and MCP
   server name (`contacts` proposed).
2. Licence and distribution: the package is "Proprietary" today, which rules out public PyPI.
   Until decided, the release candidate is installed from a private index or a git URL.
3. `merge-provenance-undo` task 1.1: keep all merge events through a projection reset
   (implemented) — confirm.
4. Per-family delegation of owner decisions to an agent (see "Owner decisions over MCP"):
   which families, if any, the owner wants to delegate by default (proposed: none).

Decided on review: agent writes are `agent` claims; the stricter bridge rule is adopted for
every ingest path in 1.0.

## Research notes

Three research passes on 2026-12-07 ([msgvault, Hermes, OpenClaw](research/2026-12-07-msgvault-hermes-openclaw.md); [agent memory](research/2026-12-07-agent-memory-systems.md); [entity resolution and standards](research/2026-12-07-entity-resolution-and-standards.md)) covered msgvault, Hermes Agent and OpenClaw
integration; agent memory systems (Graphiti, Mem0, Letta, Cognee, Supermemory, the MCP
memory server, GraphRAG, neo4j agent-memory); and entity-resolution products and standards
(Senzing, Tilores, AWS Entity Resolution, Reltio, Amperity, vCard 4.0, JSContact, CardDAV,
PROV-O, SQLCipher, ER evaluation). Findings that shaped a change are cited in that change's
proposal under "Prior art".
