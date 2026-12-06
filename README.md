# universal_contacts

A generic, AI-assisted **global contact mapper**: import people and identities from
every source you have, fuzzy-map them into canonical people with review and
provenance, and export them back out.

> **Status: seed extraction (v0.1.0).** This is the identity-resolution engine lifted
> out of a larger private codebase. The core engine works and is well tested; most of
> the connectors, all of the exporters, and the MCP server described below do not
> exist yet. See [Current state](#current-state) for the honest inventory.

## Mission

Everyone's contacts are scattered: an address book, three chat apps, two mailboxes, a
calendar, a CRM export, a Slack workspace. The same human appears as `Jon Smith`,
`J. Smith`, `+1 415 555 0100`, `jsmith@work.example` and `~Jonny` — and two records
that both say `John Smith` may be two different people.

This is not a "duplicate rows" problem. It is **entity resolution**: every record is a
node, every similarity signal a weighted edge, and resolved people are clusters in that
identity graph. `universal_contacts` aims to be the one place that graph lives:

- **Import from any source** — Apple Contacts, Google / iCloud CardDAV, vCard, CSV and
  CRM exports, WhatsApp, iMessage, email, Slack, calendars, msgvault.
- **Fuzzy entity resolution** into canonical people, with **confidence scoring**:
  hard identifiers (same email, phone, account ID) merge automatically; weaker evidence
  is scored and sorted into auto-merge / review / reject zones.
- **Review queue** for everything uncertain — a human (or a human-supervised agent)
  accepts or rejects; nothing ambiguous merges silently.
- **Merge / split provenance and vetoes that survive re-ingest** — every merge is
  logged and reversible, and a rejected pair stays rejected when the source is
  imported again.
- **Owner-asserted facts always win** — "Bobby = Roberta Diaz, my sister" is ground truth that
  no later import, heuristic, or model may overrule.
- **Relationship labels** — spouse, family, colleague, client — attached to canonical
  people rather than to whichever record happened to carry them.
- **Export back out** — vCard / CardDAV write-back, CSV, JSON, msgvault identity
  links, and an MCP `whois` / people tool so AI agents can ask "who is this?".

The design follows the owner's *Contact Deduplication & Entity Resolution Playbook*
(normalize → exact match → blocking → pairwise scoring → classification → clustering →
merge and survivorship → human review). The table under
[Playbook coverage](#playbook-coverage) maps its stages to what is implemented.

## Origin

Extracted from **`roz-people`**, the identity-resolution package of the Roselyn
monorepo, at source commit
`d99c4032ddef0b32e7a6ace6e8bda10f5f6115d2`.

What the extraction did:

- copied `roz-people` (source, tests, synthetic fixtures) as the `universal_contacts`
  package and renamed its imports;
- removed the dependency on Roselyn's shared `roz-schemas` package by vendoring only
  the used pieces into `universal_contacts.schemas` (about 4,900 lines kept of a
  26,000-line transitive closure);
- dropped Roselyn integration that cannot stand alone: the `roz.plugins` entry point,
  the `roz-dev` test dependency, the SQLCipher encrypted-store seam and key custody,
  the vault / Keychain secret stores, logfire telemetry, and the steward health ledger;
- kept the boundaries, because they are the generic API: the `PersonResolver`,
  `IdentitySink`, `HealthSink` and `LLMProvider` protocols, and the optional host-app
  hook the CLI accepts;
- dropped tests that read a private export of real contacts, and replaced a handful of
  real-looking names in test data with invented ones.

Behaviour was otherwise left alone on purpose — this commit is a lift, not a redesign.

## Current state

**Works today**

- `PeopleEngine`: ingest `IdentitySignal`s, resolve identifiers to canonical people,
  search (FTS5 with a `LIKE` fallback).
- Deterministic normalization: email (Gmail dot / plus-tag folding), phone (E.164 via
  `phonenumbers`), names (parsing, diacritics, nickname expansion), handles and URLs.
- Hard-identifier merges; name-based soft matching with name-frequency rarity weighting
  and Double Metaphone blocking; a scored review queue.
- Accept / reject with vetoes; split; full merge history; owner corrections with an
  audit log; "forget this person"; time-sliced identifier ownership (a phone number
  that changes hands).
- Entity-kind classification (person / organization / service), and a raw directory
  index so an address book can be stored as data without minting a person per card.
- Phone enrichment with a free, offline tier (geography, line type, message-signature
  and WhatsApp push-name heuristics).
- Optional LLM assistance through an injected protocol: disambiguation inside the
  uncertain score band, and candidate *suggestion* (off by default). The engine is
  fully deterministic with no LLM.
- One connector: Apple Contacts (macOS, via the `macos` extra).
- A CLI (`universal-contacts`) covering list / show / resolve / review / merge / split /
  history / quality reports.
- 677 passing tests, no network, no real data.

**Not built yet**

- Every connector except Apple Contacts: CardDAV, vCard, CSV / CRM, WhatsApp, iMessage,
  email, Slack, calendars, msgvault.
- Every exporter: vCard / CardDAV write-back, CSV, JSON, msgvault identity links.
- The MCP `whois` / people server.
- Relationship labels — in Roselyn these lived in a separate engine that was not
  extracted. Only family *candidates* from the macOS Me card exist here.
- A first-class "owner fact" API. Corrections and vetoes exist; a general
  "X is the same person as Y, and is my wife" assertion does not.
- A config file. Configuration is environment variables and constructor arguments.

**Still Roselyn-shaped**

- **Owner bootstrap scans the host by default.** `PeopleEngine.initialize()` reads
  local macOS identity signals (system account name, git config, SSH key comments, the
  Contacts Me card) to work out who the owner is, unless you inject your own readers.
  It only reads, and only writes to its own database — but a generic library should
  make this opt-in. `examples/quickstart.py` shows how to pass null readers.
- **No `set-owner` command.** In Roselyn the host app owned it; here owner
  confirmation is available only through `PeopleEngine.confirm_owner()`.
- **macOS permission messages name Roselyn**, and bundle attribution reads
  `ROZ_ATTRIBUTED_BUNDLE`. Some error `fix_commands` still name `roz …` commands that
  do not exist here.
- **Source priority tables are hard-coded** for Roselyn's sources
  (`_OWNER_SOURCE_PRIORITY` in `engine.py`).
- **Phone parsing defaults to the US region.**
- **Storage is plain SQLite.** Roselyn encrypted it with SQLCipher; that seam was
  removed. `connect_user_store()` is the single place to put encryption back.
- **Secrets are environment variables only** (`UNIVERSAL_CONTACTS_SECRET_<KEY>`).
- Vocabulary: "engine", "backplane", "steward", `RZI-…` / `E0…` rule references in
  comments, and schema concepts (table categories, completeness contracts, reader
  traces) that served Roselyn's cross-package gates.

## Architecture

```
src/universal_contacts/
├── engine.py               PeopleEngine — the public API: ingest, resolve, search,
│                           review, merge, split, correct, forget, owner identity
├── storage.py              SQLite schema and all SQL (persons, identifiers, merge log,
│                           vetoes, candidates, corrections, evidence ledger, directory)
├── resolution.py           per-signal resolution, candidate generation, deep-dive
│                           corroboration, LLM disambiguation in the uncertain band
├── scoring.py              soft-merge and name-only merge scores
├── merge.py                merge and split mechanics, provenance
├── normalization.py        identifier normalization (email, phone, handles, URLs)
├── name_normalization.py   name parsing, diacritics, nickname canonicalization
├── name_frequency.py       name rarity from US first-name / surname tables (data/)
├── name_utils.py           display-name cleaning, role-address detection
├── name_extraction.py      name candidates from free text ("Hi, I'm Dave")
├── name_batch.py           batched LLM name inference (candidate-only, reviewed)
├── classification.py       person / organization / service classification
├── enrichment.py           PhoneEnrichmentEngine — aggregate providers, cache forever
├── llm_suggestion.py       LLM-proposed merge candidates (off by default)
├── completeness_contracts.py  per-table data-contract declarations
├── cli.py                  the `universal-contacts` command
├── bootstrap/              owner ground truth: macOS signals, Me card, Family Sharing,
│                           permission probing
├── providers/
│   ├── apple_contacts.py   the one connector today
│   └── phone_enrichment/   local_heuristics, whatsapp_names (free, local);
│                           caller_name, reverse_lookup, serp, truecaller,
│                           twilio_lookup (paid, opt-in)
├── schemas/                vendored types and protocols — identity, evidence,
│                           protocols, errors, db, config, data_dir, secrets, …
└── testing/                factories and protocol mocks for tests
```

The boundaries that make this embeddable:

| Protocol (`schemas/protocols.py`) | Role |
|---|---|
| `IdentitySink` | Connectors push `IdentitySignal`s in. |
| `PersonResolver` | Anything else asks "who is this identifier?" |
| `LLMProvider` | Optional, injected. The engine never names a model or vendor. |
| `HealthSink` | Optional sink for data-quality issues (stuck candidates, owner conflicts). |
| `SecretStore` (`schemas/secrets.py`) | Credentials for paid enrichment, by name. |

### Playbook coverage

| Playbook stage | Here |
|---|---|
| Normalization (unicode, names, email, phone) | Implemented |
| Exact match on hard identifiers | Implemented |
| Nicknames and diminutives | English via `nicknames`; no Spanish or other languages |
| Phonetic matching | Double Metaphone, for blocking and as one capped feature |
| Fuzzy string similarity | `rapidfuzz` |
| Name-frequency weighting | US tables only |
| Blocking / candidate generation | Name-collision and phonetic passes; no multi-pass blocking |
| Three-zone classification | Implemented with fixed thresholds |
| LLM-assisted resolution | Injected, optional, never decides alone |
| Merge provenance, reversible merge log | Implemented |
| Human review queue | Implemented (CLI) |
| Survivorship rules per field | Partial (preferred name, owner corrections) |
| Address, employment, social-graph, face, embeddings, ML, graph clustering | Not implemented |

## Quickstart

Requires Python ≥ 3.12 and [uv](https://docs.astral.sh/uv/).

```bash
uv sync                               # add --extra macos for the Apple Contacts connector
uv run pytest -q                      # 677 passed, 6 skipped (opt-in tiers)
uv run python examples/quickstart.py  # in-memory, synthetic people, scans nothing
```

`examples/quickstart.py` ingests four signals from four sources, shows a
hard-identifier merge, a rare-name pair landing in the review queue, and a lookup.

### CLI

```bash
uv run universal-contacts --help
uv run universal-contacts health --json
uv run universal-contacts sync                    # Apple Contacts; macOS + the macos extra
uv run universal-contacts list --json
uv run universal-contacts show <email|phone|id-prefix>
uv run universal-contacts resolve <identifier>
uv run universal-contacts candidates              # the review queue
uv run universal-contacts accept <candidate-id>
uv run universal-contacts reject <candidate-id>   # records a veto
uv run universal-contacts split --help
uv run universal-contacts history <id>
uv run universal-contacts dupes
uv run universal-contacts quality
```

Data lives in `~/.universal_contacts/` (`db/people.db`, `logs/`), created owner-only.
Override the root with `UNIVERSAL_CONTACTS_HOME`, or a single database with `--db PATH`.

Any command that opens the database runs the owner bootstrap described under
[Current state](#current-state), which reads identity signals from this Mac.

### Test tiers

| Command | Runs |
|---|---|
| `uv run pytest -q` | unit and fixture tests — hermetic, no network |
| `… --llm` | tests that call a real LLM |
| `… --real-data` | tests that touch the real macOS Contacts authorization state |
| `… --real-api` | paid phone-lookup APIs; also needs credentials in the environment |

## Roadmap

1. **Make it generic.** Opt-in owner bootstrap; a `set-owner` command; configurable
   source priorities; remove Roselyn wording; a config file.
2. **Connectors.** vCard and CSV first (they unlock everything exportable), then
   CardDAV (Google, iCloud), WhatsApp, iMessage, email headers, Slack, calendars,
   msgvault. Each is an `IdentitySink` client with its own provenance.
3. **Owner facts.** A first-class, durable assertion layer — identity ("Bobby is
   Roberta Diaz"), relationship ("my sister"), and negative facts ("these two are different
   people") — that outranks every inferred signal and survives re-ingest.
4. **Export.** JSON and CSV, then vCard, then CardDAV write-back and msgvault identity
   links. Write-back needs per-field survivorship rules first.
5. **MCP server.** `whois`, search, and review-queue tools for AI agents.
6. **LLM-assisted adjudication.** An agent works the review queue through the injected
   provider, with its reasoning recorded and the owner able to overrule it.
7. **Locale.** Costa Rica and US phone defaults (configurable default region rather
   than a US constant); Spanish diminutives (`-ito`, `-ita`, `-cito`, `-cita`) and
   compound surnames; name-frequency data beyond the US.
8. **Multi-source fuzzy matching.** Multi-pass blocking, organization and social-handle
   signals, signal-independence weighting across sources, and cluster-level coherence
   checks instead of pairwise decisions only.

## Related projects

Stars, licenses and last-push dates from the GitHub API on 2026-12-06. Commercial products are marked **proprietary/paid**.

### 1. Entity resolution / record linkage

- [Splink](https://github.com/moj-analytical-services/splink) — Fellegi-Sunter probabilistic linkage on SQL backends (DuckDB, Spark); best fit for our scoring core. ★2.6k · MIT · Dec 2026
- [dedupe](https://github.com/dedupeio/dedupe) — Active-learning dedup and entity resolution in Python; model for a label-as-you-review queue. ★4.5k · MIT · Jul 2025
- [Zingg](https://github.com/zinggAI/zingg) — Spark-based ML entity resolution and MDM; heavyweight for a personal dataset, good on design ideas. ★1.3k · AGPL-3.0 · Dec 2026
- [recordlinkage](https://github.com/J535D165/recordlinkage) — Python Record Linkage Toolkit: modular indexing, comparison, classifiers; readable reference, low activity. ★1.1k · BSD-3-Clause · Feb 2024
- [py_entitymatching (Magellan)](https://github.com/anhaidgroup/py_entitymatching) — Academic end-to-end entity-matching pipeline with blocking debuggers; dormant. ★195 · BSD-3-Clause · May 2024
- [Ditto](https://github.com/megagonlabs/ditto) — Research code for transformer-based entity matching; precedent for LM adjudication of pairs. ★321 · Apache-2.0 · Apr 2024
- [MatchGPT](https://github.com/wbsg-uni-mannheim/MatchGPT) — Paper code and prompt examples for LLM entity matching. ★68 · no license · Oct 2024
- [pyJedAI](https://github.com/AI-team-UoA/pyJedAI) — Python successor to the Java JedAI toolkit; schema-agnostic blocking and matching. ★102 · Apache-2.0 · Mar 2026
- [fastLink](https://github.com/kosukeimai/fastLink) — R package for fast probabilistic linkage with missing data; methodological reference. ★296 · GPL (>= 3) · Feb 2026
- [OpenRefine](https://github.com/OpenRefine/OpenRefine) — Messy-data power tool; its clustering and reconciliation UX is a review-queue model. ★12.2k · BSD-3-Clause · Dec 2026
- [nomenklatura](https://github.com/opensanctions/nomenklatura) — OpenSanctions' toolkit for integrating multi-source entity streams; merge provenance. ★275 · MIT · Nov 2026
- [GoldenMatch](https://github.com/benseverndev-oss/goldenmatch) — Zero-config entity resolution producing golden records; newer, worth watching. ★141 · MIT · Dec 2026
- [Senzing](https://senzing.com) — **Proprietary/paid.** Commercial real-time entity resolution SDK. n/a
- [Tilores](https://tilores.io) — **Proprietary/paid.** Hosted real-time entity resolution API. n/a

### 2. Name / phone / email building blocks

- [libphonenumber](https://github.com/google/libphonenumber) — Google's canonical phone parsing, validation and formatting library. ★18.4k · Apache-2.0 · Dec 2026
- [python-phonenumbers](https://github.com/daviddrysdale/python-phonenumbers) — Python port of libphonenumber; our E.164 normalizer. ★3.8k · Apache-2.0 · Dec 2026
- [nameparser](https://github.com/derek73/python-nameparser) — Splits human names into title, given, middle, family, suffix, nickname. ★721 · LGPL-2.1+ · Dec 2026
- [probablepeople](https://github.com/datamade/probablepeople) — CRF parser for western names; separates people from companies. ★623 · MIT · May 2025
- [nicknames](https://github.com/carltonnorthern/nicknames) — US given names with nicknames and diminutives; English only. ★330 · Apache-2.0 · Oct 2026
- [hypocoristics](https://github.com/UnravelSports/hypocoristics) — Hypocoristic lists for English, Spanish and Portuguese; tiny and unlicensed. ★1 · no license · Jul 2022
- [RapidFuzz](https://github.com/rapidfuzz/RapidFuzz) — Fast fuzzy string metrics (Levenshtein, Jaro-Winkler, token ratios). ★4.2k · MIT · Dec 2026
- [jellyfish](https://github.com/jamesturk/jellyfish) — Approximate and phonetic matching (Soundex, Metaphone, NYSIIS, Jaro). ★2.2k · MIT · Oct 2026
- [abydos](https://github.com/chrislit/abydos) — Large catalogue of phonetic and distance algorithms incl. non-English; stale, copyleft. ★194 · GPL-3.0 · Nov 2022
- [name-dataset](https://github.com/philipperemy/name-dataset) — First/last name dataset with country and gender. ★1.0k · Apache-2.0 · Apr 2025
- [python-email-validator](https://github.com/JoshData/python-email-validator) — Email syntax validation and normalization. ★1.5k · Unlicense · Dec 2026

### 3. Contacts sync and formats

- [vdirsyncer](https://github.com/pimutils/vdirsyncer) — Syncs CardDAV/CalDAV to local vdir folders; simplest import and write-back transport. ★1.9k · BSD-style · Nov 2026
- [Radicale](https://github.com/Kozea/Radicale) — Small Python CardDAV/CalDAV server; ideal local test target for write-back. ★5.3k · GPL-3.0 · Dec 2026
- [Baïkal](https://github.com/sabre-io/Baikal) — Self-hosted contacts and calendar server on sabre/dav. ★3.4k · GPL-3.0 · Dec 2026
- [sabre/dav](https://github.com/sabre-io/dav) — PHP CardDAV/CalDAV/WebDAV framework behind Baïkal and Nextcloud. ★1.7k · BSD-3-Clause · Dec 2026
- [khard](https://github.com/lucc/khard) — Console vCard client over vdir; reference for field handling and merging. ★677 · GPL-3.0 · Nov 2026
- [vobject](https://github.com/py-vobject/vobject) — Maintained Python vCard/iCalendar parser and writer. ★58 · Apache-2.0 · Dec 2026
- [ez-vcard](https://github.com/mangstadt/ez-vcard) — Java vCard library; thorough reference for vCard 2.1/3.0/4.0 quirks. ★437 · n/a · Dec 2026
- [Nextcloud Contacts](https://github.com/nextcloud/contacts) — CardDAV web address book; common sync endpoint. ★649 · AGPL-3.0 · Dec 2026
- [contacts-cli](https://github.com/keith/contacts-cli) — Queries macOS Contacts from the command line. ★67 · MIT · Aug 2026
- [cardamum](https://github.com/pimalaya/cardamum) — Rust CLI for managing contacts (Pimalaya). ★51 · Apache-2.0 · Nov 2026
- [Google People API](https://developers.google.com/people) — Official API for Google contacts; free with quotas. n/a

### 4. Personal CRM / people knowledge

- [msgvault](https://github.com/kenn-io/msgvault) — Local-first archive of email, chat, calendars, contacts; identity links, CardDAV, MCP. Closest neighbour. ★2.2k · MIT · Dec 2026
- [Monica](https://github.com/monicahq/monica) — Best-known open-source personal CRM; manual entry, no cross-source resolution. ★25.9k · AGPL-3.0 · Dec 2026
- [Twenty](https://github.com/twentyhq/twenty) — Open-source Salesforce alternative; a CRM import/export target. ★61.9k · AGPL-3.0 + commercial files · Dec 2026
- [Meerkat CRM](https://github.com/meerkatcrm/meerkat-crm) — Self-hosted "CRM for the personal life". ★324 · MIT · Dec 2026
- [Bonds](https://github.com/naiba/bonds) — Go + React rewrite of Monica. ★175 · BSL 1.1 · Dec 2026
- [PingCRM](https://github.com/sneg55/pingcrm) — AI personal networking CRM syncing Gmail, Telegram, X, LinkedIn. ★136 · AGPL-3.0 · Dec 2026
- [harperreed/crm](https://github.com/harperreed/crm) — Personal CRM with MCP server, TUI and Google sync. ★29 · no license · Aug 2026
- [HPI](https://github.com/karlicoss/HPI) — Python access layer over personal data exports; similar ingestion philosophy. ★1.7k · MIT · Dec 2026
- [Dex](https://getdex.com), [Mesh (formerly Clay)](https://me.sh), [folk](https://www.folk.app), [ContactsPlus](https://www.contactsplus.com), [Cardhop](https://flexibits.com/cardhop) — **Proprietary/paid** personal CRMs and contact managers.

### 5. Message export / import tools

- [imessage-exporter](https://github.com/ReagentX/imessage-exporter) — Exports iMessage data from chat.db; source of handles. ★5.8k · GPL-3.0 · Dec 2026
- [WhatsApp-Chat-Exporter](https://github.com/KnugiHK/WhatsApp-Chat-Exporter) — Parses WhatsApp databases from Android and iOS backups. ★1.3k · MIT · Dec 2026
- [slackdump](https://github.com/rusq/slackdump) — Exports Slack messages, threads, files and users without admin rights. ★2.9k · AGPL-3.0 · Dec 2026
- [whatsmeow](https://github.com/tulir/whatsmeow) — Go library for the WhatsApp multidevice API. ★8.0k · MPL-2.0 · Dec 2026
- [mautrix-whatsapp](https://github.com/mautrix/whatsapp) / [mautrix-telegram](https://github.com/mautrix/telegram) / [mautrix-signal](https://github.com/mautrix/signal) — Matrix puppeting bridges with stable per-network identifiers. AGPL-3.0
- [Beeper bridge-manager](https://github.com/beeper/bridge-manager) — Runs self-hosted mautrix bridges. ★1.5k · Apache-2.0 · Dec 2026

### 6. MCP servers for contacts / people

- [iMCP](https://github.com/mattt/iMCP) — macOS app exposing Messages, Contacts, Reminders over MCP. ★2.1k · MIT · Dec 2026
- [apple-mcp](https://github.com/supermemoryai/apple-mcp) — Apple-native MCP tools incl. Contacts; archived. ★3.1k · MIT · Aug 2025
- [icloud-mcp](https://github.com/MrGo2/icloud-mcp) — MCP server for Apple Mail, Calendar, Contacts, Messages. ★97 · MIT · Dec 2026
- [Contactbook](https://github.com/RyanLisse/Contactbook) — macOS CLI plus MCP server for Apple Contacts. ★21 · no license · Jan 2026
- [google_workspace_mcp](https://github.com/taylorwilsdon/google_workspace_mcp) — Broad Google Workspace MCP. ★3.6k · MIT · Dec 2026
- [mcp-google-contacts-server](https://github.com/RayanZaki/mcp-google-contacts-server) — Google Contacts MCP server. ★33 · MIT · Oct 2025
- [twenty-crm-mcp-server](https://github.com/mhenry3164/twenty-crm-mcp-server) — Community MCP server for Twenty CRM. ★110 · MIT · Jul 2026
- [mcp-hubspot](https://github.com/baryhuang/mcp-hubspot) — Community MCP server for HubSpot CRM. ★129 · MIT · Nov 2025
- [whatsapp-mcp](https://github.com/lharries/whatsapp-mcp) — WhatsApp MCP server with contact and message search. ★7.0k · MIT · Jul 2025
- [mac_messages_mcp](https://github.com/carterlasalle/mac_messages_mcp) — MCP interface to the local iMessage database. ★346 · MIT · Dec 2026

### Takeaways

- **Reuse as dependencies:** `phonenumbers`, RapidFuzz, jellyfish, nameparser or probablepeople, vobject, and Splink on DuckDB for probabilistic scoring (permissive licenses except nameparser, LGPL).
- **Learn from, don't embed:** dedupe's active-learning loop and OpenRefine's cluster-and-review UX; nomenklatura for merge provenance; Ditto and MatchGPT for LLM adjudication prompts. Run GPL/AGPL tools (abydos, khard, Zingg, imessage-exporter, slackdump, mautrix) as external programs, never link them.
- **Integrate with:** vdirsyncer + Radicale for CardDAV round-trips and tests; imessage-exporter, WhatsApp-Chat-Exporter and slackdump as upstream extractors; msgvault as both a source and a peer.
- **Nickname data gap:** no maintained, licensed Spanish/multilingual diminutive table exists (Pepe/José, Paco/Francisco, Lupe/Guadalupe) — an original contribution.
- **The gap nobody fills:** ER libraries assume batch tabular data with no owner-asserted facts or merge/split history; personal CRMs rely on manual entry or closed auto-merge; contacts MCPs expose one unresolved address book. No open project combines cross-messaging-app identity resolution, an owner review queue with provenance, write-back to vCard/CardDAV, and an MCP surface.

## License

Proprietary — BearKing LLC (d/b/a Roselyn AI). All rights reserved; see
[LICENSE](LICENSE). This code was extracted from a proprietary codebase and inherits
its license. **Licensing for this project is to be decided by the owner**; no
open-source license has been chosen, and none is implied.
