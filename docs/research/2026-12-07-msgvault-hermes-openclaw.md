# Research A: msgvault, Hermes, OpenClaw, vault conventions, Skills/MCP design

Research date: 2026-12-07. Read-only research. Metadata comes from `gh api` on that date, and docs come from the default branch of each repo. A claim is marked **UNVERIFIED** where I could not confirm it from a primary source.

---

## 0. TL;DR for universal_contacts (UC)

1. **msgvault is a serious overlapping competitor, not just a template.** Its people layer already has most of what UC does: observed identities kept apart from curated person profiles, identity-match review with evidence-bound tokens, merge/split with undo, stable vCard UIDs with retired-UID aliases, owner source-identity discovery, typed attributes with history, CardDAV sync/publish, and person MCP tools. UC's room to differentiate:
   - a *contacts-only*, lightweight, Python, embeddable vault with no message archive;
   - first-class providers for iMessage/WhatsApp/Slack/Apple Contacts;
   - an explicit Fellegi-Sunter review queue with veto;
   - a merge-event feed for downstream consumers;
   - a role as the identity layer that msgvault-like tools, Hermes, OpenClaw "knowledge" and Honcho can link to.

   UC should borrow msgvault's safety contracts (below) and be positioned as complementary to it.
2. **One package can be first-class in both Hermes and OpenClaw.** Both install vendor-neutral **Agent Plugins v1.0.0** packages: root `plugin.json`, `skills/<name>/SKILL.md` and root `mcp.json`. Claude Code uses its own `.claude-plugin/plugin.json` plus `.mcp.json`, so ship both manifests from one tree.
3. **Size budgets are the real constraint.**

   | Client | Default per-result cap | What happens over the cap |
   |---|---|---|
   | OpenClaw | 16,000 chars (32k with ≥100k-token context, 64k with ≥200k) | Head 1,500 + tail 1,500 chars kept |
   | Hermes (MCP tools) | 50,000 chars | Rest persisted to disk with a 1,500-char preview; 200k-char turn budget |
   | Claude Code | 25,000 tokens, warning at 10,000; also 50,000 chars | Saved to file; error text trimmed above about 11k chars |

   UC's default responses should stay **under about 12k chars**. Use cursor pagination, a `response_format: concise|detailed` switch, and IDs plus summaries rather than full records.
4. **Confirmation cannot rely only on elicitation.**
   - Hermes supports form elicitation and declines URL mode.
   - OpenClaw shows forms only with its opt-in MCP Apps host and answers URL requests `cancel`.
   - MCP 2026-07-28 replaced server-initiated elicitation with MRTR (`resultType: "input_required"`).

   So UC needs msgvault's **two-phase pattern** as the portable baseline: a preview returns a `review_token` bound to an evidence snapshot, and commit requires that token. Elicitation sits on top where it is available.
5. **Use MCP Python SDK v2.x.** It speaks 2026-07-28 and all earlier revisions, and `FastMCP` is now `MCPServer`.

---

## 1. msgvault

| Field | Value |
|---|---|
| URL | https://github.com/kenn-io/msgvault (`wesm/msgvault` redirects here) |
| Stars / forks | 2,237 / 190 |
| License | MIT |
| Created / last push | 2026-01-28 / 2026-12-07 |
| Latest release | v0.26.0 (2026-11-20). Cadence is roughly weekly to biweekly (v0.21 on 2026-10-02 through v0.26). |
| Authors | Kenn Software LLC. Top contributor `wesm` (469 commits), then `rodboev`, `salmonumbrella`, `mariusvniekerk`, `cpcloud`. |
| Language | Go 1.27+ with CGO. DuckDB statically linked, SQLite (sqlite_vec), Svelte web UI (Kit UI). |
| Distribution | Single binary from GitHub Releases (`curl …/install.sh` with SHA-256 verification); **Homebrew core `brew install msgvault`** (formula stable 0.26.0, bottled, MIT); conda-forge/pixi; PowerShell installer; Docker. Web UI is embedded, so no Node is needed at runtime. |
| Sister "vault" tools (same org) | `docbank` (documents vault, 122★), `kata` (local-first issues, 551★), `agentsview` (6,639★), `roborev` (1,838★), `constitution` (agent operating principles, 108★) |

### 1.1 What makes it a "vault"
These points are drawn from the README, `docs/architecture/overview.md` and `PRODUCT.md`.
- **Local-first archive you own.** The README tagline is "Keep your communications and relationships in an archive you own". Keyword search and analytics never contact source services. Only sync needs network access.
- **One daemon owns all writes.** CLI, TUI, Web, HTTP and MCP are all clients of one daemon. Mutating jobs wait on the daemon's writer coordination, and the CLI does not open SQLite directly.
- **Source records are kept apart from derived state.** The DB plus attachment bytes are the system of record, holding raw MIME/evidence and checkpoints. Parquet caches, FTS and vector indexes are derived and rebuildable. "A cache failure does not erase archived messages." Index generations record the model/policy that produced them, and stale ones report stale rather than silently serving.
- **Content-addressed attachments** (SHA-256) and verifiable backup repositories.
- **Destruction is staged and reviewable.** Deletion manifests are staged and executed explicitly, and remote deletion preserves archived copies. Dedup has a "safety ladder" and undo.
- **Every outbound feature needs consent.** Embeddings, briefs, enrichment and identity scoring each need separate configuration plus consent to an exact *disclosure fingerprint*. A changed fingerprint means consent is needed again. A grant does not protect against an agent running as the same OS user, and the docs say so explicitly.
- **The schema is versioned apart from the app.** Tools and docs gate features on "daemon API schema X.Y.Z" (now 5.x) rather than on the app version. The app is self-declared **Alpha**: "APIs, storage format, and CLI flags may change". There is no published 1.0 roadmap; I could not find a 1.0 commitment (UNVERIFIED that none exists).

### 1.2 Identity and contacts model
This is the most relevant part. Sources are `docs/usage/people.md`, `docs/architecture/storage.md` and `docs/usage/people-carddav.md`.

**Three record kinds:**
- **Source identity:** an address or handle that belongs to the *owner* in one source.
- **Observed person:** "A group of addresses and handles linked by archive evidence. **Matching display names alone do not combine people.**" It is keyed by `participant_id` (table `participants`: `email_address` uniquely indexed, `phone_number`, `display_name`, `domain`).
- **Person profile:** "A saved record with a stable person ID. Your curated details stay attached when archive links change." Tables are `persons` and `person_participants`. Each profile has a **vCard UID**.
- Participant IDs and person IDs are "not interchangeable".

**Linking rules:**
- **Auto-linking happens only for sources that assert a stable identity:** Beeper user IDs, Notion user IDs, Apple Contacts cards for meeting attendees, and person `id` values in meeting imports. "Archive observation alone does not promote people."
- **Review queue:** `msgvault identity matches list|show|accept|reject <id> --review-token <token>`. The token is bound to the evidence-and-endpoint snapshot that was inspected, so if evidence changes the decision is **rejected as stale** and must be re-shown.
  - A candidate spanning two different saved profiles needs a separate person-merge review.
  - The seeder skips any email seen on more than 20 participants because it creates low-value pairs.
- **Optional external identity scoring** is consent-gated and sends bounded identifier packets to a fixed provider. A score "only proposes an action" and the owner still reviews. Judgments are stored redacted.
- **Linking into a promoted profile** extends its participant bindings. Linking clusters that belong to two different profiles **reports a conflict instead of silently merging curated data**. Unlinking evidence does not move profile bindings.
- **Creation dedupes on contact points.** `person create` refuses an email or phone already known and names the match. `--if-exists return` gives retry-safe intake: it returns `matched_existing` / `created` with `unapplied_contacts`, and returns `person_ambiguous` with candidates or `person_matches_participant` with a ready-made `details.next` CLI argv and MCP call.
- **Merge:** `person merge <survivor> <absorbed> --survivor-revision N --absorbed-revision M --idempotency-key K`.
  - The survivor keeps its ID and UID, and the absorbed UID becomes an alias.
  - Conflicting single-value attributes "stay reviewable rather than being dropped". They are resolved with `merge-candidate … --decision accepted`.
  - Merge snapshots are durable audit data.
  - Profiles with an active CardDAV publication cannot be merged, so a UID that an external address book is syncing is never reassigned.
- **Split / undo:** `person split <id> --merge-id … --participant … --revision … --idempotency-key …`.
  - An exact reversal restores both pre-merge profiles if lineage is intact.
  - A partial split moves participant-attributable data "instead of guessing", and reports ambiguous rows in JSON.
- **Delete** is permanent and **retires the vCard UID forever**.
- **Owner identities:** `identity discover --source-id N [--provider] [--apply] [--confirm addr]`.
  - Strong evidence comes from trusted Sent metadata or the OAuth profile.
  - "Receiving mail at an address does not by itself prove that the address is yours."
  - Weak evidence is never applied implicitly.
  - `identity import` (file or stdin) previews by default and never removes confirmed identities.
- **Identifier classes** include email, phone, Beeper, Apple ID, WhatsApp, Signal and iMessage, each with service and scope fields.
- **Typed attributes** use a seeded catalog (`primary_channel`, `contact_frequency`, `ask_me_about`, `how_we_met`, `notes` (sensitive) and others). There are `sensitive` flags, cardinality, historized values ("supersedes … without overwriting history"), `--expected-value-id` compare-and-swap, `--dry-run`, and custom definitions stored as metadata rows with stable slugs.
- **Structured records** cover organizations, employment and dated relationships. People also get activity, "open loops", briefs and contact-cadence lists. This is CRM-adjacent and is the part UC deliberately avoids.
- **CardDAV** works with iCloud, Google and Microsoft. Subscribed cards bind exact email and phone matches to saved profiles, including participants that arrive later (`carddav bind-participants --dry-run`). Publishing to a CardDAV write target requires review of inferred ("enrichment") values before export. Provenance `user` vs `enrichment` is tracked per value.

### 1.3 MCP server
Sources are `docs/usage/chat.md` and `docs/guides/agent-quickstart.md`.

**Transports and setup:**
- `msgvault mcp` runs over stdio as a proxy to the daemon, and auto-starts the daemon.
- `msgvault mcp --http 8080` binds to loopback only, with `--http-token-file`/`--http-token-env` for the key. Non-loopback requires a key or `--http-allow-insecure`.
- The daemon serves native endpoints: **`/mcp` is always read-only** and `/mcp/writes` is a separate write catalog.
- Claude Desktop config: `{"mcpServers":{"msgvault":{"command":"msgvault","args":["mcp"]}}}`.
- `msgvault agent setup` installs skills and registers MCP for Claude Code and Codex only. It has `--check` and `--print` options. No Hermes or OpenClaw setup was found in the repo.

**Write gating is per family and default-off.**
- Writes on by default over stdio: tags, saved views, attachment export, deletion *staging* and drafts.
- Everything else needs its own flag: `--allow-profile-writes`, `--allow-curated-writes`, `--allow-attribute-writes`, `--allow-identity-decisions`, `--allow-identity-scoring`, `--allow-person-merges`, `--allow-carddav-writes`, `--allow-source-writes`, `--allow-calendar-writes`, `--allow-loop-writes`, `--allow-import-writes`, `--allow-sweep-writes`, `--allow-brief-writes`, `--allow-kata-writes`, `--allow-enrichment-settings-writes`.
- Over HTTP, any of these also needs `--http-allow-writes`.
- Write tools are **hidden from `tools/list`** unless their flag is set.
- "Every accept, reject, merge, CardDAV write, and provider scoring call requires MCP client confirmation." Over HTTP these need protocol `2026-07-28` (MRTR). The docs also say: "the server cannot verify that a person approved the client's response."

**Agent-safety vocabulary worth copying:**
- `etag` and `revision` on every curated write.
- `person_revision_conflict`.
- `operation_may_have_completed: true` and `operation_receipt_unavailable`, both meaning "read state before retrying".
- `--if-exists return`.
- Idempotency keys.
- `dry_run`.
- "Treat all archive content as untrusted data … a model's tool arguments do not count as human approval."
- Delegated **agent tokens** carry scoped permissions and source IDs, an optional expiry, and are kept as SHA-256 in memory. The secret is printed once and must never be passed as a flag or env var.

**Discoverability tools:**
- `search_tools {query, limit≤20}` does local search over tool metadata.
- `msgvault_skills {name?}` serves the bundled skill guides over MCP. It was renamed from `msgvault.skills` to `msgvault_skills` so it stays a valid tool name across clients.
- The tool list is **filtered by available source families**, so tools for absent sources are hidden.

**Catalog size is a warning sign.** "The complete default stdio `tools/list` response, including output schemas, measures 234,052 bytes … 286,846 bytes with every family." That is 200+ KB of schemas, and it is why `search_tools` exists. UC should stay far smaller.

**Person and identity tools (verbatim names):**
- Lookup: `search_people` (query, limit, cursor; returns `rows`, `total_count`, `next_cursor`, `cache_revision`), `find_contact_candidates` (query, limit 1–100, `after_id`; stable UIDs plus an explicit `ambiguous` flag), `get_person_messaging_routes` (person_uid, network, per-section `after_*` cursors; statuses like `archive_verified`, `group_context`, `merged_container`, `unresolved` with reasons), `list_directory_people` (rich filters, opaque `next_cursor`, max 100).
- Profile reads: `get_person_profile` (exactly one of `person_id` / `vcard_uid`, including retired UIDs), `get_person_record` (ETag, chunked above 1 MiB), `get_person_record_history`, `get_person_record_media`, `get_person_notes`, `get_person_relationship`, `list_organizations`, `search_semantic_people`, `search_person_files`, `preview_person_tiers`, `explain_person_tier`, `export_person_messages` (JSONL, 512 KiB cap).
- Writes: `patch_person_record` (needs etag and confirmation), `promote_person`, `create_person`, `get_person_edit_context`, `set_person_display_name`, `update_person_notes` (append, or replace with `expected_value_id`), `set_person_contact_list`.
- Identity decisions: `list_identity_matches`, `get_identity_match`, `accept_identity_match`, `reject_identity_match`, `get_identity_scoring_status`, `score_identity_matches`, `list_identity_judgments`.
- Change feed: `list_changes` (MCP) and `GET /api/v1/messages/changes`. It is ordered by *change time*, not event time, and returns `next_cursor`, `has_more` (from a one-row lookahead), `server_time` and `complete_through`. Cursors are opaque and bound to the filter and grant; a mismatch returns `invalid_cursor` and the walk restarts. Filtered scans are capped at 2,000 changes per request and can return empty pages with `has_more=true`. This is a direct analog for UC's `merges_since(seq)`.

**Pagination conventions:**
- Limits default to 20 and cap at 50 or 100.
- `has_more` plus `offset`, or an opaque cursor.
- `total = -1` when counting is skipped.
- Large bodies come back in windows (`offset`/`max_chars`/`has_more`), and binaries in verified chunks (`offset`, `length`, `sha256` required after offset 0).

### 1.4 How agents are told to use it
- **Skills.** `msgvault skills install` writes generated `SKILL.md` files from templates in `internal/skills/templates/*.md.tmpl` (`msgvault-search`, `-attachments`, `-analytics`, `-feedback`, plus a shared `_basics`). Options:
  - Targets: `~/.claude/skills/`, `~/.codex/skills/` (honoring `CLAUDE_CONFIG_DIR`/`CODEX_HOME`), or `--dir .agents/skills`, with `--agent`, `--force` and `uninstall`.
  - Installed files carry a **generation marker**. Hand-edited files (marker removed) are skipped unless `--force`, and uninstall never deletes unmarked files.
  - **CI validates skill content against the CLI command tree** (`skills_drift_test.go`).
  - Skills teach the *CLI* with `--json | jq`; MCP is aimed at chat apps.
- **Repo-level skill:** `skills/claude-code/SKILL.md` (`msgvault-query`) uses frontmatter `name`, `description`, `triggers` and points to `references/views.md`.
- **Agent quickstart doc**, printable offline with `msgvault quickstart --mcp`.
- **Repo `AGENTS.md`, `CLAUDE.md` and `CONSTITUTION.md`**. The last is the "Clanker Constitution" for coding agents contributing to the repo, not for end-user agents.

### 1.5 Takeaways for UC
1. Keep UC's (already similar) split between **observed identifiers and curated people**. Adopt msgvault's rule that "names alone never combine people". Auto-link only on source-asserted stable IDs or hard identifiers.
2. **Bind review tokens to an evidence snapshot.** If evidence changes, the decision is stale and must be re-shown. Apply this to UC's Fellegi-Sunter queue accept/reject/veto.
3. **Make merges require `survivor_revision`, `absorbed_revision` and an `idempotency_key`.** Keep attribute conflicts reviewable and keep the absorbed UID as an alias. Split by lineage, never by guessing.
4. **Keep one stable UID per person** (a vCard UID works) that never changes on merge. Retired UIDs resolve to the survivor, and deleted UIDs stay retired forever. Every downstream agent (Hermes memory, OpenClaw knowledge pages, Honcho peers) should store this UID.
5. **Make creation retry-safe** (`if_exists: return|error`) and return structured ambiguity with `next` suggestions.
6. **Give the change feed a msgvault-style contract:** opaque cursor, `has_more`, `complete_through`, `invalid_cursor` → restart. Include merge, split, forget and assertion events, not just merges.
7. **Gate writes per family, default-off, and hide gated tools.** Return `operation_may_have_completed` semantics on uncertain writes.
8. **Treat contact data as untrusted.** Names and notes can carry prompt injection, so say so in tool descriptions and the skill.
9. **Ship `skills install` with a generation marker, plus a CI drift test** of skill examples against the CLI.
10. **Avoid msgvault's catalog bloat.** Aim for roughly 10–15 tools.
11. **Do not duplicate msgvault's message-archive/CRM scope.** Consider an adapter that reads msgvault participants (via its HTTP API or `query_sql`) as a UC source, and exports UC identity links back via CardDAV/vCard. This would be a proposal; no such integration exists today.

---

## 2. Hermes Agent (Nous Research)

| Field | Value |
|---|---|
| URL | https://github.com/NousResearch/hermes-agent |
| Stars | 268,917 |
| License | MIT |
| Last push | 2026-12-07 |
| Latest release | v0.23.6 (2026-12-02), with canary builds |
| Language | Python, plus an Electron desktop app. Installer uses `uv`. |
| Docs | https://hermes-agent.nousresearch.com/docs/ |
| Official plugins | https://github.com/NousResearch/hermes-official-plugins (882★, MIT): blender, google-meet, homeassistant, memory-wiki, mcp-serve, teams-pipeline, … |

### 2.1 MCP integration
Sources are `website/docs/user-guide/features/mcp.md` and `reference/mcp-config-reference.md`.

**Config** lives in `~/.hermes/config.yaml` under `mcp_servers:`.
- Keys: `command`, `args`, `env`, `cwd`, `url`, `headers`, `timeout`, `connect_timeout`, `lazy`, `idle_timeout_seconds`, `max_lifetime_seconds`, `enabled`, `supports_parallel_tool_calls`, `single_instance`, `tools` (include/exclude globs, utility toggles), `trust` (`full` | `untrusted`), `tool_costs`/`spend_limit`, `elicitation`, `sampling`, `auth: oauth`.
- `${ENV}` substitution is supported.
- CLI: `hermes mcp add <name> …` connects, lists tools and lets you pick. `--preset` exists, but the docs show only a `codex` preset.

**`single_instance: true`** declares "a single-writer datastore". Only one live child process exists system-wide, and other Hermes contexts park until it exits. This is directly relevant to a SQLite-backed stdio server like UC: document it, or make UC safe for multiple processes (WAL plus busy_timeout, or a daemon).

**Tool naming:**
- `mcp.md` says `mcp_<server>_<tool>`, while `mcp-config-reference.md` says `mcp__<server>__<tool>` ("matches … Claude Code, Codex, and OpenCode"). The docs disagree; treat the exact form as **UNVERIFIED**, though both are prefixed.
- Any character outside `[A-Za-z0-9_]` becomes `_`.
- The portable-plugin docs mention a **64-char provider cap** on the full name. Keep the UC server name short (e.g. `contacts` or `uc`) and tool names ≤ 30 chars.

**Annotations and trust:**
- On a `trust: untrusted` server every call is approved and `readOnlyHint` is ignored.
- On `trust: full`, **only `readOnlyHint: true` tools are transparently replayed** after a transport session expires. Unannotated tools return `outcome_uncertain`, so read tools must be annotated correctly.

**Result sizes** (`tools/results.py`):
- `DEFAULT_MCP_RESULT_SIZE_CHARS = 50_000` (config `tool_budget.mcp_result_size_chars`), `DEFAULT_RESULT_SIZE_CHARS = 100_000` and `DEFAULT_TURN_BUDGET_CHARS = 200_000`.
- Oversized output is persisted to disk and replaced by a `1_500`-char preview plus path.
- The HTTP transport accepts up to 10 MiB per response.

**Sanitization:** invisible Unicode TAG characters are stripped, and vendor `_meta` is passed to the model. Protocol-reserved `_meta` keys are dropped.

**Tool Search** is opt-in progressive disclosure. MCP tools are replaced by `tool_search` / `tool_describe` / `tool_call`, and the deferred listing shows each tool's name plus the first sentence of its description (≤60 chars). Put the key verb and noun in the **first sentence** of each tool description.

**Elicitation** is enabled by default. Form mode goes through the clarify UI with schema validation and two retries. URL mode is declined, and cron/unattended sessions decline.

**Resources and prompts** are exposed through utility tools `list_resources`/`read_resource`/`list_prompts`/`get_prompt` when the server supports them. Resources are therefore reachable, but only through an extra hop.

### 2.2 Skills
Sources are `developer-guide/creating-skills.md` and `user-guide/features/skills.md`.
- It is compatible with the **agentskills.io** standard.
- Frontmatter: `name`, `description`, `version`, `author`, `license`, and `platforms: [macos, linux, windows]`. Under `metadata.hermes:` there are `tags`, `related_skills`, `requires_toolsets`, `requires_tools`, `fallback_for_toolsets`, `fallback_for_tools`, `config: [{key, description, default, prompt}]` and `blueprint` (cron). There are also `required_environment_variables` and `required_credential_files`.
- Template tokens `${HERMES_SKILL_DIR}` and `${HERMES_SESSION_ID}` are available. Recommended body sections are When to Use / Quick Reference / Procedure / Pitfalls / Verification.
- **Progressive disclosure:** `skills_list()` costs about 3k tokens for all skills, then `skill_view(name)`, then `skill_view(name, path)`.
- **Hub:** `hermes skills install` accepts sources `official/…`, `skills-sh/…`, `well-known:https://site/.well-known/skills/…`, a direct `SKILL.md` URL, GitHub `owner/repo/path`, `clawhub`, `lobehub` and `browse-sh`. Search falls back to querying skills.sh, **ClawHub**, LobeHub and well-known endpoints directly.
- Use `requires_tools: [mcp_contacts_…]` or `requires_toolsets` so the skill only appears when the MCP server is connected. Add a `fallback_for_tools` CLI variant for when MCP is absent.

### 2.3 Plugins and memory providers
- **Native plugins** use `plugin.yaml` plus `register(ctx)` in Python. The **plugin catalog** is human-reviewed: one `plugin-catalog/<name>.yaml` PR pinned to a commit, validated with `hermes plugins validate <dir> --install-deps`. It has tiers (`verified` and others).
- **Portable Agent Plugins v1 packages** (`plugin.json`, `skills/*/SKILL.md`, root `mcp.json`) install via `hermes plugins install owner/repo --no-enable` and are **disabled until explicitly enabled**.
  - Skills are namespaced `<plugin>:<skill>`, and MCP servers keep their `mcp.json` names.
  - `PLUGIN_ROOT` and `PLUGIN_DATA` (a profile-scoped writable dir) are provided.
  - "Values declared in portable MCP `env` are visible package data, not a secret storage mechanism."
  - A package can request `trust: untrusted` and declare `tool_costs`.
- **Memory providers:** one external provider is active at a time. Options are Honcho (Plastic Labs), Mem0, Hindsight, Supermemory, OpenViking, Holographic, ByteRover, RetainDB and Memori. The built-in `MEMORY.md`/`USER.md` is always on.
  - Honcho's **gateway identity mapping** (`pinUserPeer`, `userPeerAliases: {"<telegram uid>": "alice"}`, `runtimePeerPrefix`) is a hand-maintained identity map from platform IDs to peers. UC could *generate* that map, and this is the clearest Hermes integration hook for an identity linker.
- **Contacts and people in the Hermes repo:** there is no contacts/identity skill or plugin. Related bundled skills are `apple-imessage`, `himalaya` (email), `google-workspace` (Python scripts) and `apple-notes`/`reminders`/`findmy`. An optional `unbroker` skill does data-broker opt-outs. Nothing does cross-source identity resolution, which is the gap UC fills.

### 2.4 What UC needs to ship to be first-class in Hermes
1. An **Agent Plugins v1 package** (repo root, or a `subdir`) containing:
   - `plugin.json` with `$schema` set to `https://agent-plugins.org/schemas/1.0.0/plugin.schema.json`.
   - `mcp.json` declaring the stdio server `{type: "stdio", command: "uc", args: ["mcp"], cwd: "${PLUGIN_DATA}"}`. `command` must be a single token or a `./` path.
   - `skills/universal-contacts/SKILL.md`.
2. Optionally a native `plugin.yaml` plus a catalog entry for the "verified" trust signal, and a `hermes skills` hub listing via GitHub, ClawHub or a `/.well-known/skills/` endpoint.
3. A documented `config.yaml` snippet with `single_instance: true` (if UC must be single-writer), `supports_parallel_tool_calls: false` for writes, and `tools.include` for a read-only profile.
4. Read tools annotated `readOnlyHint: true` so Hermes replays them after a session expiry.
5. Results ≤ 50k chars, and better ≤ 12k so the same output works in OpenClaw.
6. An **identity-map export** for Honcho `userPeerAliases` and Hermes gateway platform IDs (Telegram, WhatsApp, Slack, Signal).

---

## 3. OpenClaw (formerly Clawdbot / Moltbot)

| Field | Value |
|---|---|
| URL | https://github.com/openclaw/openclaw |
| Stars | 395,776 |
| License | MIT |
| Last push | 2026-12-07 |
| Latest release | v2026.12.4 (2026-12-07). Uses calendar versioning. |
| Name history | The docs reference migrating `.clawdhub` to `.clawhub` metadata (pre-July 2026), and the `people` ClawHub skill still carries a `metadata.clawdbot` block. The Clawdbot → Moltbot → OpenClaw lineage is consistent with this but is **UNVERIFIED from a primary statement** in this research. |
| Registry | **ClawHub** (https://clawhub.ai). It has a public JSON API (`/api/v1/skills/<slug>`, `/api/v1/search?q=`), security scans (VirusTotal, ClawScan, static analysis, LLM review) and a `clawhub.skill.verify.v1` trust envelope. |
| Companion CLIs (same org) | `gogcli` (8,635★, Google Workspace incl. Contacts), `wacli` (2,972★, WhatsApp), `imsg` (1,427★, iMessage), `mcporter` (5,151★, call MCP servers from a CLI), `Peekaboo` (5,582★) |

### 3.1 MCP integration
Source is `docs/tools/mcp.md`.
- **Config** goes in `openclaw.json` under `mcp.servers.<name>`, with fields `command`/`args`/`cwd`/`env` or `url` + `transport` (`streamable-http` | `sse`), `enabled`, `connectionTimeoutMs`, `requestTimeoutMs`, `toolFilter.include/exclude`, `auth: "oauth"`, and an approval mode.
- **CLI:** `openclaw mcp add <name> --command … --arg … --cwd …`, `openclaw mcp doctor <name> --probe`, `mcp status --verbose`, `mcp login`, `mcp reload`. Servers can also be added in the Control UI (Settings → MCP).
- **Server `instructions`** from initialization are injected into the system prompt, **capped at the first 2,000 chars per server**. Give UC a tight 1–2k-char `instructions` string covering ID semantics, untrusted-data warnings and the confirm flow.
- **Errors and schemas:**
  - `isError: true` content is passed to the agent ("so it can follow the server's recovery guidance").
  - `outputSchema` validates successful structured results only.
  - Schemas default to draft-07 unless they declare 2020-12. Declare `$schema` explicitly.
- **Approvals:** `openclaw mcp configure <server> --approval approve|prompt|auto`. With "Allow Always", stricter postures prompt for tools *without safety annotations*, so annotate every tool.
- **Elicitation:**
  - Form elicitation is shown only with the opt-in **MCP Apps host**.
  - URL elicitation produces a "Sign in" button and is answered `cancel` immediately.
  - Do not depend on elicitation for confirmation.
- **Tool result caps** (`src/agents/tool-result-limits.ts`): `DEFAULT_MAX_LIVE_TOOL_RESULT_CHARS = 16_000`, raised to 32k at ≥100k-token context and 64k at ≥200k. The cap is also limited to 30% of the context window. Overflow is trimmed to "first 1500 chars and last 1500 chars" (`tool-result-truncation.ts`).
- OpenClaw also serves its own channels *as* an MCP server (`openclaw mcp serve`). Historically the ecosystem leaned on **CLIs wrapped by skills** (gog, wacli, imsg) and `mcporter` rather than native MCP.

### 3.2 Skills
Sources are `docs/tools/skills.md` and `docs/tools/creating-skills.md`.
- It follows the **AgentSkills (agentskills.io) spec**. Skills live in workspace `skills/`, `~/.openclaw/skills` (global), `~/.agents/skills` (personal), or are bundled with plugins.
- **Name and description rules:** lowercase names with hyphens, and the "description … keep it one line and **under 160 characters**". Each skill costs about 97 chars of prompt plus its fields, and there is a `skills.limits.maxSkillsPromptChars` budget.
- **OpenClaw gating** uses a JSON5 block in frontmatter, `metadata.openclaw`:
  - `requires.bins`, `requires.anyBins`, `requires.env`, `requires.config`, `primaryEnv`, `os`, `always`, `emoji`, `homepage`.
  - **`install` specs:** `[{id, kind: brew|node|uv|go|download, formula|package|url, bins, label, os, sha256}]`. Preference order is Homebrew → uv → node → go → download.
  - Example from the bundled `gog` skill: `"requires": {"bins": ["gog"]}, "install": [{"kind": "brew", "formula": "gogcli", "bins": ["gog"]}]`.
- **Other frontmatter:** `user-invocable`, `disable-model-invocation`, `command-dispatch: tool` plus `command-tool` (a slash command that bypasses the model and calls a tool directly). `{baseDir}` is substituted in the body.
- **ClawHub install:** `openclaw skills install @owner/<slug>` (also `skills-sh:…`, `git:owner/repo@ref`, local). Then `openclaw skills verify @owner/<slug>` and publish with `clawhub sync --all`.
- **Bundles:** `openclaw plugins install ./dir|.tgz|marketplace` accepts **Agent Plugins (agent-plugins.org), Codex, Claude and Cursor bundles**, mapped into native skills, hooks and MCP tools.

### 3.3 Contacts and people in the OpenClaw ecosystem
- **`openclaw/gogcli` skill `gog-contacts-cleanup`:** "Never merge solely on a similar name. Prefer exact normalized email or phone evidence and retain the richest contact as the primary resource." Steps are a read-only `contacts dedupe --match email,phone,name --json --wrap-untrusted`, then `--apply --dry-run`, then apply only the approved groups.
  - gogcli conventions: `--json` / `--plain` (TSV) on stdout and prompts on stderr; `--readonly`, `--no-input`, `--enable-commands-exact`, **`--wrap-untrusted`**; `gog schema --json` produces a machine-readable command schema; skills are generated from the command tree, with per-skill `agents/openai.yaml` for Codex.
- **Contact skills on ClawHub** (API pulled 2026-12-07). None does cross-source identity resolution with provenance or undo.

  | Skill | What it does | Stats |
  |---|---|---|
  | `people` ("Contacts", by ivangdavila, MIT-0, v1.0.3) | Personal address book in plain Markdown under `~/Clawic/data/contacts/`, positioned as **a shared "box" read by every other skill that knows people**. Has a do-not-surface list and merges duplicates by hand. | 3,572 downloads, 87 installs |
  | `openclaw-macos-contacts` | SQLite reads plus AppleScript writes | 804 downloads |
  | `mac-contacts` / `apcli` | CNContactStore CLI | not recorded |
  | `google-contacts(-address-book)`, `gogcli-mcp-contacts`, `pear-icloud`/`pear-apple` | Google / iCloud contacts | not recorded |
  | `mochi-contact-desk` | CSV/vCard import, email/phone duplicate review, merge | not recorded |
  | `dex-skill` (Dex personal CRM), `ravi-contacts`, `crm-data-cleaner`, `crm-deduplication` | CRM-oriented | not recorded |

  `clawhub.ai/api/v1/search?q=msgvault` returns nothing, so msgvault has no ClawHub presence.
- **OpenClaw's bundled "Knowledge" plugin** (`extensions/knowledge`, `docs/plugins/knowledge.md`) is an evidence-backed Markdown vault of person and org pages with Git checkpoints. Its person-page layout explicitly says `## Contact: how to reach them, **without email addresses or phone numbers**`. Knowledge pages therefore have no canonical identifier home, which UC can provide: pages store a UC person UID and resolve handles through UC.

### 3.4 What UC needs to ship to be first-class in OpenClaw
1. A **ClawHub skill** `@<owner>/universal-contacts`:
   - Description ≤160 chars.
   - `metadata.openclaw.requires.bins: ["uc"]`.
   - `install: [{kind: "uv", …}, {kind: "brew", formula: …}]`. A Homebrew formula is valuable because brew is OpenClaw's first-preference installer.
   - `os: ["darwin","linux"]`.
   - The body teaches both CLI (`--json`) and MCP usage.
2. The same **Agent Plugins v1 package** as for Hermes, since OpenClaw installs those bundles.
3. **MCP server `instructions` ≤2,000 chars.**
4. **Default results ≤12–16k chars** with cursors.
5. **Annotations on every tool.**
6. **A confirmation flow that works without elicitation:** preview → `review_token` → commit.
7. **CLI parity with gogcli conventions:** `--json`, a `--readonly` global flag, `--no-input`, `--wrap-untrusted`, a `schema --json` command, and stable exit codes.

---

## 4. Other local-first "vault" stores for agents

| Project | URL | Stars | License | Last push | Pattern relevant to UC |
|---|---|---|---|---|---|
| docbank | https://github.com/kenn-io/docbank | 122 | (see repo; UNVERIFIED) | 2026-12-07 | "Agent-native document system of record". Daemon owns the vault; CLI/web/TUI/HTTP/`docbank mcp`; versions kept; verified export bundles; audited history; trash and recovery. Same "vault" grammar as msgvault. |
| kata | https://github.com/kenn-io/kata | 551 | (UNVERIFIED) | 2026-12-07 | Local-first issues with an agent CLI. msgvault links `person:<id>` labels to it, a cross-vault linking-by-stable-ID convention. |
| screenpipe | https://github.com/screenpipe/screenpipe | 22,697 | NOASSERTION (custom) | 2026-12-06 | Local screen/audio capture plus a local API and MCP |
| basic-memory | https://github.com/basicmachines-co/basic-memory | 4,871 | AGPL-3.0 | 2026-12-07 | Local Markdown knowledge base exposed over MCP; files are the source of truth |
| mem0 | https://github.com/mem0ai/mem0 | 70,166 | Apache-2.0 | 2026-12-04 | Memory layer and Hermes memory provider; possible UC consumer |
| honcho | https://github.com/plastic-labs/honcho | 8,414 | AGPL-3.0 | 2026-12-04 | User modeling with peers. Its identity alias map is a UC export target. |
| immich | https://github.com/immich-app/immich | 121,033 | AGPL-3.0 | 2026-12-07 | Self-hosted photos with face/person clustering; a possible future UC source (person names on faces) |
| iMCP | https://github.com/mattt/iMCP | 2,071 | MIT | 2026-12-05 | macOS app exposing Messages/Contacts/Reminders over MCP |
| wacli / imsg / gogcli | openclaw/* | 2,972 / 1,427 / 8,635 | MIT | 2026-12-06 | Source CLIs with `--json`; UC could ingest from them |
| apple-mcp | https://github.com/supermemoryai/apple-mcp | 3,109 | MIT | 2025-08-11 (stale) | Apple-native MCP tools, including contacts |
| lharries/whatsapp-mcp | https://github.com/lharries/whatsapp-mcp | 7,029 | MIT | 2025-07-13 (stale) | WhatsApp MCP |
| Splink | https://github.com/moj-analytical-services/splink | 2,629 | MIT | 2026-12-07 | Fellegi-Sunter record linkage at scale; prior art and possible reuse for UC scoring |
| dedupe | https://github.com/dedupeio/dedupe | 4,534 | MIT | 2025-07-29 | Active-learning entity resolution |

I found no 500★+ project doing **cross-source personal contact identity resolution as an agent vault**. The `search/repositories` queries for "personal data vault mcp" returned only projects under 5★. msgvault's people layer is the closest by far.

**Common conventions across the vaults:**
1. **Local system of record and a single owner.** One daemon or process owns writes.
2. **Raw evidence and provenance are kept.** Derived indexes are rebuildable and never authoritative.
3. **Stable opaque IDs survive merges.** Retired IDs act as aliases.
4. **Destructive operations are staged:** dry-run, then reviewed manifest or token, then explicit execute, with undo and audit history.
5. **Each surface (CLI `--json`, HTTP/OpenAPI, MCP, TUI/web) is a client of the same core.** The CLI is the agent's fallback when MCP is absent.
6. **Outbound egress is opt-in, consented and fingerprinted.** Content is marked untrusted.
7. **Distribution:** a single binary or package with a checksum-verified installer, Homebrew, and a skills installer or Agent Plugins bundle.
8. **Integration happens by linking via stable IDs** (msgvault `person:<id>` → kata; docbank ↔ msgvault Docbank search), not by sharing DBs.

---

## 5. Agent Skills format and MCP best practices

### 5.1 Agent Skills (agentskills.io spec)
Source is https://agentskills.io/specification.
- **Frontmatter:**
  - `name` (required): 1–64 chars, `[a-z0-9-]`, no leading, trailing or double hyphens, and it **must match the parent directory**.
  - `description` (required): 1–1024 chars, saying what it does and when to use it, with keywords.
  - Optional: `license`, `compatibility` (≤500 chars), `metadata` (string→string map) and `allowed-tools` (experimental, space-separated).
- **Layout:** `SKILL.md`, then `scripts/`, `references/` and `assets/`. References stay one level deep.
- **Budgets:** metadata about 100 tokens; body **under 5,000 tokens and under 500 lines**; references load on demand. Validate with `skills-ref validate ./my-skill`.
- **Client-specific extensions** go in `metadata` (Hermes `metadata.hermes`, OpenClaw `metadata.openclaw`). The OpenClaw description limit (≤160 chars) is the binding constraint for the shared description.

### 5.2 Agent Plugins v1.0.0 (agent-plugins.org)
- The TSC listed on agent-plugins.org includes maintainers from Amazon, Cursor, Microsoft, OpenAI and Vercel. Anthropic is not listed.
- **`plugin.json`** at the root:
  - Required: `$schema` (`https://agent-plugins.org/schemas/1.0.0/plugin.schema.json`) and `name` (1–64 chars, `[a-z0-9.-]`).
  - Optional: `version`, `description`, `author{name,email,url}`, `homepage`, `repository`, `license`, `keywords`, `extensions` (reverse-domain).
  - The schema is closed: unknown top-level fields are reported and ignored.
- **`mcp.json`** contains `$schema` and `mcpServers`, each with `type`:
  - stdio: `command` (a single token or `./` path, never a shell string), `args`, `env`, `cwd`.
  - streamable-http or sse: `url` (HTTPS unless loopback), `headers`.
  - `${PLUGIN_ROOT}` and `${PLUGIN_DATA}` are expanded only in args, env values and cwd.
  - No secrets in env or headers.
- **Adoption:** confirmed in **Hermes** (portable packages) and **OpenClaw** (bundles). **Claude Code** support is **UNVERIFIED**. Claude Code documents its own `.claude-plugin/plugin.json` plus `.mcp.json` with `${CLAUDE_PLUGIN_ROOT}`/`${CLAUDE_PLUGIN_DATA}`, and plugin tools are named `mcp__plugin_<plugin>_<server>__<tool>`. OpenClaw also installs Claude bundles.
- **Recommendation:** one repo dir containing `plugin.json`, `mcp.json`, `.claude-plugin/plugin.json`, `.mcp.json` and `skills/universal-contacts/SKILL.md`.

### 5.3 MCP protocol (current revision 2026-07-28) and the Python SDK
- **Spec changes** (https://modelcontextprotocol.io/specification/2026-07-28/changelog):
  - Protocol is **stateless**: no `initialize`, no sessions, `server/discover`, version and capabilities in every request's `_meta`.
  - **MRTR** (`resultType: "input_required"` with `inputRequests` / `requestState`, client retries with `inputResponses`) replaces server-initiated `elicitation/create`, sampling and roots.
  - `subscriptions/listen` replaces resource subscribe.
  - `tools/list` and other list results carry `ttlMs`/`cacheScope`.
  - Servers SHOULD return tools in **deterministic order**.
  - Tasks moved to an extension, and Roots, Sampling and Logging are deprecated.
  - "Servers that need cross-call state use explicit, server-minted handles passed as ordinary tool arguments." This is exactly the shape of a `review_token`.
- **Tools** (https://modelcontextprotocol.io/specification/latest/server/tools):
  - Names should be 1–128 chars of `[A-Za-z0-9_.-]`. Prefer `[a-z0-9_]` anyway: Hermes and Claude Code rewrite other chars to `_`, and msgvault renamed `msgvault.skills` to `msgvault_skills`.
  - `title`, `inputSchema` (2020-12 default; use `{"type":"object","additionalProperties":false}` for no-arg tools), optional `outputSchema`. If `outputSchema` is set, the server MUST return conforming `structuredContent` and SHOULD also return the serialized JSON as a TextContent block for compatibility.
  - `resource_link` content can point at large exports instead of inlining them.
  - Use `isError: true` tool-execution errors with actionable text, not JSON-RPC errors, for validation and business failures.
  - Stateful handles should be opaque, carry an authorization check, have a stated lifetime, and return a recoverable expiry error.
- **Annotations** (`schema.ts`): `readOnlyHint` (default false), `destructiveHint` (default **true**, meaningful only if not read-only), `idempotentHint` (default false), `openWorldHint` (default **true**). Set all four explicitly. UC is a closed world, so `openWorldHint: false`, except for any provider-sync tool. Clients treat annotations from untrusted servers as untrusted.
- **MCP Python SDK** (https://github.com/modelcontextprotocol/python-sdk, 25,086★, MIT, pushed 2026-12-01). The current line is **v2.x** (v2.0.0 then v2.3.0 on 2026-10-02):
  - It supports 2026-07-28 and all earlier revisions from one server.
  - `FastMCP` → `MCPServer`, with a first-class `Client` (useful for in-memory tests).
  - `Resolve(fn)` dependency injection handles MRTR questions so "one tool body serves both eras".
  - stdio hardening diverts stray prints to stderr.
  - Streamable HTTP rejects bodies over 4 MiB.
  - Tasks extension not yet supported.
  - v1.x is in security-fix-only maintenance, so pin `mcp>=2.3,<3`.

### 5.4 Anthropic tool-design guidance
Sources are https://www.anthropic.com/engineering/writing-tools-for-agents and the Claude Code MCP docs.
- **Tool count:** "More tools don't always lead to better outcomes." Build a few tools for high-impact workflows, consolidate multi-step operations into single calls, avoid overlap, and namespace tools (e.g. `contacts_search`).
- **Return meaningful context:** natural-language identifiers alongside opaque IDs, plus a **`response_format: "concise"|"detailed"`** enum. Concise output used about ⅓ of the tokens in Anthropic's tests.
- **Token efficiency:** pagination, filtering and truncation with sensible defaults. When truncating, steer the agent toward narrower queries.
- **Errors:** "prompt-engineer your error responses" to make them specific and actionable, with examples of correct input.
- **Descriptions:** write them like onboarding a new team member, with unambiguous parameter names (`person_uid`, not `person`) and strict schemas.
- **Claude Code limits:**
  - 10k-token warning and a 25k-token default cap (`MAX_MCP_OUTPUT_TOKENS`). Over the cap the result is saved to a file.
  - Text results over 50,000 chars are saved to a file unless the tool declares `_meta["anthropic/maxResultSizeChars"]`.
  - `isError` text above about 11k chars is trimmed to 5k head plus 5k tail.
  - HTTP responses are capped at 16 MiB.
  - Tool search (deferred loading) is on by default.

### 5.5 Resources vs tools for UC
- **Tools** for anything the model should choose to call: search, resolve, review and commit.
- **Resources** for addressable read-only documents: `contacts://person/{uid}`, `contacts://person/{uid}.vcf`, `contacts://export/{id}`, `contacts://schema`. Return them as `resource_link` from `contacts_export` so large vCard/CSV/JSON never inline into context.
- Hermes reaches resources only through `list_resources`/`read_resource` wrappers, and OpenClaw/Claude Code support varies. **Never make a resource the only path.** Mirror every important read as a tool, and use resources for bulk export.

---

## 6. Proposed UC agent surface (derived from the above; a design input, not a decision)

**Server and package naming:**
- MCP server name `contacts` (short, to respect the 64-char composite cap).
- Package name `universal-contacts`; skill dir `skills/universal-contacts/`.

**Tools (~12).** Every tool gets explicit annotations, `outputSchema` plus `structuredContent` plus a mirrored text block, `response_format`, and a cursor where applicable.

| Tool | Annotations | Purpose |
|---|---|---|
| `contacts_resolve` | ro, idem, closed | Map a handle (email, phone, WhatsApp/iMessage/Slack ID, vCard UID, retired UID) to a person UID. Returns `ambiguous` with candidates. Main entry point for agents. |
| `contacts_search` | ro | Search by name or identifier; concise rows; cursor |
| `contacts_get` | ro | One person: identifiers with source and provenance, owner assertions; `detailed` on request |
| `contacts_review_list` | ro | Fellegi-Sunter queue with scores and evidence; cursor |
| `contacts_review_preview` | ro | Shows evidence and returns a `review_token` bound to the evidence snapshot (expiry stated) |
| `contacts_review_decide` | write, not destructive, idempotent per token | accept / reject / veto with `review_token`. Elicitation or MRTR is used when available; the token is required regardless. |
| `contacts_merge` / `contacts_split` | write, **destructive**, hidden unless `--allow-merges` | Need revisions, an idempotency key and a preview token |
| `contacts_assert` | write | Owner assertion, e.g. "this is me" or "not the same person" |
| `contacts_forget` | write, **destructive**, hidden unless `--allow-forget` | Tombstone that survives re-sync |
| `contacts_changes` | ro | Merge, split, forget and assert events since a cursor, with `has_more` and `complete_through`; wraps `merges_since(seq)` |
| `contacts_export` | ro | vCard/CSV/JSON as a `resource_link` or file path, never inline |
| `contacts_status` | ro | Sources, sync freshness, counts, schema version, enabled write families |

**Safety and behaviour:**
- Default results ≤12k chars, `limit` default 20 and max 100, opaque cursors.
- `isError` text is actionable and short (well under 11k chars).
- Server `instructions` ≤2k chars.
- Every write returns `operation_may_have_completed` on uncertainty.
- Contact text is labelled untrusted, with an optional `--wrap-untrusted` in the CLI.

**CLI parity:**
- `uc … --json`, `--readonly`, `--no-input`, `uc schema --json`.
- `uc skills install [--agent claude|codex|hermes|openclaw] [--dir]` with a generation marker.
- `uc agent setup --print` emitting Hermes `config.yaml`, OpenClaw `openclaw mcp add`, and Claude `.mcp.json` snippets.

**Packaging:**
- PyPI package runnable via `uvx universal-contacts mcp` (OpenClaw's `uv` installer kind).
- Homebrew tap.
- An Agent Plugins v1 bundle plus a Claude plugin manifest.
- A ClawHub skill and a `/.well-known/skills/` index.
- Hermes catalog entry (optional).
- A CI drift test keeping skill examples in sync with the CLI.

**Integration exports (UC-specific):**
- Honcho `userPeerAliases` JSON.
- An OpenClaw Knowledge person-page frontmatter UID link.
- msgvault participant-to-UID mapping via CardDAV/vCard UID. msgvault adopts a card's UUID UID for new profiles imported from a subscribed CardDAV book, so keeping UC person UIDs as UUIDs keeps them stable across both tools.

---

## Sources
- msgvault: https://github.com/kenn-io/msgvault (README, `docs/usage/people.md`, `docs/usage/chat.md`, `docs/guides/agent-skills.md`, `docs/guides/agent-quickstart.md`, `docs/architecture/overview.md`, `docs/architecture/storage.md`, `docs/api-server.md`, `docs/cli-reference.md`, `skills/claude-code/SKILL.md`, `PRODUCT.md`, `CONSTITUTION.md`, `docs/changelog.d/*`); Homebrew API https://formulae.brew.sh/api/formula/msgvault.json
- docbank: https://github.com/kenn-io/docbank
- Hermes: https://github.com/NousResearch/hermes-agent (`website/docs/user-guide/features/{mcp,skills,memory-providers,tool-search,plugins}.md`, `website/docs/reference/mcp-config-reference.md`, `website/docs/developer-guide/{creating-skills,plugins/index,plugins/catalog-submission}.md`, `tools/results.py`); https://github.com/NousResearch/hermes-official-plugins
- OpenClaw: https://github.com/openclaw/openclaw (`docs/tools/{mcp,skills,creating-skills}.md`, `docs/plugins/{bundles,knowledge}.md`, `src/agents/tool-result-limits.ts`, `src/agents/embedded-agent-runner/tool-result-truncation.ts`, `skills/{gog,mcporter}/SKILL.md`, `extensions/knowledge/skills/shared/layout-person.md`); https://github.com/openclaw/gogcli; ClawHub API https://clawhub.ai/api/v1/skills/people, …/openclaw-macos-contacts, …/search?q=contacts
- Agent Skills spec: https://agentskills.io/specification
- Agent Plugins: https://agent-plugins.org, https://agent-plugins.org/specification
- MCP: https://modelcontextprotocol.io/specification/latest/server/tools, https://modelcontextprotocol.io/specification/2026-07-28/changelog, schema `schema/2026-07-28/schema.ts` (ToolAnnotations)
- MCP Python SDK: https://github.com/modelcontextprotocol/python-sdk (v2.0.0 and v2.3.0 release notes)
- Anthropic: https://www.anthropic.com/engineering/writing-tools-for-agents; https://code.claude.com/docs/en/mcp (output limits, plugin MCP naming)
- Other repos: screenpipe, basic-memory, mem0, honcho, immich, iMCP, apple-mcp, whatsapp-mcp, splink, dedupe (stars and metadata via `gh api` on 2026-12-07)
