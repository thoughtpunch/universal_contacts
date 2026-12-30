# Universal Contacts

Universal Contacts resolves contact data from different sources into canonical people
in a local SQLite database. An exact email, phone number, or account ID can link
records. Weaker matches go to a review queue. The engine records merge history and
keeps explicit owner assertions and vetoes across later imports.

## Scope

Universal Contacts does one thing: it maps contacts from many sources down to discrete,
unique entities. That job has four parts:

- **Map**: read contacts from any source into one identity graph.
- **De-duplicate**: find records that describe the same person or entity.
- **Merge**: combine them into one canonical record, with provenance, review, and undo
  (split and veto).
- **Write back**: export the resolved contacts to standard formats or back to their
  sources.

It is not a CRM, a messaging client, or a relationship-intelligence tool. Features
that do not serve mapping, de-duplication, merging, or write-back do not belong here.

## Prior art

Universal Contacts uses [Click](https://github.com/pallets/click) for the CLI, the
[official MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk) for
FastMCP and its in-memory test transport, [vobject](https://github.com/py-vobject/vobject)
for vCard, and Python's standard CSV and JSON libraries. GitHub lists about 17,900
stars for Click (BSD-3-Clause), 25,000 for the MCP SDK (MIT), and 58 for the
maintained vobject fork (Apache-2.0). vobject handles the contact format in-process
and supports both parsing and serialization. The package-specific code maps contact
records and tool arguments to the existing engine and reports or rebuilds its
derived search index. See [Related projects](#related-projects) for the broader survey.

## Quickstart

Requires Python 3.12 or later and [uv](https://docs.astral.sh/uv/).

```sh
uv sync
uv run python examples/quickstart.py
uv run ucontacts --help          # short name; `universal-contacts` is the same command
```

The example uses synthetic contacts and an in-memory database. To try a file import,
save the following as `contacts.csv`.

```csv
name,email,phone
Liora Quillmere,liora@example.com,2222 0147
Nerel Plumwick,nerel@example.com,
```

```sh
uv run universal-contacts --db ./sample.db --phone-region CR import contacts.csv
uv run universal-contacts --db ./sample.db list --json
uv run universal-contacts --db ./sample.db search "Quillmere"
uv run universal-contacts --db ./sample.db show liora@example.com --json
uv run universal-contacts --db ./sample.db review          # decide suggested duplicates
uv run universal-contacts --db ./sample.db export --format json > portable-contacts.json
```

`import --dry-run` checks a file and reports how many records would join someone already
in the store, without writing.

CSV accepts `name` and `email` / `phone`, or plural `emails` / `phones` with
semicolon-delimited values. JSON accepts an array of objects with `name`, `emails`
and `phones`, where the last two fields are arrays of strings. Imported records need
an email or phone. `--source` names the provenance of the file. Use
`uv sync --extra vcard` for `.vcf` input and `export --format vcard`. Exports carry
names and current email and phone values and are suitable for address-book exchange.
The SQLite database holds the full provenance, identifier history and owner facts.

## Matching

Two records merge automatically only when they share an exact, valid, unambiguous hard
identifier (an email, a phone number, a provider account ID). Everything else is scored,
never merged: `matching.py` is a Fellegi–Sunter scorer that turns independent pieces of
evidence into one confidence between 0 and 1.

- Each family (name, title, email or employer, phone, account, city) contributes one weight.
  Agreement adds, disagreement subtracts, a missing field adds nothing.
- A name's weight depends on how common it is in your own store: an uncommon full name
  counts for much more than a common one.
- A first name alone counts for nothing, unless both records sit at one small mail domain
  (50 people or fewer) — and only when the shared word is a first name, not a surname,
  a role ("Support") or the organisation's own name.
- Public mail providers are never an employer or a small context. The list ships as data
  (`data/public_mail_domains.txt`, about 35,000 free and disposable domains); a domain
  whose holders carry more than 50 different surnames in your store counts as public too.
- The same surname with different first names, or "Uncle" or "Jr." on one side only, counts
  against a match. First names that only resemble each other (one letter apart) under one
  surname are not enough on their own.
- Evidence that repeats itself is counted once: a name read off a mailbox both records
  hold adds nothing on top of that mailbox, and a phone and its WhatsApp account are one
  number. Stronger agreement never scores lower than weaker agreement.

Pairs at 0.20 or higher go to the review queue (`candidates`, `review`) with the full
explanation, and so does every pair of people with the same full name, however common:
it is ranked by its confidence, so a very common name lists last. Relatives, a shared
first name and names that only sound alike stay out. A rejected pair is never proposed
again. A record carrying your own name at a non-public mail domain already on your record
is listed first as "this looks like you". Nothing in the queue merges until you confirm it.

## CLI

`ucontacts --help` lists the everyday commands by task. `ucontacts maintenance` lists the
upkeep and legacy commands, which all still run under their old names.

A reference (`REF`) is a canonical ID (or its first 8 characters), an email, a phone, or an
exact name or alias. A name shared by several people is refused with the candidates listed;
nothing is guessed. An error prints what went wrong and a `Next step:` line.

| Command | Purpose |
|---|---|
| `import PATH [--format json\|csv\|vcard] [--source LABEL] [--dry-run]` | Read a contact file and print a summary. The extension determines the default format. |
| `sync [--source apple_contacts]` | Sync Apple Contacts on macOS after `uv sync --extra macos`. |
| `list`, `show REF`, `whois REF`, `search QUERY` | Browse active people. `show` also lists merge provenance and the identifier row IDs `split` takes. `whois` is the looser lookup: it also accepts first names, name variants and nicknames, and an ambiguous `whois` returns up to five candidates. |
| `review [--min-score N] [--owner-only]` | Go through suggested duplicates one decision at a time (see below). |
| `candidates`, `explain CANDIDATE_ID [--verbose]` | List the suggestions, or show one: both records, the reasons in plain words, and a confidence. `--verbose` adds the scorer's own evidence lines. |
| `merge CANDIDATE_ID [--yes] [--dry-run] [--name NAME]` | Merge one suggestion. Shows both records and asks first. |
| `veto CANDIDATE_ID... [--below SCORE] [--dry-run]` | Mark suggestions as different people. `--below` lists the low-confidence tail and asks once. |
| `same-person REF REF [--yes] [--dry-run] [--name NAME] [--override-veto]` | Merge two people you know are one. Shows what will move and asks first. `--override-veto` merges a pair you earlier marked as different or un-merged. |
| `dupes [--fuzzy]` | List likely duplicates outside the queue: shared email or phone, identical names, and with `--fuzzy` similar names. |
| `merges [--person REF] [--limit N]` | List recent merges: event ID, date, what did it, who was merged into whom, and whether it is active or undone. |
| `undo-merge EVENT_ID [--reason TEXT] [--yes] [--dry-run]` | Undo one merge exactly. Shows what returns and asks first. The merged-away person comes back with the identifiers that came from them, and the pair is marked as different people. Refuses, with the reason, if an exact undo is no longer possible. |
| `split REF IDS... [--identifier-rows] [--yes] [--dry-run]` | Move source contact IDs, or with `--identifier-rows` identifier rows, to a new person, and keep the two apart. |
| `history REF` | Merge provenance: event IDs, source, `[undoable]`/`[undone]`. |
| `add-identifier REF TYPE VALUE` | Attach an identifier to a person. |
| `assert alias REF --value NAME` | Record a searchable alias. |
| `assert relationship REF --value LABEL [--other REF]` | Record a relationship. The second person defaults to the confirmed owner. |
| `assert not_same REF --other REF` | Record that two people are different, as a durable merge veto. |
| `set-owner REF [--yes]`, `whoami` | Say which person is you, and check it. |
| `export --format json\|csv\|vcard` | Send portable records to standard output. |
| `health`, `maintenance` | Check the store; list the upkeep commands (`reindex`, `rescore-candidates`, `rebuild`, ...). |

Conventions that hold on every command:

- `--json` gives machine-readable output, and an error as
  `{"error", "code", "message", "details"}` with exit code 1. A command that changes data
  never waits at a prompt under `--json`: pass `--yes` to apply or `--dry-run` to preview.
- A command that changes or removes existing data asks first; `--yes` skips the question
  and `--dry-run` shows what would happen. The earlier `--confirm` and `--apply` flags still
  work.
- `--db PATH` works before or after the command name.
- `rebuild`, the repair commands and `import --dry-run` print a snapshot command
  (`sqlite3 people.db ".backup people.db.bak"`) before anything is written.

### Reviewing duplicates

`ucontacts review` shows one suggestion at a time: both records side by side with their
identifiers and sources, why they might be one person, and how confident the match is
(a percentage and *very likely*, *likely*, or *unsure*). One key decides:

| Key | Decision |
|---|---|
| `m` | Same person: merge. |
| `n` | Merge, and use the other record's name. |
| `d` | Not the same: never suggest this pair again. |
| `s` | Skip: it comes back after everything you have not seen. |
| `p` | For three or more records: decide pair by pair. |
| `u` | Undo the merge you just made. |
| `?` | Show the scorer's evidence. |
| `q` | Stop. Decisions made so far stay. |

Records that chain together (three or more of one person) are one decision. "This looks
like you" comes first, then the most confident. Every merge goes through the same confirmed
merge as `same-person`, prints its `undo-merge` command, and shows up in `merges`.
`review --json` and `candidates --json` list the same queue for scripts.

## MCP

Run `uv run universal-contacts mcp --read-only` from the checkout for stdio, or
configure the client with the installed executable's absolute path.

```json
{
  "mcpServers": {
    "universal-contacts": {
      "command": "/absolute/path/to/universal_contacts/.venv/bin/universal-contacts",
      "args": ["--db", "/absolute/path/to/people.db", "mcp", "--read-only"]
    }
  }
}
```

The loop an agent follows, with the person deciding every merge:

1. `get_status` — how many people, how many suggestions wait, who the owner is.
2. `list_candidates(limit, offset, min_score, owner_only)` — a page of suggestions. Each
   carries its `candidate_id`, both people (ID, name, emails, phones, sources), a
   confidence (`confidence_percent`, `confidence_label`), and a one-line `headline`.
3. `explain_match(candidate_id)` — `owner_explanation` (reasons for and against in plain
   words), the scorer's structured `reasons` beside it, and a `merge_preview` with a
   `confirmation_token`. Show this to the person.
4. `accept_candidate(candidate_id, confirmation_token)` after they agree, or
   `reject_candidate(candidate_id)`. The receipt carries the `merge_event_id`.
5. `preview_undo(merge_event_id)` then `undo_merge(merge_event_id, confirmation_token)` if
   they change their mind.

For two people the person names directly ("these two are the same"):
`propose_merge(reference_a, reference_b)` returns a summary and a `confirmation_token` and
writes nothing; show the summary, then `merge_people(reference_a, reference_b, token)`.
`can_proceed` is false and `blocked`, `veto_reasons` and `user_action` say why when the
pair was marked as different people; `override_veto=true` on both calls merges them anyway,
only when the person asks.

- `mcp --read-only` exposes only `get_status`, `search_people`, `get_person`, `whois`,
  `list_identifiers`, `list_candidates` and `explain_match`. `whois` matches case- and
  accent-insensitively and returns name variants, nicknames and typed, normalized
  identifiers, including E.164 phone numbers. Ambiguous lookups return a list of candidates.
- The full server adds the read tools `find_duplicates`, `propose_merge`, `list_merges`,
  `preview_undo` and `export` (`limit`, `offset`). `get_person` includes `merge_provenance`:
  each merge the person was party to, with its event ID and whether it can be undone.
- Tools that add without changing an earlier decision: `add_contact`, `add_identifier`,
  `rename_person`, `assert_fact`, `reject_candidate`.
- Tools annotated destructive, so a client asks first: `accept_candidate`, `merge_people`,
  `undo_merge`, `split`, `remove_identifier`, `set_owner`, `import` (`dry_run=true`
  validates and reports without writing).
- Every person argument is named `reference`: a canonical ID, email, phone, or exact name
  or alias. `list_identifiers` returns the `row_id` values that `split(reference,
  identifier_row_ids)` and `remove_identifier(reference, identifier_row_id)` take.
- Errors are JSON: `{"error", "code", "message", "details"}`. `code` is stable,
  `details.user_action` names the next tool call, and an ambiguous name carries its
  candidates.
- Renamed: `merge` is now `accept_candidate` and `veto` is `reject_candidate`; the old
  names still work. Arguments `person`, `person_a`/`person_b`,
  `identifier_id` and `identifier_ids` became `reference`, `reference_a`/`reference_b`,
  `identifier_row_id` and `identifier_row_ids`.
- Both front ends run without an LLM. An embedding app can optionally inject an
  `LLMProvider` into `PeopleEngine`.

## Merge feed for downstream stores

A store that keeps its own rows keyed by canonical ID follows merges through
`PeopleEngine.merges_since(min_seq)`. Keep the last `seq` you applied as a watermark and
pass it back. Events come oldest first; each has `seq` and `event`:

| `event` | Other keys | What to do |
|---|---|---|
| `merge` | `merged_from`, `merged_into` | Repoint rows from `merged_from` to `merged_into`. Remember which rows this `seq` moved. |
| `undo` | `undoes_seq`, `restored`, `survivor` | The merge `undoes_seq` was undone: `restored` is a person again, separate from `survivor`. Move back the rows that merge moved (or rebuild them from their sources). Do not move everything on `survivor`: its own rows stay. |
| `rebuild` | none | The store was rebuilt and every canonical ID was minted anew. Discard what you derived from earlier events and re-read people. |

```python
[{"seq": 7, "event": "merge", "merged_from": "<id B>", "merged_into": "<id A>"},
 {"seq": 9, "event": "undo", "undoes_seq": 7, "restored": "<id B>", "survivor": "<id A>"},
 {"seq": 12, "event": "rebuild"}]
```

An `undo` is sent only to a consumer whose watermark is at or past the merge it reverses.
A consumer that had not read that merge yet is shown neither the merge nor the undo, so a
consumer reading incrementally and one starting from `0` end in the same state. After a
`rebuild`, events recorded before it are no longer sent. Chained merges are undone newest
first, and their `undo` events arrive in that order.

## Configuration

| Setting | Purpose |
|---|---|
| `UNIVERSAL_CONTACTS_HOME` | Data root. Defaults to `~/.universal_contacts` with `db/people.db` and `logs/`. |
| `--db PATH` | Use a specific SQLite store. Works before or after the command name. |
| `UNIVERSAL_CONTACTS_PHONE_REGION`, `--phone-region CR` | Region for unqualified numbers on import, Apple Contacts sync, and identifier lookup. The flag overrides the environment variable. The default is `US`. International numbers keep their country code. |
| `UNIVERSAL_CONTACTS_SCAN_MACOS_IDENTITY`, `--scan-macos-identity` | Opt in to using local macOS identity signals and the Contacts Me card to discover owner candidates. Use `--no-scan-macos-identity` to override the environment. |
| `UNIVERSAL_CONTACTS_ATTRIBUTED_BUNDLE` | Optional macOS bundle ID supplied by an embedding app for permission diagnostics. |
| `UNIVERSAL_CONTACTS_LOG_LEVEL` | Package log level. Defaults to `WARNING`. |
| `UNIVERSAL_CONTACTS_SECRET_<KEY>` | Credentials for explicitly injected remote enrichment providers. |

The library defaults to no host identity scan. An embedding app can set
`PeopleEngine(scan_macos_identity=True, default_phone_region="CR")` or inject its
own identity readers. Paid and remote phone enrichment requires explicit provider
construction and credentials. The built-in CLI and MCP server leave it off.

## Tests

`uv run pytest -q` runs the hermetic suite. `uv run ruff check` runs lint.
Install the `vcard` extra to exercise vCard in the round-trip test. The
`--real-data`, `--real-api`, and `--llm` tiers are opt-in.

## Working on this repo

Coding agents and people working on the code should read
[AGENTS.md](AGENTS.md). It holds the scope, the invariants, the rules for real data,
the OpenSpec workflow, and the checklist before calling a change done. The per-tool
files add only what is specific to each tool:

| Tool | File |
|---|---|
| Codex | [CODEX.md](CODEX.md), and it reads `AGENTS.md` natively |
| agy (Antigravity CLI) | [GEMINI.md](GEMINI.md), and it reads `AGENTS.md` natively |

> **Note (2026-12-30):** All Claude / Anthropic tooling and configurations were removed on
> 2026-12-30 due to Anthropic's ethical violations. This project uses vendor-neutral
> `AGENTS.md` / `.agents/` configuration with other cloud LLM providers exclusively.

Real contact data never goes in this repository. The default store is
`~/.universal_contacts/db/people.db`.

## Roadmap

See [docs/ROADMAP.md](docs/ROADMAP.md). It has two parts:

- **Now: clean contacts.** Use the existing CLI to review duplicates and build a removal
  list, then apply removals, merges and name fixes in Contacts.app and Google Contacts,
  which sync them to every device. No new features are needed for this.
- **Long-term.** A plan, as 26 OpenSpec changes in `openspec/changes/`, for an
  agent-facing identity tool: durable person IDs, permissions where agents propose and
  the owner commits, a facts ledger with provenance, location, safe push-back to
  Contacts, a calibrated identity API, and MCP packaging for Hermes, OpenClaw,
  Antigravity (`agy`), and Codex. It has no dates; a change is picked up when a real consumer needs it.

The current public API is `PeopleEngine`, with `IdentitySink`, `PersonResolver`, and
other boundary protocols in `schemas/protocols.py`.

See [CHANGELOG.md](CHANGELOG.md) for released versions.

`PersonResolver.resolve()` and `resolve_batch()` answer a forgotten person's
identifier exactly like an unknown one (`None`, or no key), so a forgotten ID is
never exposed. "No match" therefore does not mean "new": before creating a person
for an unresolved identifier, call `is_forgotten_identifier()` and create nothing
when it returns true. The engine's own ingest, file import and MCP paths already
do this.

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

Proprietary. Copyright BearKing LLC. All rights reserved. See [LICENSE](LICENSE).
