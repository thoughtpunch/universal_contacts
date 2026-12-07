# Proposal: Contact facts ledger (`contact-facts-ledger`)

## Why

The roadmap's third agent question is **"Update what we know about this person's contact
data."** Today there is no safe way to answer it:

- `correct_person` overwrites `persons.preferred_name`; the old value survives only as text in
  `corrections`.
- `add_identifier` refuses a value another person holds, but there is no record of who said it,
  when it was true, or how sure we are.
- Organisation, title and department live in `identifiers`, which allows **one open holder per
  value**. Two colleagues at one employer cannot both hold an `org` row, so the second
  colleague's employer is dropped (`resolution.py`: "a soft key held by someone else cannot be
  stored on the new person").
- Addresses, birthdays, anniversaries and nicknames from a source are not stored at all.

This change makes Universal Contacts the **fact-rememberer** role in the roadmap. Every contact
fact becomes a sourced **Claim** with valid time and recorded time. A survivorship policy turns
the claims into the person card. An agent can add, replace, retire or retract values without
overriding the owner and without merging anyone.

It is not a CRM. It stores who a person is and how to reach them, and nothing else.

## What Changes

- **New `claims` table**: an append-only ledger of Claims, `{claim_id, person_id, field, value,
  value_normalized, params, source, source_record_id, asserted_by, valid_from, valid_to,
  recorded_at, retracted_at, supersedes}`. Fields are a closed set: `name`, `nickname`, `email`,
  `phone`, `handle`, `url`, `organization`, `title`, `department`, `address`, `birthday`,
  `anniversary` and `relationship`.
- **Survivorship**: the card is a deterministic projection of active claims. The order is owner >
  source (by trust rank) > agent > inferred, then recency. Multi-valued fields are a union with
  one preferred value. Conflicts are listed for review and never dropped.
- **`update_contact`**: one agent verb with `add | replace | retire | retract` ops, `source_note`,
  `expected_revision` (ETag, compare-and-swap), `idempotency_key`, `dry_run`, and
  `operation_may_have_completed` on ambiguous failure.
- **Hard identifiers never merge from a claim.** Adding an email, phone or hard handle that
  another person holds returns a conflict and queues a scored review candidate.
- **Agent claims stay agent claims.** They use `asserted_by=agent` until the owner promotes them
  with `promote_claim`. Agent and inferred hard identifiers do not enter the `identifiers`
  linking index.
- **Point-in-time reads**: `get_card(as_of=…, known_at=…)` and `field_history`.
- **Forget** purges the person's claims. No claim is written for a forgotten person.
- **Export**: vCard 4.0 (`UID:urn:uuid:<person_id>`, `PREF`, `PID`/`CLIENTPIDMAP`, `X-UC-*`
  parameters) and JSContact 2.0 Cards built from the card.
- **Migration**: existing identifiers, owner name corrections, alias facts and relationship facts
  become claims. `correct_person`, `add_identifier` and `assert_fact` (alias, relationship) are
  re-expressed as claim writes.
- **Change feed**: every committed write emits `claim_changed`, with field names and revision but
  no values. The feed itself comes from `stable-person-ids`.

## Capabilities

### New Capabilities
- `contact-facts`: claim semantics, field registry, survivorship, conflicts, `update_contact`,
  promotion, point-in-time reads. None of the existing capabilities covers fact semantics.

### Modified Capabilities
- `universal-schema`: the `claims` table, `persons.contact_revision`, `directory_cards.fields_json`.
- `identity-resolution`: claims never merge; owner retirement closes tenure; forget purges claims.
- `export`: claim-backed vCard 4.0 and JSContact export.

## Impact

- `storage.py`: additive DDL and a one-time backfill. `engine.py`: claim writes, card
  projection, `update_contact`. New `claims.py` (field registry, normalizers, survivorship;
  pure functions). New `jscontact.py`. `file_contacts.py`: richer export. MCP `update_contact`,
  `get_card`, `field_history`; CLI `claims`, `card`, `promote`.
- Depends on `stable-person-ids` (stable `person_id`, merge lineage, the `claim_changed` feed).
  `source-adapters-v1` and `agent-identity-api` build on this change.
- No new runtime dependency. vobject stays in the optional `vcard` extra.

## Prior Art

**Reused from this repository:** the time-sliced `identifiers` table and its tenure triggers stay
the exclusive linking index. `record_identifier_release` closes a tenure.
`correction_idempotency_keys` holds idempotency keys. `corrections` stays the owner-action audit
log. The `read_owner_facts` merge-lineage CTE reads claims across merges. `same_person.py`
provides state-bound tokens. `normalization.normalize` and `normalize_phone_e164` normalize
values. `merge_candidates` and `matching.py` handle review.

**Reused as ideas** (see [entity resolution and standards](../../../docs/research/2026-12-07-entity-resolution-and-standards.md) §3.1–3.3, [agent memory](../../../docs/research/2026-12-07-agent-memory-systems.md) §1, [msgvault](../../../docs/research/2026-12-07-msgvault-hermes-openclaw.md) §1.2–1.3):
- Graphiti's bitemporal edges: invalidate, never delete.
- Informatica and Reltio per-field survivorship with a trust rank and a stored winning rule.
- Google People `FieldMetadata {primary, source}`.
- vCard `PID`/`CLIENTPIDMAP` (RFC 6350) and JSContact 2.0 (RFC 9553, RFC 9982).
- msgvault `etag`/`revision`, idempotency keys, `operation_may_have_completed`, conflicts that
  stay reviewable, and creation that refuses a known contact point.

**Built here, and why:**
- The bitemporal claims table. XTDB is overkill; the research recommends copying the model in
  two SQLite tables.
- The survivorship projection. It must encode "owner > source > agent > inferred", which no
  library does.
- The JSContact converter. No maintained Python library was found.

**Why a new table rather than generalising `identifiers` or `corrections`:**
- `identifiers` enforces one open holder per value. That is right for linking and wrong for
  facts: colleagues share an employer, and families share a landline and an address.
- `corrections` is an action log. It has no valid time and no per-value state.
- Generalising either table would break the invariant it exists to keep.
- The new table holds facts. `identifiers` keeps linking. `corrections` keeps auditing.

## Out of scope

Notes, interactions, tasks, deals, cadence, scores, photos and custom fields. Changes to the
matching scorer: whether it should read organisation from claims is `agent-identity-api`'s call.
Writing claims back to external books (`source-adapters-v1`). Per-source mapping of new fields
(`source-adapters-v1`).

## Open questions

1. Should MCP writes confirmed by the client count as `owner`? This proposal says `agent`,
   following the roadmap's proposed answer to open owner decision 2.
2. The JSContact vendor-extension prefix must be a domain the project controls. Which one?
3. Should `note_person` be retired? It stores free text, which this vault excludes.
4. Default source trust ranks are set per adapter manifest. Does the owner want to override them
   per field or only per source?
