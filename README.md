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
- **Owner-asserted facts always win** — "Kei = Keilaina, my wife" is ground truth that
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
3. **Owner facts.** A first-class, durable assertion layer — identity ("Kei is
   Keilaina"), relationship ("my wife"), and negative facts ("these two are different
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

<!-- RELATED_PROJECTS -->

## License

Proprietary — BearKing LLC (d/b/a Roselyn AI). All rights reserved; see
[LICENSE](LICENSE). This code was extracted from a proprietary codebase and inherits
its license. **Licensing for this project is to be decided by the owner**; no
open-source license has been chosen, and none is implied.
