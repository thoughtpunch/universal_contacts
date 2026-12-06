# AGENTS.md — guidance for coding agents

`universal_contacts` is an identity-resolution engine: it ingests identity signals
from many sources and resolves them into canonical people, with a review queue and
full merge provenance. It was extracted from Roselyn's `roz-people` package (source
commit `d99c4032ddef0b32e7a6ace6e8bda10f5f6115d2`). Read `README.md` first for the
mission, the honest current state, and the roadmap.

`CLAUDE.md` is a symlink to this file.

## Layout

```
src/universal_contacts/
  engine.py            PeopleEngine — the public API (IdentitySink + PersonResolver)
  storage.py           schema + all SQL; functions take a sqlite3.Connection
  resolution.py        per-signal resolution, candidate generation, LLM disambiguation
  scoring.py merge.py  scores; merge / split mechanics
  normalization.py name_*.py classification.py   deterministic normalization
  enrichment.py        phone enrichment aggregation + cache
  llm_suggestion.py name_batch.py   LLM-assisted, candidate-only surfaces
  cli.py               `universal-contacts` (click)
  bootstrap/           owner ground truth from the host OS
  providers/           apple_contacts.py; phone_enrichment/ (free + paid tiers)
  schemas/             vendored types, protocols, errors, db/config/secrets helpers
  testing/             factories + protocol mocks (tests only)
tests/                 flat test modules; fixtures/contacts/*.json are synthetic
examples/quickstart.py hermetic end-to-end example
```

## Commands

```bash
uv sync                    # --extra macos for the Apple Contacts connector
uv run pytest -q           # unit + fixture tiers; must stay green and hermetic
uv run pytest -q tests/test_scoring.py -k rare
uv run python examples/quickstart.py
uvx ruff check src tests --select F
```

Opt-in test tiers, all skipped by default (`tests/conftest.py`):
`--llm` (real LLM), `--real-data` (touches the real macOS Contacts authorization
state), `--real-api` (paid phone-lookup APIs; also needs credentials).

`tests/conftest.py` points `UNIVERSAL_CONTACTS_HOME` at a temp dir and stubs every
host-OS reader for every test. Keep it that way: no test may read the real address
book, the real home directory, or `~/.universal_contacts`.

## Invariants

These are the properties that make the engine trustworthy. A change that weakens one
needs an explicit decision from the owner, not a quiet edit.

1. **Normalization is deterministic and pure.** Same input, same normalized key —
   no clock, no network, no model. Storage keys and lookup keys go through the *same*
   function (`normalization.normalize`, `schemas.phone.normalize_phone_e164`,
   `storage.lookup_identifier`). A value that cannot be normalized is not coerced
   into a guessed key.
2. **Only hard identifiers merge automatically.** A shared email, phone, or account
   ID merges. Everything softer — similar names, nicknames, phonetic matches, model
   opinions — is scored and goes to the review queue (`merge_candidates`). Phonetic
   similarity is for candidate generation only and is capped below the auto-merge
   gate. An ambiguous hard-identifier match (two candidates) fails closed to no-match.
3. **Provenance is never destroyed.** Merges append to `merge_log`; splits are
   possible because the merged identifiers are snapshotted; corrections are an
   append-only audit log. Do not add a code path that rewrites or deletes history.
4. **Vetoes survive re-ingest.** A rejected pair (`merge_veto`, `veto_pairs`) and a
   split must not be re-merged when the same source is imported again. Any new
   merge path must check vetoes first.
5. **Owner facts win.** What the owner asserts — a correction, a confirmed owner
   identity, an entity-kind assertion, a rejection — outranks anything inferred from
   sources, heuristics, or a model, and is never overwritten by a later import. The
   owner is exactly one canonical person and is never split.
6. **No real personal data in the repo.** Not in source, comments, tests, fixtures,
   docs, or commit messages. Use `alice@example.com`, `*.example` domains, and
   `+1555…` numbers; invent rare names rather than borrowing real ones. Never
   hard-code a name, domain, or surname in classification logic — derive it from the
   owner's own data at runtime. Imports and exports of real records live outside the
   repo (`.gitignore` blocks `*.db` and friends as a backstop, not as permission).
7. **Paid and remote enrichment is opt-in and off by default.** See below.
8. **An LLM is optional and never decides alone.** It arrives only as an injected
   `LLMProvider`; the engine is fully functional and deterministic without one. A
   model may break ties inside the uncertain score band or *propose* candidates
   (`IdentityConfig.llm_candidate_suggestion_enabled`, default off); proposals go
   through the same corroboration and review as any other candidate. No module may
   import a model SDK or name a vendor or model.
9. **Time is injected.** Domain logic takes `now` as a parameter (the engine via its
   constructor); it does not call `datetime.now()`. Datetimes are timezone-aware;
   stored timestamps are UTC ISO-8601 (`schemas.timestamps.iso_utc`).

## Paid and remote enrichment providers

`providers/phone_enrichment/` contains two tiers.

- **Free, local, always safe:** `local_heuristics.py` (offline geography and line
  type, message-signature heuristics) and `whatsapp_names.py` (reads a local
  WhatsApp database whose path the caller supplies).
- **Paid, remote, opt-in:** `caller_name.py` (Telnyx / Twilio CNAM),
  `reverse_lookup.py` (Whitepages), `serp.py` (SerpAPI), `truecaller.py`,
  `twilio_lookup.py`. Each sends a phone number to a third party and may cost money.

How they stay off:

- Nothing in the package constructs one. `cli.py`'s `re-enrich` uses only
  `LocalHeuristicsProvider`; the sync registry (`providers/__init__.py`) holds only
  Apple Contacts. `tests/test_paid_providers_opt_in.py` fails if any module outside
  the provider package references a paid provider.
- A caller must construct the provider and inject a `SecretStore` that holds its
  credential. With the key absent the provider returns nothing and makes no request.
  `TruecallerProvider` additionally requires an explicit consent flag.
- The built-in `SecretStore` reads only `UNIVERSAL_CONTACTS_SECRET_<KEY>` environment
  variables. Do not add config-file or plaintext credential loading.

Do not add a default, a config flag that defaults on, or a convenience factory that
wires these in. Sending a contact's phone number to a vendor is the owner's decision
each time it is enabled.

## Conventions carried over from Roselyn

- **Typed errors.** Raise a subclass of `UniversalContactsError`
  (`schemas/errors.py`, `errors.py`) — never bare `Exception`, `ValueError`, or
  `RuntimeError` in domain code. Give `details={"step": …, "user_action": …}` so the
  failure says what to do next.
- **Fail fast, never swallow.** No `except Exception: pass`, no silent fallback that
  hides a broken read. A legitimately optional source returns an explicit empty
  result; an unexpected failure propagates.
- **Protocols at boundaries.** Connectors and consumers depend on
  `schemas/protocols.py`, not on `PeopleEngine`. Pydantic models cross boundaries;
  serialize with `model_dump(mode="json")`.
- **No `print()` in library code.** Use `logging.getLogger("universal_contacts.…")`;
  log counts and identifiers' *types*, not names, emails, or phone numbers. The CLI
  writes results with `click.echo` and logs to a file so `--json` output stays clean.
- **Mocks only at system boundaries** (HTTP, macOS APIs, the filesystem). Test
  scoring, resolution, and merging against real-shaped synthetic data. When a class
  has an availability guard, test the available branch too.
- **Every behaviour change gets a test**, and resolution changes get a determinism
  test (same input twice, identical output).
- **Schema changes are additive and idempotent.** New columns go through
  `BaseDB.add_column_if_missing`; every table is declared in
  `PeopleDB.TABLE_CATEGORIES` (`tests/test_timestamp_contract.py` enforces it).
  Existing databases must keep opening.
- **Runtime type checking is on.** `universal_contacts/__init__.py` installs beartype
  import hooks for the engine modules (not `schemas/` or `testing/`); annotations are
  enforced at call time, so keep them truthful.
- Python ≥ 3.12, 100-column lines, `from __future__ import annotations`.

Conventions that did **not** carry over: the OpenSpec workflow, the `roz dev check`
gates, `RZI-…` and `E0…` rule numbers (they survive only as comments), encrypted
stores, and vault-only secrets.

## First refactors (noticed during extraction)

Roughly in the order they unblock other work.

1. **Make the owner bootstrap opt-in.** `PeopleEngine.initialize()` defaults to
   `MacOSSignalReader` / `FamilySharingReader` / `ContactsMeProactiveReader`, so
   merely opening a database scans the host for identity signals and writes owner
   rows. Default to null readers; let the CLI or host app opt in. The CLI has no way
   to disable it today.
2. **Add `set-owner` / `whoami` to the CLI.** Roselyn's host app owned them; error
   messages still point at `roz onboard` and `roz people set-owner`.
3. **Purge Roselyn wording that users see.** macOS permission remediation strings
   name Roselyn; `permission_probe.py` reads `ROZ_ATTRIBUTED_BUNDLE`; several
   `fix_commands` name `roz …` commands; `DecisionItem.source_engine` is
   `"roz-people"`. About 100 `roz` / `Roselyn` mentions remain in `src/`, mostly
   comments and rule references.
4. **Make source knowledge data, not code.** `_OWNER_SOURCE_PRIORITY`, the name-source
   priority table in `enrichment.py`, and the `IdentifierType` enum all enumerate
   Roselyn's sources. New connectors should not need engine edits.
5. **Configurable phone region.** `normalize_phone_e164` defaults to `"US"` and
   callers rarely pass a region. Thread a default region (and per-source hints)
   through config; Costa Rica and the US are the first two targets.
6. **Split the big modules.** `storage.py` (~4,900 lines), `engine.py` (~3,200),
   `cli.py` (~1,900) and `resolution.py` (~1,600) each mix several concerns
   (owner identity, directory, enrichment cache, projections, review).
7. **Slim `schemas/`.** It still carries Roselyn platform concepts the engine barely
   uses: table categories and completeness contracts, `ReaderTrace`, the provider
   manifest and access-tier model (`providers.py`), `decisions.py`, `permissions.py`,
   `work_ledger.py`, `source_config.py`. Keep the identity types and protocols;
   fold or drop the rest. Class names `BaseDB`, `BaseEngine`, `Config` are
   placeholders from a mechanical rename.
8. **Restore two things the extraction removed, behind seams that already exist:**
   at-rest encryption at `schemas.db.connect_user_store()`, and a keychain-backed
   `SecretStore`. Structured (JSON) logging and tracing can return behind
   `schemas/observability.py`.
9. **A persistent `HealthSink`.** The steward ledger was not vendored; only
   `NullHealthSink` and an in-memory test double exist, so stuck-candidate and
   owner-conflict reports go nowhere by default.
10. **Migrate off `nameparser.HumanName`.** `nameparser` 3.x removed it; the
    dependency is pinned `<3` and the deprecation warning is filtered in pytest.
11. **A general ingest format.** `IdentitySignal` is the right core, but there is no
    file-level import (vCard, CSV, JSON lines) and no export of any kind. Do these
    before adding live connectors.
12. **Owner-fact layer.** Corrections, vetoes, and entity-kind assertions are three
    separate mechanisms. Unify them into one durable assertion store that can also
    carry identity facts ("these are the same person") and relationship labels.
13. **Locale.** Nickname expansion is English-only and name-frequency tables are
    US-only; rare-name logic therefore treats most non-US names as rare.

## Working alongside other agents

Other coding agents may be working in this repository at the same time. Follow the
owner's agent-mail instructions: register, check your inbox, reserve files before
editing, and re-read a file before you change it.
