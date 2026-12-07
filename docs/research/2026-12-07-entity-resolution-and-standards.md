# Research C: ER APIs, contact/identity standards, golden-record practice, evaluation, privacy

For `universal_contacts`: a local-first SQLite/CLI/MCP identity resolver for one owner and thousands of people.

- Researched 2026-12-07. This was read-only web research; no repo was modified.
- Marking convention: **[V]** = checked against a primary source this session. **[PK]** = prior knowledge, not re-verified this session; treat as unverified. **[VENDOR]** = vendor claim with no independent check.
- GitHub numbers come from `gh api repos/...` on 2026-12-07. The format is stars / license / last push.

---

## 0. Executive takeaways (design deltas for universal_contacts)

1. **Add an explanation verb for every resolved entity.** The products that serve callers best all return *why* along with *who*.
   - Senzing returns a per-record `MATCH_KEY` such as `+NAME+EMAIL-DOB`, an `ERRULE_CODE`, a `MATCH_LEVEL_CODE`, and a step-by-step `how` replay.
   - Reltio and Amperity return a rule or category plus a score.
   - Recommendation: give every record→person link a stored `match_key` string, a `rule_id`, a `level`, and a `score`. Expose them through `why(person_a, person_b)` and `how(person)`, which replays the merge-event log.
2. **Use a small, closed match-level vocabulary, separate from the numeric score.** Suggested levels:
   - `SAME` (resolved)
   - `POSSIBLY_SAME` (review queue)
   - `POSSIBLY_RELATED` (shares a household, employer or phone, but is a different person)
   - `DISCLOSED` (owner or source asserted the relationship)
   - `NOT_SAME` (veto)

   Reltio's practitioner guidance is to use the score to prioritise review and to control merges with rules and negative rules. That matches your current design: exact hard identifiers auto-merge, and Fellegi–Sunter scores only order the review queue.
3. **Make "search by attributes" the main agent verb.** It should return a ranked list of candidate entities, each with level, score and match_key, rather than a single answer. Every vendor has this shape: Senzing `search_by_attributes`, Reltio `_scoredmatches` for unsaved input, AWS `GenerateMatchId` with `CONSISTENT` processing, and PDL `/person/enrich` with `min_likelihood`. Add a `dry_run` / `virtual_entity` mode ("what would happen if I added this record?"), modelled on Senzing `get_virtual_entity_by_record_id` and AWS `GetMatchId`.
4. **Stable IDs after merge.** The loser ID must keep resolving and redirect to the survivor. Reltio does this: after a merge, both URIs reach the merged entity. Never reuse IDs. On split, the original ID stays with the largest or oldest part. Emit `merged` / `split` / `redirected` events so downstream caches can remap. You already have a merge-event feed; add a `resolve_id(id) -> current_id | tombstone` verb.
5. **Treat "generic" values as a first-class concept.** Following Senzing's principle-based ER, an identifier shared by many entities stops being a strong identifier. Examples are a company switchboard number, `info@` addresses, and a family landline. Automatically demote any hard identifier whose frequency in the owner's graph is above a small N. Without this, the exact-identifier auto-merge path produces "black-hole" clusters.
6. **Field-level provenance plus survivorship, not only record-level provenance.** Compute golden values per attribute. The order of precedence is:
   1. owner assertion (confidence 1.0, never overwritten)
   2. verified source (Google `metadata.verified`)
   3. source trust rank with time decay (Informatica pattern)
   4. recency
   5. a deterministic tie-break

   Store this as W3C PROV-shaped rows (entity / activity / agent) so it exports cleanly.
7. **Bitemporal attribute history.** Keep both valid-time ("this was her phone from 2019 to 2023") and transaction-time ("we learned this on 2026-03-02"). This lets agents answer "what was X's number when…" and lets undo work without losing facts. Two tables are enough in SQLite; you do not need XTDB.
8. **Export JSContact 2.0 (RFC 9982, May 2026) alongside vCard 4.0.** `uid` is now OPTIONAL in JSContact 2.0, and converters MUST NOT invent a uid when the vCard has none. Your canonical person ID should go in `uid` only when you intend it as a stable, exportable identifier.
9. **Evaluate on entities, not pairs.** Use the Binette et al. 2024 entity-centric framework: sample fully-resolved people, have the owner certify each cluster, and report B-cubed plus pairwise P/R. Owner review decisions are a biased sample because they come only from the uncertain band. Add a small stratified random audit set before calibrating.
10. **Agent access control.** MCP tool annotations (`readOnlyHint`, `destructiveHint`) are *hints* and do not enforce anything. Enforce capability per token on the server:
    - `read` = search, why, get
    - `propose` = queue a merge or edit for owner review
    - `write` = apply
    - `admin` = forget, split, export
    - Default agents to `read` + `propose`.

---

## 1. Commercial / real-time ER APIs

### 1.1 Senzing

- URLs: https://senzing.com/principle-based-ER/ · https://senzing.com/docs/tutorials/get_entity_response/ · https://senzing.com/docs/python/3/g2engine/how · https://senzing.com/docs/flags/4/ · MCP: https://senzing.com/docs/agentic/ , https://mcp.senzing.com/mcp
- **License and pricing [V]:**
  - The SDK is proprietary. The current pricing page says that without a license it runs in evaluation mode capped at **500 records**; a free evaluation licence is available on request.
  - Older pages and AWS Marketplace listings say 100K. A January 2026 press release says 250K on AWS.
  - Paid tiers start at roughly $58.5K/yr for 10M data-source records (https://senzing.com/pricing).
  - GitHub SDK wrappers such as `senzing-garage/sz-sdk-python` are Apache-2.0, but the engine they wrap is not open.
  - **Verdict:** not adoptable for a free local-first tool, because the engine licence and the 500-record cap conflict with thousands of people. Its *API shape* is the best model to copy.
- **MCP server [V]:**
  - The official `mcp.senzing.com` server is a **documentation, mapping and code-generation assistant**. Its tools are `mapping_workflow`, `analyze_record`, `generate_scaffold`, `sdk_guide`, `search_docs`, `explain_error_code`, `get_sample_data`, and others. It does **not** expose live entity verbs, and the page says it "never sees your data".
  - A community `jbutcher21/senzing-mcp-server` (local Python MCP server over the SDK) appeared in directory listings. `gh api` returned 404 for it, so it is renamed, private or deleted.
  - Takeaway: there is no prior-art "ER engine as MCP server" with real resolution verbs at production quality. Your MCP server would be novel here.
- **Entity and record model [V]:**
  - `get_entity` returns `RESOLVED_ENTITY` with these fields: `ENTITY_ID`, `ENTITY_NAME`, `FEATURES`, `RECORD_SUMMARY`, and `RECORDS[]`.
  - Each record carries `DATA_SOURCE`, `RECORD_ID`, `MATCH_KEY`, `MATCH_LEVEL_CODE` and `ERRULE_CODE`. The first record that formed the entity has empty strings for these.
  - `RELATED_ENTITIES[]` carry `MATCH_LEVEL_CODE` (e.g. `POSSIBLY_SAME`, `POSSIBLY_RELATED`), `MATCH_KEY`, `ERRULE_CODE`, `IS_DISCLOSED` and `IS_AMBIGUOUS`.
  - Match-key syntax: `+` means the feature contributed to the match, and `-` means an exclusive feature conflicted (e.g. `+NAME+ADDRESS-DOB`).
- **Relationship levels [V/PK]:**
  - Records that resolve get `RESOLVED`.
  - Related entities get `POSSIBLY_SAME` (a near-duplicate held apart) or `POSSIBLY_RELATED` (shares some features).
  - "Disclosed" relationships are those a source explicitly asserts. They are flagged with `IS_DISCLOSED=1`, not with a separate level code [V].
  - A `NAME_ONLY` level exists in older docs [PK, unverified].
- **Verbs** (from the v4 flag index [V]):
  - `add_record`, `delete_record`
  - `get_entity_by_entity_id` / `get_entity_by_record_id`
  - `search_by_attributes` (with an optional search profile)
  - `why_entities`, `why_records`, `why_record_in_entity`, `why_search`
  - `how_entity_by_entity_id`
  - `get_virtual_entity_by_record_id`
  - `find_path`, `find_network`
  - `reevaluate_*` [PK]
- **`how` output [V]:**
  - `HOW_RESULTS.RESOLUTION_STEPS[]`: each step has `VIRTUAL_ENTITY_1/2`, `INBOUND_VIRTUAL_ENTITY_ID`, `RESULT_VIRTUAL_ENTITY_ID`, and `MATCH_INFO {MATCH_KEY, ERRULE_CODE, FEATURE_SCORES{feature:[{INBOUND_FEAT, CANDIDATE_FEAT, FULL_SCORE, SCORE_BUCKET, SCORE_BEHAVIOR}]}}`.
  - `FINAL_STATE`: `NEED_REEVALUATION` and `VIRTUAL_ENTITIES`.
  - This is a replayable merge tree, the same thing your merge-provenance log already holds.
- **Incremental semantics [PK]:** `add_record` resolves in real time. With the `with_info` flag it returns `AFFECTED_ENTITIES`, the entity IDs created, changed or dissolved. Downstream consumers use that to invalidate caches. This is the pattern for your merge-event feed.
- **Principle-based ER [V, VENDOR]:**
  - There are no trained thresholds. Roughly 30–35 general principles are built from per-attribute behaviours:
    - **frequency**: does one, few, many or very many entities share the value
    - **exclusivity**: does an entity typically hold just one value
    - **stability**
  - Candidate selection ignores **generic** values, e.g. a toll-free number shared by hundreds of people.
  - When a value turns generic later (say, a shared SSN), earlier records are re-evaluated.
  - "Entity-centric learning": a new record is compared against the whole accumulated entity, not record-to-record.
- **Takeaways for us:**
  1. Adopt the `MATCH_KEY` string convention verbatim. It is compact, LLM-readable and diffable.
  2. Implement a frequency/exclusivity profile per identifier type, plus generic-value demotion.
  3. Compare against entity features (the union over member records), not just pairwise.
  4. Offer `why(a,b)`, `how(person)`, `search(attrs)` and `virtual(records)`.
  5. Make `reevaluate` an explicit operation after any veto or split.

### 1.2 Tilores

- URLs: https://docs.tilotech.io/tilores/ · LangChain tool: https://python.langchain.com/docs/integrations/tools/tilores
- Licensing:
  - Commercial serverless SaaS on AWS. The core is patented (US 12,248,479 B2) [V].
  - `tilotech/tilores-cli` is 8 / Apache-2.0 / 2026-12 [V]. It is a CLI and scaffolding, not the engine.
  - Pricing is not public [UNVERIFIED].
- **API [V partial, VENDOR]:** A GraphQL API. A search can return multiple entities, and a record belongs to exactly one entity at a time. The LangChain wrapper exposes `search(searchParams)`.
- **Graph-native model [PK]:**
  - An entity is a graph of records joined by rule-labelled **edges**.
  - **Duplicates** are tracked separately from edges.
  - Mutations include `submit` (real-time ingest), `disassemble` (remove edges or records, which may split the entity) and `removeConnectionBan`. A "connection ban" is the veto primitive that blocks two records or entities from ever joining.
  - Search rules can differ from matching rules.
- Takeaways:
  - Model the entity as a **graph of record-to-record edges, each labelled with the rule that created it**, not only as cluster membership. Split then means deleting edges and recomputing connected components, which gives deterministic unmerge.
  - Your veto is the same thing as Tilores's connection ban.
  - Use separate "search rules" (loose recall for agent lookups) and "match rules" (strict, for merges).

### 1.3 AWS Entity Resolution

- URLs: https://docs.aws.amazon.com/entityresolution/latest/apireference/API_GenerateMatchId.html · API_GetMatchId · ML incremental GA: https://aws.amazon.com/about-aws/whats-new/2026/05/aws-entity-resolution-ml/
- Pricing: per record processed, plus per API call for `GenerateMatchId` [V].
- **Verbs [V]:**
  - `GetMatchId` looks up the matchId for a record; it is described as a dry run of incremental load.
  - `GenerateMatchId` takes one record and `processingType` set to one of:
    - `CONSISTENT`: synchronous, matched against all records, most accurate
    - `EVENTUAL`: immediate ID, background update
    - `EVENTUAL_NO_LOOKUP`: new ID without lookup, only for records known to be unique
  - The response is `matchGroups[{matchId, matchRule, records[]}]` plus `failedRecords`.
- **Confidence [V]:**
  - Rule-based workflows return the **matched rule name**, with no score.
  - ML workflows give a per-group confidence score from 0.0 to 1.0.
  - ML incremental matching went GA on 2026-05-04.
- Takeaways:
  - Keep rule-matched results (no score, cite the rule) separate from probabilistic results (score). Callers should never see a fake probability on a deterministic merge.
  - The `processingType` trade-off maps to a `consistency=strict|fast` flag on our `ingest`/`upsert` verb.

### 1.4 Reltio

- URLs:
  - Potential matches API: https://docs.reltio.com/developer-resources/entity-management-apis/entity-management-apis-at-a-glance/potential-matches-api/external-match-api
  - Match scores: https://support.reltio.com/hc/en-us/articles/39892871722765-Understanding-How-Match-Scores-Works
  - Merge: https://docs.reltio.com/mergeapis/mergingtwoentities.html
- Enterprise SaaS. Pricing is not public.
- **Verbs [V]:**
  - `GET {entity}/_matches` returns potential matches.
  - `_transitiveMatches`.
  - `POST _scoredmatches` matches unsaved input against the store.
  - `_notMatch` marks a pair as not-a-match; `DELETE _notMatch?uri=` reverses it.
  - Merge accepts an optional `explicitWinner`.
  - Unmerge is done by contributor, and there is an entity merge tree.
- **Vocabulary [V]:**
  - Rule actions: `Auto_Merge`, `Potential_Match`, `Not_A_Match`.
  - Match score: the highest standalone rule score plus the incremental scores of the other matched rules.
  - Relevance score for ML-style rules runs from 0 to 1.
  - Guidance: "Treat Match Score as a prioritization tool for stewarding queues; keep merge control in rule severities/negative rules."
- **IDs after merge [V]:** The merged entity is reachable through **both** the winner and loser URIs. `ENTITIES_MERGED` events list winner then loser. Known pitfall: stale loser URIs in relationship data, and stray `ENTITY_CHANGED` events posted to the loser.
- **Crosswalks [PK]:** Every attribute value carries the crosswalk (source system plus source ID) that contributed it, which is field-level provenance. Unmerge restores each contributor's crosswalks.
- Takeaways:
  - Make the veto reversible (`unveto`), as `DELETE _notMatch` is.
  - Use loser→winner redirects.
  - Put the source crosswalk on every attribute value.
  - Merge-tree API = your `how`.

### 1.5 Amperity (Stitch)

- URLs: https://docs.amperity.com/reference/stitch.html · https://docs.amperity.com/operator/table_unified_scores.html
- **Score vocabulary [V]:**
  - Scores are a float from 0.0 to 5.0. The integer part is the category: 5 exact, 4 excellent, 3 high, 2 moderate, 1 weak, 0 non-match. The decimal ranks strength within the category.
  - **Moderate** means fuzzy matches on unique attributes such as email or phone.
  - **Weak** means matches only on non-unique attributes such as name or ZIP.
  - **Non-match** means core data conflicts.
- **Match type [V]:** `scored` (direct) or `scored_transitive` (connected only through another record), plus `trivial_duplicate`.
- **Caveat [V]:** Amperity states that a single pair's score is not a reliable indicator of the quality of that connection, and that brands have no ground truth.
- **Stability [V]:** The Amperity ID "remains stable over time". Ties are broken by the lower alphanumeric cluster ID.
- Takeaways:
  - The **integer-category + decimal** encoding is very agent-friendly. An LLM can read "3.7 = high".
  - Flag transitive-only links explicitly: A~B~C where A and C were never compared directly is the usual false-merge path.
  - Use deterministic tie-breaks for ID stability.

### 1.6 Quantexa

- URL: https://quantexa.com/resources/what-is-dynamic-entity-resolution
- Enterprise. Pricing is not public.
- **Dynamic ER [VENDOR]:**
  - Entities resolve *at request time* based on what data the use case needs and what the user may access, as well as in batch.
  - "Compounds" are composite keys built from attributes, e.g. name plus DOB [details behind login; PK].
  - Network generation builds a graph view around an entity for the decision at hand.
- Takeaway: resolution that depends on access scope maps directly onto per-agent capability scoping. A read-only agent with a "work" scope could see a person resolved only from work sources. This is optional and probably over-engineered at our scale, but **filter by scope at read time** is worth keeping.

### 1.7 Google Cloud Enterprise Knowledge Graph: Entity Reconciliation API

- URL: https://docs.cloud.google.com/enterprise-knowledge-graph/docs/overview
- Billing is per job [PK].
- [V]:
  - Batch only. Input is BigQuery tables, up to about 10.
  - Mapping uses **schema.org** terms, with a `PERSON` type.
  - Clustering is either affinity clustering (1–5 rounds; more rounds risk over-merging) or connected components (weight threshold 0.6–1.0).
  - Each cluster gets a stable **MID**.
- Takeaways:
  - Map our attribute vocabulary to schema.org `Person` for interop.
  - Do not use connected components for probabilistic edges. Transitive closure over-merges; this agrees with the Amperity note. Keep auto-merge for hard identifiers and require review for chains.

### 1.8 Enrichment APIs: People Data Labs, Clearbit

- PDL: https://docs.peopledatalabs.com/docs/enrichment-api [V]
  - `GET/POST /v5/person/enrich`, authenticated with an `X-Api-Key` header.
  - `likelihood` is an **integer from 1 to 10**. `min_likelihood` is the caller's precision/recall threshold; the docs suggest 6 or higher for high-accuracy uses.
  - A third-party MCP wrapper wrongly models it as 0–1, which shows how scale confusion leaks into agent tooling.
  - Pricing is per match (paid; free tier limited) [PK].
- Clearbit:
  - Acquired by HubSpot in 2023. The standalone enrichment API was folded into "Breeze Intelligence" and is effectively closed to new API customers [PK, unverified for 2026].
- Takeaways:
  - The enrichment request pattern (caller sends any subset of identifiers plus a threshold; server returns the best match plus a likelihood, or "no match") is exactly the agent "is this this person?" call.
  - Expose `min_confidence` as a caller argument and always return the score scale explicitly in the response, e.g. `{"score":0.93,"scale":"probability"}`.
  - Privacy: a local-first vault should never send owner contacts to enrichment APIs without explicit opt-in per call.

### 1.9 Summary: the common verb set to copy

| Verb (ours) | Senzing | Reltio | AWS ER | Tilores | PDL |
|---|---|---|---|---|---|
| `search(attrs, min_conf, limit)` | search_by_attributes | _scoredmatches | GenerateMatchId(CONSISTENT) | search | person/enrich |
| `get(id)` / `get_by_source(src, src_id)` | get_entity_by_entity_id / _by_record_id | GET entity | GetMatchId | entity | — |
| `why(a, b)` | why_entities / why_records / why_search | match rules + score | matchRule | edges + rules | likelihood |
| `how(person)` | how_entity_by_entity_id | merge tree | — | entity graph | — |
| `simulate(records)` | get_virtual_entity_by_record_id | _scoredmatches | GetMatchId (dry run) | — | — |
| `related(person)` | RELATED_ENTITIES (POSSIBLY_*, IS_DISCLOSED) | relations | — | — | — |
| `veto(a,b)` / `unveto` | (config) | _notMatch / DELETE | — | connection ban / removeConnectionBan | — |
| `merge` / `split` | (re-eval) | merge (explicitWinner) / unmerge by contributor | — | disassemble | — |
| change feed | with_info AFFECTED_ENTITIES [PK] | ENTITIES_MERGED events | S3 output | — | — |

---

## 2. Standards for contact data and identity

### 2.1 vCard 4.0 (RFC 6350) and extensions

- https://www.rfc-editor.org/rfc/rfc6350 [PK for details]
- Relevant properties:
  - `UID`
  - `KIND` (individual / group / org / location)
  - `MEMBER`
  - `RELATED` (with types such as spouse, child, colleague…)
  - `CLIENTPIDMAP` + `PID` parameter: per-property source identifiers, designed for **sync/merge of multi-source properties**. This is the vCard-native form of field-level provenance and is rarely used.
  - `PREF` (1–100)
  - `REV`
  - `SOURCE`
  - `X-*` extensions
- Extensions [PK]:
  - RFC 6474: BIRTHPLACE, DEATHDATE…
  - RFC 6715: OMA CAB EXPERTISE, HOBBY, INTEREST, ORG-DIRECTORY
  - RFC 8605: CONTACT-URI
  - RFC 9554 (2024): vCard extensions to align with JSContact. Includes CREATED, GRAMGENDER, LANGUAGE, PRONOUNS, SOCIALPROFILE, the `PROP-ID` parameter, `JSCOMPS`, and more.
- Pitfalls:
  - Apple and Google emit vCard 3.0 with `X-ABRELATEDNAMES`, `item1.X-ABLabel` groupings and `X-SOCIALPROFILE`.
  - Importers must accept 3.0 and 2.1. Libraries: `py-vobject/vobject` 58 / Apache-2.0 / 2026-12 (maintained fork); `skarim/vobject` 267 / no licence metadata / last push 2024-11.
- Takeaways:
  - Export 4.0 with `PID` / `CLIENTPIDMAP` to carry source provenance per property.
  - Use `RELATED` with a `uid` for relationships.
  - Our person ID becomes `UID` as `urn:uuid:…`.

### 2.2 JSContact: RFC 9553 + RFC 9555, updated by **RFC 9982 (JSContact 2.0, May 2026)**

- https://datatracker.ietf.org/doc/rfc9553/ · https://www.rfc-editor.org/rfc/rfc9982.html [V]
- JSON model with `Card` objects. Metadata properties include `kind`, `members`, `uid`, `relatedTo`, `version`, `created`, `updated`. Properties are maps keyed by ID, e.g. `emails: {"e1": {...}}`, which gives stable per-value IDs for diffs [PK].
- **RFC 9982 [V]:**
  - `version` is "2.0".
  - `uid` is now OPTIONAL. Implementations MUST NOT reject a Card without uid.
  - A Card without uid **cannot** be referenced by `members` or `relatedTo`.
  - When converting a vCard without UID to 2.0, implementations **MUST NOT** generate a uid.
  - It updates RFC 9555 and registers `JSCOMPS`.
  - No other property changes.
- Takeaways:
  - JSContact is the best-fit **wire format for MCP tool responses**: JSON-native, per-value keys, registered vocabulary.
  - Return JSContact 2.0 Cards with our own `x-`-style extension properties (e.g. vendor-prefixed `example.com:provenance`) for score and provenance.
  - Always set `uid` on our canonical people, because we need `relatedTo`.
  - On *import*, do not invent UIDs. Key source records by (source, source_id) instead.
- Libraries: none with 500+ stars found in Python [UNVERIFIED; quick search found none]. Writing a converter is justified custom work, with RFC 9555 as the mapping table.

### 2.3 CardDAV (RFC 6352) + WebDAV sync-collection (RFC 6578)

- [PK]
- CardDAV is an address-book collection over WebDAV. `sync-collection` REPORT returns changes since a `sync-token` (created, modified, or deleted as 404 members). Per-resource ETags support optimistic concurrency.
- Prior art:
  - `pimutils/vdirsyncer` 1,925 / NOASSERTION (BSD-3 per repo [PK]) / 2026-11: a CardDAV↔local-vdir sync tool.
  - `lucc/khard` 676 / GPL-3.0 / 2026-11: a CLI address book over vdir.
  - `sabre-io/dav` 1,732 / BSD-3 / 2026-12: a PHP server.
- Takeaways:
  - Model our merge-event feed on sync-token semantics: an opaque monotonic cursor; `changes_since(token)` returns upserts plus tombstones; a token can expire, forcing a full resync.
  - For CardDAV ingest, reuse vdirsyncer's vdir format rather than writing a DAV client.
  - Never write back to CardDAV without ETag `If-Match`.

### 2.4 Google People API

- https://developers.google.com/people/api/rest/v1/people [V]
- A merged `Person` view built from multiple `metadata.sources`, each with type, id, etag and updateTime.
- Every field value carries `FieldMetadata {primary, sourcePrimary, verified, source}`. Exactly one value per non-empty field is `primary`.
- `verified` means Google confirmed the person owns that email, phone, name or website.
- The resource name **can change** when linking fields such as a verified email or phone are added or removed. This is a real-world case of unstable IDs under merge.
- Sync uses `syncToken`. Tokens expire after about 7 days and require a full sync [PK].
- `otherContacts` = auto-saved contacts.
- Takeaways:
  - Use the per-value `{primary, verified, source}` triple as our field-metadata minimum.
  - Import `verified=true` as a trust boost.
  - Key Google records by `metadata.sources[].id`, not by `resourceName`, because resourceName drifts.

### 2.5 Microsoft Graph contacts

- https://learn.microsoft.com/graph/api/resources/contact [V partial]
- v1.0 `contact` fields:
  - `emailAddresses[]` of `emailAddress{address,name}` (beta adds `typedEmailAddress{type, otherLabel}`)
  - `imAddresses` as a string collection
  - `homePhones` / `businessPhones` / `mobilePhone`, `birthday`, `spouseName`, `children`, `personalNotes`, `parentFolderId` [PK]
- Also: `/me/people` (relevance-ranked "people" API, inferred) [PK]; delta queries via `/contacts/delta` [PK].
- Takeaways:
  - Phone fields are typed by *slot*, not by a list with labels. Normalise them into a labelled list on ingest.
  - The beta-vs-v1 shape difference must be pinned per provider.

### 2.6 Apple CNContact

- https://developer.apple.com/documentation/contacts [V partial]
- `unifiedContacts(matching:keysToFetch:)` returns *unified* contacts (Apple's own linked-card merge). A unified contact's identifier differs from its linked cards' identifiers.
- `predicateForContainerOfContact(withIdentifier:)` returns empty for a unified ID; you must fetch the linked cards to find their containers.
- `CNContactFetchRequest.unifyResults` toggles unification.
- Identifiers are per-device and not guaranteed stable across devices [V, forum].
- `CNChangeHistoryFetchRequest` gives change history [PK].
- Takeaways:
  - Ingest **with `unifyResults = false`** and do our own resolution. Treat Apple's links as a *disclosed* "same person" signal, strong but vetoable.
  - Key records by container ID plus contact identifier.

### 2.7 SCIM 2.0 (RFC 7643/7644)

- [PK]
- Core User: `id` (server-assigned, stable), `externalId` (client's ID), `userName`, `name{givenName,familyName,formatted}`, multi-valued `emails[]` / `phoneNumbers[]` with `{value,type,primary}`, `meta{created,lastModified,version(ETag),location}`.
- PATCH with path filters such as `emails[type eq "work"].value`.
- Takeaways:
  - SCIM `id` vs `externalId` is exactly our canonical person ID vs source record ID.
  - The `meta.version` ETag gives optimistic concurrency for agent `update` calls.
  - SCIM PATCH path syntax is a well-specified model for "update this person's contact data". Consider a tiny subset for the MCP `update` tool.

### 2.8 schema.org Person

- https://schema.org/Person [PK]
- `name`, `givenName`, `familyName`, `email`, `telephone`, `sameAs` (URLs of the same person elsewhere), `identifier` (PropertyValue), `knows`, `worksFor`, `spouse`, `birthDate`, `address`.
- Google EKG maps person reconciliation onto it [V].
- Takeaway: `sameAs` is the natural place for verified profile URLs in exports. Use schema.org property names as the canonical attribute vocabulary where one exists.

### 2.9 W3C PROV-O / PROV-DM

- https://www.w3.org/TR/prov-o/ [PK]
- Core types: Entity, Activity, Agent. Relations: `wasGeneratedBy`, `wasDerivedFrom`, `wasAttributedTo`, `used`, `wasInvalidatedBy`, `wasRevisionOf`, `actedOnBehalfOf`; `generatedAtTime` / `invalidatedAtTime`.
- Mapping:
  - attribute value = Entity
  - sync run, merge, or owner edit = Activity
  - source provider / owner / agent X acting on behalf of owner = Agent
  - an attribute superseded by owner edit = `wasInvalidatedBy`
  - golden value = `wasDerivedFrom` its contributing values
- Takeaways:
  - We do not need RDF. Shape the provenance tables along PROV lines so a PROV-JSON export is trivial.
  - `actedOnBehalfOf` models "Claude-agent wrote this on behalf of owner" cleanly, which is useful for the audit log.

### 2.10 Proving identity across accounts: WebFinger, Keyoxide/Ariadne, DID, VCs

- **WebFinger (RFC 7033) [PK]:** `/.well-known/webfinger?resource=acct:user@host` returns JRD links. Used by the fediverse (Mastodon). Useful for *discovering* that a fediverse handle exists. It does not prove ownership.
- **Keyoxide / Ariadne Identity Spec [V]:**
  - Bidirectional proofs. A signed profile (OpenPGP or ASP) claims account X, and account X publishes a proof pointing back (e.g. `proof@ariadne.id=https://service/user`).
  - Verification flow: parse claim → match service provider → fetch → compare.
  - Libraries: doip.js (JS) and a first-party Rust library.
  - Specs: https://spec.keyoxide.org/ , https://docs.keyoxide.org/wiki/identity-claims-proofs/
  - `keyoxide/keyoxide-web` is on Codeberg, not GitHub (gh 404).
- **DIDs (W3C DID Core) and Verifiable Credentials 2.0 [PK]:**
  - `w3c/vc-data-model` 377 stars.
  - Cryptographic identifiers plus signed claims. Adoption in personal contacts is negligible.
- Takeaways:
  - A rel=me or Keyoxide-style **bidirectional link** is the only cheap, strong cross-account proof. Two accounts that link to each other should be a hard identifier, equivalent to a verified email.
  - Add a `link_kind` enum: `asserted_by_owner | disclosed_by_source | bidirectional_proof | inferred`.
  - DIDs and VCs: no action for now; support storing a DID as an identifier type only.

### 2.11 Normalisation: E.164 and email

- **Phones:**
  - Use `daviddrysdale/python-phonenumbers` (3,781 / Apache-2.0 / 2026-12), a port of `google/libphonenumber` (18,392).
  - Pitfalls:
    - A number without a country code needs a **default region**. Use the owner's region and, where known, the source's region. Store the raw value plus the parse-region assumption.
    - Short codes and extensions.
    - Shared landlines and switchboards are *generic*; see Senzing.
    - Number recycling: carriers reassign numbers, so treat a phone as a **time-bounded** identifier.
    - WhatsApp-style opaque IDs (e.g. `@lid`) are not phones.
- **Email:**
  - Use `JoshData/python-email-validator` (1,464 / Unlicense / 2026-12) for syntax, IDNA and normalisation.
  - Gmail [V]: dots are ignored and `+tag` is delivered to the base mailbox. **Apply dot-stripping only to the exact domains `gmail.com` / `googlemail.com`**, not to Workspace custom domains (which do not ignore dots) or lookalike domains.
  - Plus-tag stripping: many providers support it (Fastmail, Outlook/Exchange Online, iCloud [PK]). RFC 5233 (Sieve subaddress) defines `user+detail` but leaves the separator configurable. Yahoo historically used `-` [PK].
  - Local parts are case-sensitive per RFC 5321 but case-insensitive in practice everywhere.
  - Recommendation: store `raw`, `display`, and a `match_key` (lowercase; provider-aware dot/plus folding). Use `match_key` **only for candidate generation and auto-merge**. Never rewrite the displayed address.
  - Role addresses (`info@`, `noreply@`, `team@`) and shared family addresses are generic. Do not auto-merge on them.

---

## 3. Data quality and golden-record practice

### 3.1 Survivorship and source trust

- Informatica MDM [V]:
  - **Trust per source and per column**, with a max/min trust and a **decay period**. Decay can be linear, front-loaded (RISL) or back-loaded (SIRL).
  - Validation rules **downgrade** trust: final = trust − trust × downgrade%.
  - Tie-break order for duplicates: decay → source rank → last-updated → highest ID.
  - Trust decides both survivorship and whether a source update may overwrite the master value.
  - https://docs.informatica.com/master-data-management/multidomain-mdm/10-3/configuration-guide/configuring_the_data_flow/configuring_the_load_process/configuring_trust_for_source_systems_1/about_trust/data_reliability_decays_over_time.html
- Common survivorship strategies [PK]: source priority, most recent, most frequent, most complete / longest, highest trust, aggregate (union for multi-valued fields such as emails and phones).
- Recommendation for us:
  - Multi-valued identifiers (emails, phones, handles) are a **union with per-value provenance and preference**, not a single survivor.
  - Single-valued display fields (display name, birthday, primary employer) use: owner assertion > verified > trust×decay > recency > deterministic tie-break.
  - Store the **winning rule** with each golden value so agents can be told why it was chosen.

### 3.2 Field-level provenance

- Reltio crosswalks per attribute value [PK], Google FieldMetadata.source [V], and vCard PID/CLIENTPIDMAP [PK] all converge on the same design: each attribute value row carries (source, source_record_id, observed_at, asserted_by).
- Owner assertions get `source="owner"`, `confidence=1.0`. They are never overwritten by inference, only by another owner assertion.

### 3.3 Bitemporal history

- Valid-time is when a fact is true in the world. Transaction-time is when the system recorded it. SQL:2011 added application-time and system-versioned periods [PK].
- Prior art: `xtdb/xtdb` 3,110 / MPL-2.0 / 2026-12 is a bitemporal database. It is overkill to adopt; copy the model.
- Recommendation:
  - Table shape: `attribute_values(person_id, attr, value, valid_from, valid_to, recorded_at, superseded_at, source, …)`.
  - "Delete" sets `superseded_at`. A correction inserts a new row.
  - Merge undo replays membership, not values.
  - This gives honest answers to "what was X's email in 2022?", which matters for linking old messages.

### 3.4 Split/unmerge and downstream ID remapping

- Reltio [V]: loser URIs keep resolving to the winner. Events are ordered winner→loser. Unmerge is by contributor. Known stale-reference pitfalls.
- Google People [V]: resourceName can change on link edits, so consumers must re-key.
- Amperity [V]: IDs are stable, with deterministic tie-breaks.
- Wikidata-style redirects [PK]: a merged item becomes a redirect page, never deleted, which is the canonical public pattern.
- Recommendation:
  - Person IDs are UUIDv7, never reused.
  - Merge sets the loser to a `redirect → winner`, never a hard delete.
  - Split keeps the original ID on the component with the most owner assertions, then the oldest; the new part gets a new ID.
  - Emit `person.merged{from,to}`, `person.split{from,into[]}` and `person.forgotten{id}` events. Provide `resolve_id()`.
  - `veto(a,b)` is stored at the **record pair** level so it survives later merges, and it triggers re-evaluation.

---

## 4. Evaluation

### 4.1 Metrics

- Pairwise P/R/F1: easy to compute but **dominated by large clusters** and over-optimistic on benchmarks [V: Binette et al. 2022 PatentsView paper, https://arxiv.org/pdf/2210.01230].
- **B-cubed (Bagga & Baldwin 1998)**: per-record precision and recall averaged over records. Each ground-truth cluster weighs more evenly [V]. Other options [V]: cluster P/R, homogeneity/completeness, generalized merge distance.
- **Entity-centric evaluation** (Binette, Steorts et al. 2024, https://arxiv.org/abs/2404.05622) [V]:
  - Sample *fully resolved entities* (gold clusters), not pairs.
  - Estimate pairwise and cluster P/R with sampling weights.
  - The authors show that benchmark F1 rankings do not transfer to real populations.
  - Library: `OlivierBinette/er-evaluation` 40 / **AGPL-3.0** / last push 2023-12. It is small, stale and AGPL, so reimplement the formulas (they are simple).
- Also: Barnes, "A Practitioner's Guide to Evaluating ER Results", https://arxiv.org/abs/1509.04238 [V].
- Benchmark datasets [PK]:
  - Leipzig DB group benchmarks (DBLP-ACM, Abt-Buy, Amazon-Google)
  - Magellan / DeepMatcher datasets
  - febrl synthetic people (shipped in `recordlinkage` 1,067 / BSD-3)
  - North Carolina voter (Leipzig)
  - FEBRL and the Splink synthetic people sets are the closest to "person contact" data.
  - None model the personal-contacts setting (sparse, multi-handle, nicknames, family members sharing phones), so build our own.

### 4.2 Calibration

- Fellegi–Sunter match weights are log-likelihood ratios. Under conditional independence they convert to a probability using the prior λ: P = λ·BF / (1 − λ + λ·BF). Conditional independence is violated in contacts (email and name are correlated), so raw probabilities run over-confident [PK].
- Fix with isotonic or Platt calibration on owner-labelled pairs. Report calibration via reliability diagram / ECE. Check calibration per stratum (e.g. phone-only vs name-only matches).
- Agents need a calibrated number. "0.9" must mean right about 90% of the time; otherwise give categories only (Amperity-style).

### 4.3 Gold set from owner review decisions

- Selection bias: review decisions come only from the uncertain band. A model trained or calibrated on them alone overestimates precision at the extremes.
- Recipe:
  1. Log every owner decision (merge / not-same / skip) with the features and score at decision time, plus the model version.
  2. Add a **random stratified audit sample**, e.g. about 50 pairs across score deciles and about 30 whole people (entity-centric), reviewed once per quarter.
  3. Treat owner assertions as gold labels, and treat vetoes as hard negatives.
  4. Derive transitive labels carefully: A=B and B=C imply A=C; A=B and B≠C imply A≠C.
  5. Freeze versioned gold snapshots for regression tests.
- **Active learning** [PK]:
  - dedupe (`dedupeio/dedupe` 4,534 / MIT, last push 2025-07) uses uncertainty sampling with a disagreement committee.
  - Splink uses EM, no labels needed, and accepts labels for evaluation.
  - At thousands of people, plain *uncertainty sampling + diversity* in the review queue is enough. Order the queue by expected information gain × impact (how many records the merge would move).

---

## 5. Privacy and security for a personal identity vault

### 5.1 Encryption at rest

- `sqlcipher/sqlcipher` 7,347 / BSD-3 / 2026-12: the standard choice. AES-256 pages, PBKDF2 key derivation, HMAC per page [PK].
- Python bindings: `coleifer/sqlcipher3` 128 / Zlib / 2026-11. APSW (`rogerbinns/apsw` 960) can also link against SQLCipher [PK].
- Pitfalls:
  - WAL files, temp files and backups must stay inside the cipher boundary.
  - Keys belong in the OS keychain, never in env or config.
  - Use `PRAGMA cipher_integrity_check`.
  - These match common local-vault practice.
- FTS indexes are inside the encrypted DB, so search stays encrypted.

### 5.2 Forget and erasure (GDPR Art. 17 semantics)

- [PK] Art. 17 is the right to erasure. Household or personal use is exempt from GDPR (Art. 2(2)(c)), but "forget this person" is still a product requirement.
- Recommendation:
  1. Store a **tombstone** with a hashed identifier set (salted HMAC of normalised emails and phones) so re-sync does not resurrect the person.
  2. Purge derived and golden data plus the attribute history.
  3. Raw source data is not ours to delete. Suppress it at read time.
  4. Scrub the merge-event feed payloads.
  5. Audit-log the forget action without PII.
- Make the tombstone check part of the ingest path (fail closed).
- Backups: either document retention, or use crypto-shredding (a per-person data key destroyed on forget) [PK]. Crypto-shredding at row level in SQLite is complex; prefer purge plus backup rotation.

### 5.3 Agent access scoping

- MCP authorization [V]:
  - OAuth 2.1 for HTTP transports, with least-privilege `scopes_supported` and step-up for extra scopes.
  - Insufficient scope returns 403.
  - Spec revisions 2025-06-18, 2025-11-25 and 2026-07-28 differ.
  - Tool annotations (`readOnlyHint`, `destructiveHint`, `idempotentHint`, `openWorldHint`) are **hints only**; the MCP blog says so.
  - stdio transport has no auth, so enforce scope by **separate server profiles or tokens**.
  - Repo: `modelcontextprotocol/modelcontextprotocol` 9,863.
- Recommendation: capability tokens with scopes, plus attribute-level redaction (e.g. hide birthday and address unless the scope allows it):
  - `people:read` = search / get / why / how
  - `people:propose` = enqueue edit or merge for owner approval
  - `people:write` = apply edits
  - `people:admin` = merge / split / forget / export
  - Every write carries an `actor` (agent name) and `on_behalf_of=owner` (PROV `actedOnBehalfOf`).
  - Rate-limit bulk export.
- Treat agent-supplied "facts" as *claims* with `source="agent:<name>"`, low trust, and never auto-merge on them.

### 5.4 Audit logs

- Append-only `audit_log(ts, actor, capability, verb, target_ids, result, request_hash)` with no PII values. Values live in the provenance tables.
- Tamper evidence: a hash chain (each row stores the hash of the previous row) is cheap in SQLite [PK].
- Prior art (not needed as a dependency): `django-commons/django-auditlog` 1,396 / MIT.

---

## 6. Reuse vs build (prior-art ledger)

**Reuse:**
- python-phonenumbers (Apache-2.0)
- email-validator (Unlicense)
- SQLCipher + sqlcipher3 or APSW
- vobject (py-vobject fork) for vCard parse and emit
- vdirsyncer's vdir format for CardDAV ingest
- recordlinkage's febrl datasets for synthetic tests

**Copy shapes, do not adopt:**
- Senzing match-key, levels and why/how verbs (engine is proprietary, 500-record eval cap)
- Reltio notMatch / redirect semantics
- Amperity category+decimal scores
- AWS processingType
- JSContact 2.0 as the MCP wire format
- SCIM id/externalId/meta.version + PATCH paths
- PROV-O provenance shape
- Informatica trust+decay survivorship
- Binette entity-centric evaluation (library is AGPL and stale)

**Build** (no adequate existing tool for a local, single-owner store):
- JSContact 2.0 ⇄ internal converter (no maintained Python library found [UNVERIFIED])
- generic-value frequency demotion
- bitemporal attribute tables
- redirect/tombstone ID resolver
- capability-scoped MCP verbs
- entity-centric gold-set tooling

## 7. Unverified or open items

- Senzing `with_info` / `AFFECTED_ENTITIES` field names and the `NAME_ONLY` level: from memory, not re-checked.
- Tilores mutation names (`disassemble`, `removeConnectionBan`) and pricing: from memory; the docs landing page was too thin to confirm.
- Clearbit API availability in 2026.
- Google People syncToken expiry (about 7 days).
- Outlook, iCloud and Fastmail plus-addressing behaviour.
- Whether `jbutcher21/senzing-mcp-server` still exists elsewhere.
- Status of the Python JSContact library ecosystem.
