# Research B: How agent memory systems handle people, identity resolution, and facts about people

Date: 2026-12-07. Scope: prior art for `universal_contacts` (local-first person-identity layer for agents).
Legend: **[V-src]** = verified by reading source code via `gh api`; **[V-doc]** = verified from official docs/paper; **[U]** = unverified / secondary source / recalled.

GitHub stats were pulled with `gh api repos/<owner>/<repo>` on 2026-12-07.

---

## 0. Summary table

| System | Stars / License / Last push | Same-entity decision | Confidence exposed? | Facts: provenance / validity / contradiction | Correction (merge/unmerge) | Agent surface |
|---|---|---|---|---|---|---|
| Graphiti (Zep OSS) | 33.4k / Apache-2.0 / 2026-12-07 | exact normalized name (unique hit) -> auto-merge; else MinHash/LSH Jaccard >= 0.9 on high-entropy names; else LLM picks candidate or -1 | No (binary) | Edges carry `episodes[]`, `valid_at`/`invalid_at` + `created_at`/`expired_at` (bitemporal); LLM marks contradictions -> old edge invalidated, not deleted | Delete edge/episode only; records `IS_DUPLICATE_OF` edges; no unmerge | Python lib + MCP (add_memory, search_nodes, search_memory_facts, get_entity_edge, delete_entity_edge, ...) |
| Zep (cloud) | 5.0k (repo) / Apache-2.0 / 2026-12-04 | Graphiti underneath | No | Same bitemporal edges | Not documented [U] | SDK + API |
| Mem0 OSS v2+/v3 | 70.2k / Apache-2.0 / 2026-12-04 | No entity merging. spaCy entity extraction feeds an entity store used only as a retrieval-ranking boost | Search score only | ADD-only; MD5 exact dedup; old + new facts coexist; "ranking surfaces current" | Delete memory | SDK, REST, MCP (mem0-mcp 660 stars) |
| Mem0 Platform | closed | Graph memory moved here | ? | ? | ? | API [U] |
| Letta (MemGPT) | 25.7k / Apache-2.0 / 2026-10-18 | None: agent edits free-text "human" block | No | Free text; no provenance; archival memory = tagged passages | Agent rewrites text (memory_replace/rethink) | memory_insert/replace/rethink, archival_memory_insert/search, conversation_search |
| Cognee | 33.9k / Apache-2.0 / 2026-12-07 | Post-hoc: name-embedding cosine (default 0.85) + normalized-name equality, same type only; optional RDF/OWL ontology resolver (fuzzy) | No | Merge report logged; descriptions unioned | Destructive; no undo ("restore from backup"); dry_run | Python pipelines, MCP |
| Supermemory | 32.1k / MIT / 2026-12-06 (client only; engine closed) | Not documented | No | Memory-to-memory relations `updates` / `extends` / `derives`; `isLatest` flag; versions kept | Update creates new version | API, MCP (1.7k) |
| LangMem | 1.8k / MIT / 2026-11-16 | None; LLM manager decides insert/update/delete per schema | No | Schema'd "profile" updated in place; collections otherwise | enable_updates / enable_deletes flags | Python SDK tools |
| LlamaIndex PropertyGraphIndex | 53.2k / MIT / 2026-12-06 | No built-in fuzzy dedup found; recommended recipe = vector top-k + edit distance Cypher | No | Source node refs | Manual | Python |
| Official MCP `memory` server | 92.6k (monorepo) / NOASSERTION / 2026-12-05 | **Entity name string IS the identity key** (exact match; duplicates skipped) | No | Observations = strings, no source/time | delete_entities / delete_observations | create_entities, create_relations, add_observations, delete_*, read_graph, search_nodes, open_nodes |
| Basic Memory | 4.9k / AGPL-3.0 / 2026-12-07 | Title/permalink; wiki-link forward references resolve when target appears | No | Markdown files are source of truth (git-diffable) | Edit file | MCP (write_note, read_note, build_context, search) |
| Microsoft GraphRAG | 36.9k / MIT / 2026-12-07 | **groupby(["title","type"])** exact merge; descriptions summarised by LLM | No | Text-unit ids | Re-index | Batch pipeline, not online memory |
| Neo4j Labs agent-memory | 622 / Apache-2.0 / 2026-12-07 | Composite score (fuzzy/embedding/context) with auto-merge 0.90 / review 0.85 bands; pending `SAME_AS` edges | Score computed; exposure unclear | "retain provenance" advice | SAME_AS pending/confirmed/rejected; no unmerge documented | Python lib, MCP |
| A-MEM | 1.2k / MIT / 2025-12-12 (stale) | None; Zettelkasten notes linked by similarity, LLM "evolves" neighbors | No | Notes rewritten in place (no history) [U] | No | Research code |
| MemOS | 12.6k / Apache-2.0 / 2026-12-07 | Not person-specific | No | MemCube metadata: provenance + versioning | Version control claimed [U] | API/MCP |
| Senzing (commercial ER) | MCP server: docs/codegen only; community server adds WHY/HOW | Deterministic principle-based ER engine | Match keys + "why" explanations | Record-level lineage | Real-time re-resolution | Official MCP (docs), community MCP `explain_relationship`, `explain_entity_resolution` [U] |

Conclusion of the table: **only Graphiti has real bitemporal fact supersession; only Neo4j Labs agent-memory has a review band; only Senzing (outside the agent-memory world) offers "why/why-not" match explanations. Nobody exposes calibrated match probability, and nobody supports unmerge/split.**

---

## 1. Zep + Graphiti

- URLs: https://github.com/getzep/graphiti (33,372 stars, Apache-2.0, pushed 2026-12-07); https://github.com/getzep/zep (5,042, Apache-2.0); paper arXiv:2501.13956.
- **(a) Same-entity decision** [V-src `graphiti_core/utils/maintenance/dedup_helpers.py`, `prompts/dedupe_nodes.py`]:
  1. Exact normalized-name match (lowercase, collapse whitespace). If exactly **one** existing node has that name -> **auto-merge, no LLM**. If >1 -> escalate to LLM.
  2. Entropy gate (Shannon entropy >= 1.5, length >= 6 or >= 2 tokens) protects fuzzy path.
  3. MinHash (32 perms, 3-gram shingles, LSH bands of 4) -> Jaccard >= 0.9 -> auto-merge.
  4. Otherwise LLM prompt: "return candidate_id or -1 when there is no match or you are unsure", with episode context and candidate summaries.
  - Implication for people: two different "Sam Lee"s where only one exists in the graph will be silently merged by step 1 (name equality is treated as identity). No use of hard identifiers (email/phone) as a separate tier unless you model them as attributes.
- **(b) Confidence**: none. Binary `duplicate_candidate_id`. Abstention is an instruction to the LLM ("-1 if unsure"), not a measured probability.
- **(c) Facts** [V-src `edges.py`, `edge_operations.py`, `prompts/dedupe_edges.py`, `temporal_edge_utils.py`]:
  - `EntityEdge` has `fact` (NL string), `episodes: list[str]` (provenance = source episode ids), `valid_at`, `invalid_at` (event time), `created_at`, `expired_at` (transaction time), `reference_time`. This is a genuine **bitemporal** model.
  - Contradiction: LLM returns `duplicate_facts` and `contradicted_facts`; contradicted edges get `invalid_at = new.valid_at` and `expired_at = now` - **invalidated, never deleted**. Prompt has carefully engineered guardrails ("do not infer contradiction from recency alone", "role/ownership facts are not contradicted by activity facts", "different numeric values are not duplicates").
  - Future-tense normalizer: "will X by Friday" sets `valid_at` = statement time, not deadline; deadline is not an invalidation.
- **(d) Correction**: MCP has `delete_entity_edge`, `delete_episode`, `clear_graph`; core has `remove_episode` (rebuilds node summaries). Duplicate pairs are recorded as `IS_DUPLICATE_OF` edges. **No unmerge / split / veto**; a wrong merge is permanent short of deleting episodes.
- **(e) Surface**: MCP tools `add_memory, search_nodes, search_memory_facts, delete_entity_edge, delete_episode, get_entity_edge, get_episodes, summarize_saga, build_communities, add_triplet, get_episode_entities, clear_graph, get_status` [V-src]. Custom Pydantic entity types; `group_id` namespacing.
- Benchmarks: DMR 94.8% vs MemGPT 93.4%; LongMemEval "up to 18.5%" accuracy improvement, 90% latency reduction [V-doc abstract]. No person-identity metric.

## 2. Mem0

- https://github.com/mem0ai/mem0 (70,166 stars, Apache-2.0, pushed 2026-12-04).
- Big 2026 change [V-doc https://docs.mem0.ai/migration/oss-v2-to-v3 + v2.0.0 release notes]: **graph memory removed from OSS** (~4,000 lines: Neo4j/Memgraph/Kuzu/AGE/Neptune drivers); now Platform-only. OSS extraction is **single-pass ADD-only** (no UPDATE/DELETE events), MD5 exact dedup, entity extraction via spaCy into a parallel `{collection}_entities` store used only as a **ranking boost** in hybrid search. [V-src: `mem0/utils/entity_extraction.py`, no graph module in tree]
- (a) No entity merging at all in OSS. (b) only search similarity score (threshold default 0.1). (c) No contradiction handling - "changed facts are stored alongside old ones and retrieval ranking is expected to surface current information"; SQLite history DB exists (`history_db_path`) [V-src] but no documented provenance API. (d) delete. (e) `add/search/get_all/delete`, REST, MCP.
- Older (v0/v1) graph memory did LLM-driven entity/relation extraction with embedding-similarity node matching and an LLM "delete outdated relations" step [U - recalled, code now removed].
- Benchmarks claimed: LoCoMo 71.4 -> 91.6, LongMemEval 67.8 -> 93.4 [V-doc vendor-reported].
- Lesson: the most popular memory lib retreated from graph/entity consolidation to "append and let ranking sort it out". That is exactly the vacuum a person-identity layer fills.

## 3. Letta / MemGPT

- https://github.com/letta-ai/letta (25,674 stars, Apache-2.0, pushed 2026-10-18).
- People are represented as **free-text core memory blocks** (label `human`), edited by the agent with `memory_insert`, `memory_replace`, `memory_rethink` (older `core_memory_append/replace` deprecated); long-term `archival_memory_insert/search` (embedding search, tags); `conversation_search` [V-doc docs.letta.com].
- (a) no entity resolution; the LLM decides. (b) none. (c) no structured provenance or validity time; blocks can be read-only. (d) text rewrite. Good model for **"pinned owner-asserted context"** but nothing for multi-person identity.
- DMR benchmark originated here (MemGPT paper); it is single-session fact recall, not identity.

## 4. Cognee

- https://github.com/topoteretes/cognee (33,879 stars, Apache-2.0, pushed 2026-12-07).
- [V-doc https://docs.cognee.ai/guides/memify-entity-deduplication] Post-hoc `consolidate_entities_pipeline`: embed entity names, cosine >= `similarity_threshold` (default 0.85; docs example uses 0.6 so "NYC"~"New York City"), plus normalized-name equality; `allow_cross_type=False`; `protect_node_types`; top_k=10 blocking.
- Canonical = most-connected node, tie -> oldest -> name. Edges re-pointed, descriptions unioned, duplicates **deleted**.
- `dry_run=True` logs the merge plan; merge report (`canonical_id`, `merged_from`) logged. **No undo** - docs say restore from backup.
- Optional ontology resolver (RDF/OWL, rdflib, fuzzy) links extracted names to canonical concepts at extraction time [V-doc].
- Lesson: dry-run merge plan is good; destructive, threshold-on-name-embedding merging is exactly wrong for people (common names collide).

## 5. Supermemory

- https://github.com/supermemoryai/supermemory (32,125 stars, MIT, pushed 2026-12-06). Public repo is client/app side; the engine is hosted/closed [U, per third-party review].
- [V-doc supermemory.ai/docs/concepts/graph-memory] Memories relate via `updates` (supersession/correction; old version kept, `isLatest=false`), `extends` (adds detail; both valid), `derives` (inferred from premises). Update API "creates new version".
- No documented entity/person resolution or confidence. Good vocabulary for fact lineage (supersede vs extend vs derive).

## 6. LangMem / LangChain entity memory

- https://github.com/langchain-ai/langmem (1,818 stars, MIT, pushed 2026-11-16).
- `create_memory_manager(schemas=..., enable_inserts, enable_updates, enable_deletes)`; "profile" pattern = one schema'd record updated in place (`enable_inserts=False`); "collection" pattern = many docs [V-doc]. Deletes emit a removal marker + replacement.
- Legacy LangChain `ConversationEntityMemory` (LLM-summarised per-entity strings keyed by name) is deprecated [U].
- No resolution, no confidence, no validity time. Useful idea: **schema-typed profile with an LLM patcher** - but the patcher should emit claims, not overwrite.

## 7. LlamaIndex PropertyGraphIndex

- https://github.com/run-llama/llama_index (53,178 stars, MIT).
- No built-in fuzzy entity dedup found; the canonical recipe (LlamaIndex/Neo4j blog) is vector-index top-10 candidates + Cypher filter on substring/edit-distance + same label, then merge with APOC [V-doc blog; built-in absence U].

## 8. Official MCP `memory` server

- https://github.com/modelcontextprotocol/servers/tree/main/src/memory (monorepo 92,620 stars).
- [V-src `src/memory/index.ts`] **Entity identity = exact `name` string**; `createEntities` skips names already present; relations require both names to exist. Observations are plain strings with no source, time, or confidence.
- Tools: `create_entities, create_relations, add_observations, delete_entities, delete_observations, delete_relations, read_graph, search_nodes, open_nodes`.
- This is the de-facto default many agents use for "remember people", and it has zero identity resolution. A drop-in-compatible tool surface on top of real ER would be an easy adoption path.

## 9. Basic Memory

- https://github.com/basicmachines-co/basic-memory (4,871 stars, **AGPL-3.0**, pushed 2026-12-07).
- Markdown files = source of truth; entity = note with title/permalink; observations `- [category] text #tag`; relations `rel_type [[Target]]`; unresolved forward references resolve when target note is created [V-doc]. Human-editable, git-diffable.
- No ER. Lesson: **human-readable, file-level audit** is valued by users; the forward-reference ("dangling mention, resolve later") idea maps to our "unresolved mention" concept.

## 10. OpenAI ChatGPT memory, Claude memory (public descriptions)

- ChatGPT [V-doc help.openai.com 8590148, 11146739]: "saved memories" (explicit list, kept until deleted) + "reference chat history" (implicit, changes over time). Deleting a chat does not delete memories derived from it; user must delete both. Corrections by telling ChatGPT it's wrong. No per-person entity model, no provenance shown, no confidence.
- Claude [V-doc support.claude.com 11817273, anthropic.com/news/memory]: memory organised as viewable/editable topics/summary; per-project memory scoping; incognito; sensitive topics excluded by default; pause vs reset. API-side "memory tool" is a file-directory tool the developer backs [U - not verified in this pass].
- Lesson: consumer memory has converged on **view / edit / delete / pause / scope**, i.e. user-correctable memory. Notable failure: **derived memory survives deletion of its source** (ChatGPT) - our `forget` must cascade from source to derived claims.

## 11. Microsoft GraphRAG

- https://github.com/microsoft/graphrag (36,945 stars, MIT).
- [V-src `index/operations/extract_graph/extract_graph.py::_merge_entities`] entities merged by **`groupby(["title","type"])`** - exact string. Descriptions from all mentions are concatenated and LLM-summarised. No fuzzy ER, no confidence, no split.
- Well-known failure mode ("one entity, seven identities" and the inverse, homonym collapse) [U secondary blogs].

## 12. A-MEM and MemOS

- A-MEM https://github.com/agiresearch/A-mem (1,240, MIT, last push 2025-12-12): Zettelkasten notes with LLM-generated keywords/tags/context; links by similarity; "memory evolution" rewrites neighbours' context [V-doc arXiv 2502.12110]. No entity identity or history of rewrites [U].
- MemOS https://github.com/MemTensor/MemOS (12,589, Apache-2.0): MemCube unit carries provenance + versioning metadata; lifecycle generation/organization/utilization/evolution; "traceability" [V-doc arXiv 2507.03724]. Not person-specific.

## 13. Person/identity/contacts MCP servers and adjacent ER tools

- Contacts access MCPs (no ER): mattt/iMCP (2,071 stars - Messages/Contacts/Reminders on macOS), chigwell/telegram-mcp (2,153), TKasperczyk/thunderbird-mcp (494), carterlasalle/mac_messages_mcp (346), MrGo2/icloud-mcp (97), fastmail MCPs. They expose raw address books; none resolve identity across sources.
- Personal CRM MCPs: harperreed/crm (29), arvarik/contrack (121), DexMCPServer (3, "fuzzy contact matching"), ppl-crm/ppl (2, "relational memory for people and their AI agents"). All < 500 stars, none do probabilistic ER with review queue.
- neo4j-labs/agent-memory (622, Apache-2.0): best-in-class agent ER design found. Composite scorer (deterministic 1.0; org acronym 0.97; token-prefix 0.92/0.88; else 0.45 fuzzy + 0.40 embedding + 0.15 context, renormalised; low-entropy penalty -0.25), bands auto-merge >= 0.90 / review >= 0.85, pending `:SAME_AS` edges with pending/confirmed/rejected, `resolve_on_ingest` default True since 0.7.0. Docs explicitly: "Missing identifiers are not evidence of a match"; "thresholds are score cutoffs, not guaranteed precision levels" [V-doc]. No unmerge documented.
- benseverndev-oss/goldenmatch (141 stars): ER -> "golden entities" with provenance, merge/split, audit, Fellegi-Sunter, "97 MCP tools". Below the 500-star bar but closest in spirit; worth a look, not a dependency [U - README only].
- Senzing: official MCP (mcp.senzing.com) is docs/codegen only and never sees data; a community server (jbutcher21/senzing-mcp-server) exposes `explain_relationship` (WHY: side-by-side confirmations vs conflicts) and `explain_entity_resolution` (HOW: which records merged and why) [V-doc listing; U on tool behavior]. Senzing's WHY/HOW is the right UX target for agents.
- Classical ER libs (for scoring, not agent surface): moj-analytical-services/splink (2,629, MIT, Fellegi-Sunter + EM, active), dedupeio/dedupe (4,534, MIT, last push 2025-07 - slowing), zinggAI/zingg (1,282, AGPL).

## 14. Benchmarks

- **DMR** (MemGPT): single-fact recall; near-saturated (Zep 94.8 vs MemGPT 93.4).
- **LongMemEval** (arXiv 2410.10813, ICLR 2025): 500 Qs; abilities = information extraction, multi-session reasoning, temporal reasoning, **knowledge updates**, **abstention** [V-doc]. Criticised as fitting in context windows [U]. Vendor scores ~93-94 (Mem0) [vendor].
- **LoCoMo** (snap-research/locomo, 1,307 stars, last push 2024-08): an audit claims 6.4% of answer key wrong and the LLM judge accepts up to 63% of deliberately wrong answers [U - third-party audit].
- **MemoryAgentBench** (arXiv 2507.05257): includes a **conflict-resolution** competency; multi-hop conflict accuracy reported in single digits [U secondary].
- **MEME** (arXiv 2605.12477, NeurIPS 2026): multi-entity, evolving memory; notes prior benchmarks test single-entity updates only [V-doc search snippet].
- **SubtleMemory** (arXiv 2606.05761): models fail to recognise unresolved conflict and abstain [U snippet].
- **No benchmark found measures person-identity accuracy** (homonym separation, cross-source alias linking, merge precision/recall, calibration of "same person?" answers). The ER community has person-linkage datasets (e.g. FEBRL synthetic, NC voter, DBLP-ACM authors) but none is wired into agent-memory evals [U on dataset names - from domain knowledge].

## 15. Standards relevant to "who is this human"

- **JSContact, RFC 9553** (May 2024, Proposed Standard) - JSON contact model; RFC 9554 (vCard extensions) and RFC 9555 (conversion; a 9555bis draft exists, Apr 2026) [V-doc]. Good canonical export shape; has per-property `@type`, `contexts`, `pref`, and explicit `uid`.
- **vCard 4.0, RFC 6350** - `UID`, `KIND`, `MEMBER`, `RELATED` [domain knowledge].
- **schema.org Person** with `sameAs` / `identifier` - the web's equivalence-assertion convention [domain knowledge, not re-verified].
- **WebFinger, RFC 7033** - resolve `acct:`/email-like URI to profile links [domain knowledge].
- **W3C DIDs / Verifiable Credentials 2.0** - cryptographic subject identifiers; relevant only for verified-identity claims, not for address-book ER [U].
- **OIDC `sub`+`iss`** and **SCIM** user schema - enterprise identity keys; useful as hard identifiers when present [domain knowledge].
- There is **no MCP-level standard for person identity**; agent-identity work (agent auth, "know your agent") is about identifying *agents*, not humans in the user's graph [U].

---

## 16. Gaps none of them fill (for a person-identity layer)

1. **Hard-identifier tier distinct from name similarity.** Everyone keys on names (MCP memory, GraphRAG, Graphiti step 1, Cognee). Nobody treats a verified email/phone/handle as near-certain evidence and a name match as weak evidence, or uses a conflicting hard identifier as negative evidence.
2. **Calibrated match probability with explanations.** No system returns P(same person) with per-feature evidence (Fellegi-Sunter m/u weights). Neo4j Labs computes a score but warns it is not a precision level. Senzing WHY/HOW is the only explanation UX, and it is not an agent-memory product.
3. **Reversible merges: unmerge, split, veto ("never merge these two").** Zero systems. Cognee deletes; Graphiti has no unmerge; Neo4j Labs has `SAME_AS` rejected state but no split of an already-merged node.
4. **Review queue as an agent-facing primitive.** Only Neo4j Labs has a pending band. No system lets an agent ask "what's uncertain?" and resolve it with owner confirmation.
5. **Homonym safety / abstention.** Graphiti auto-merges a unique exact-name hit; nobody abstains with "two people named X exist; which one?" as a typed result.
6. **Owner assertions outranking inference.** No system distinguishes user-asserted facts (confidence 1, never silently overwritten) from inferred ones.
7. **Field-level provenance for contact data.** Graphiti has per-edge episode lists; nobody tracks "this phone came from source S, seen at T, last confirmed T2, asserted by owner".
8. **Forget that cascades.** ChatGPT documents that deleting a chat leaves derived memories. Nobody guarantees that forgetting a person suppresses re-creation on re-ingest (tombstone).
9. **Person-identity benchmark.** No benchmark measures merge precision/recall, homonym separation, or calibration for agent memory.
10. **Cross-source identity graph separate from narrative memory.** All systems mix "who is this?" with "what did they say?". An identity layer other memory systems can call (a resolver service) does not exist.

## 17. Design patterns to adopt

1. **Bitemporal claims (Graphiti):** every fact carries `valid_from/valid_to` (world time) and `recorded_at/retracted_at` (system time). Never delete; supersede. Enables "what was Alice's email in 2024?" and "what did we believe last week?".
2. **Fact supersession vocabulary (Supermemory + Graphiti):** typed relations between claims: `supersedes` (contradiction/correction), `extends` (adds detail, both valid), `derived_from` (inferred), plus `is_current`. Adopt Graphiti's contradiction guardrails as deterministic rules for contact fields (e.g. a second email *extends*; a changed job title *supersedes* only with explicit evidence; activity never contradicts role).
3. **Claim-with-source:** store atomic claims `(person, attribute, value, source_id, source_record_ref, observed_at, asserted_by ∈ {source, owner, agent}, confidence)` and derive the canonical person card as a deterministic projection (rebuildable). Owner assertions are pinned and never overwritten by inference.
4. **Three-band ER with abstention (Neo4j Labs pattern, F-S scoring):** auto-merge only on hard identifiers or very high calibrated probability; review band -> pending `SAME_AS` candidate with explanation; below -> separate. Hard-identifier conflict = strong negative evidence. Low-entropy/common names get a penalty or a hard cap below auto-merge.
5. **Calibrated confidence:** fit F-S m/u by EM (Splink approach) per source pair; report P(match) plus top contributing features; measure calibration (ECE/Brier) on a labelled set built from owner review decisions. Return a typed `ambiguous` result (candidates + discriminating questions) rather than guessing.
6. **WHY / WHY-NOT / HOW explanations (Senzing):** `explain_match(a,b)` -> agreeing features, conflicting features, blocking keys, decision band; `explain_person(id)` -> which source records were merged, when, by which rule or reviewer.
7. **Reversible merge log:** merges are events over source records (not node deletion); `unmerge`/`split` replays the log; `veto(a,b)` persists a cannot-link constraint honoured by every future resolution run.
8. **Dry-run merge plans (Cognee):** any bulk resolution emits a plan + diff before applying.
9. **Tombstoned forget with cascade:** forgetting suppresses at one read predicate, purges derived claims, and blocks re-creation from re-ingested source data.
10. **Drop-in MCP surface:** offer tools that superset the official MCP memory server names (`search_nodes`, `open_nodes`, `add_observations`) so existing agents adopt it, plus identity-specific tools: `resolve(mention|identifier) -> {person | ambiguous | none, p, explanation}`, `same_person(a,b) -> {p, band, why}`, `propose_update(person, field, value, source)` (creates a claim, routed through supersession rules), `review_queue()`, `confirm/reject/veto/split`, `forget`.
11. **Export to JSContact (RFC 9553)** as the canonical external representation, with `uid` stable across merges (alias map for retired ids).
12. **Build the missing benchmark:** a person-identity eval (homonyms, aliases across sources, changed emails, nicknames, shared family numbers) measuring merge precision/recall, abstention rate, and calibration. This is a publishable gap and a credible "best in the world" claim.

## 18. Reuse vs build (prior-art stance)

- Reuse: Splink (MIT, 2.6k, active) or its F-S/EM approach for scoring; Graphiti's contradiction-prompt guardrails and future-tense normalizer as reference logic (Apache-2.0); JSContact as schema; MCP memory tool names for compatibility.
- Avoid as dependencies: Cognee/GraphRAG/Mem0 ER (name-keyed or removed); Basic Memory (AGPL); Zingg (AGPL); dedupe (slowing activity).
- Build: hard-identifier tier + negative evidence, reversible merge log with veto/split, owner-assertion precedence, cascaded forget, WHY/WHY-NOT explanations, abstaining resolver API, and the person-identity benchmark - none exist in any 500+ star project.
