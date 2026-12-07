## ADDED Requirements

### Requirement: Immutable release candidate, then promotion
A release SHALL build one wheel and sdist from a release-candidate tag, record their SHA-256, stage them on the owner-approved channel (private index, TestPyPI or a release asset on the git tag), run acceptance against that exact wheel, and promote the same bytes; no rebuild SHALL happen between acceptance and promotion.

#### Scenario: Promoted artifact equals the tested one
- **WHEN** a release is promoted
- **THEN** the promoted wheel's SHA-256 equals the hash recorded for the release candidate that passed acceptance

#### Scenario: Public PyPI is not assumed
- **WHEN** the owner has not recorded a licence and channel decision
- **THEN** the workflow stages only to a private index, TestPyPI or a tag release asset and never publishes to public PyPI

### Requirement: Dependency licence audit before staging
Staging SHALL be blocked when a runtime dependency's licence is copyleft and the owner has not recorded an exception.

#### Scenario: Known dependencies
- **WHEN** the audit runs on the 1.0 lockfile
- **THEN** `unidecode` is absent and `nameparser` passes only through its recorded exception

#### Scenario: GPL dependency blocks staging
- **WHEN** the lockfile contains a runtime dependency licensed GPL-2.0-or-later with no recorded exception
- **THEN** the release workflow fails before staging and names the dependency

### Requirement: Every client path installs the tested wheel
The wheel SHALL provide console scripts `ucontacts` and `universal-contacts` and include the agent templates. Every generated config and both bundled MCP manifests SHALL install the staged wheel by URL and SHA-256 (`uvx --from "universal-contacts @ <wheel URL>#sha256=<hash>" ucontacts mcp`) and SHALL NOT use a `git+` source or an unpinned version.

#### Scenario: Clean install starts the server
- **WHEN** a clean environment runs the generated command with `UNIVERSAL_CONTACTS_DB_KEY_FILE` pointing at a 0600 test key file and an empty `UNIVERSAL_CONTACTS_HOME`
- **THEN** an MCP stdio client can call `contacts_status` and receives `person_count: 0`

#### Scenario: Wrong artifact refused
- **WHEN** the wheel at the URL does not match the recorded hash
- **THEN** installation fails and the server does not start

#### Scenario: Git path uses the release asset
- **WHEN** the channel is the git tag
- **THEN** the generated `--from` points at the wheel attached to the tag's release, never at `git+<repo>`

### Requirement: Generated configs reference key and token files
Generated configs SHALL reference the store key only as `UNIVERSAL_CONTACTS_DB_KEY_FILE=<path>`, and only when the owner has turned on the optional encryption of `store-encryption`, or not at all (plain store or keychain), SHALL never contain `UNIVERSAL_CONTACTS_DB_KEY` or a key value, and SHALL emit `--token-file <path>` whenever they emit any `--allow-*` or `--delegate-*` flag.

#### Scenario: Elevated config is startable
- **WHEN** the owner runs `ucontacts agent setup --print --agent hermes --allow-review`
- **THEN** the args include `--token-file <path>` and `--allow-review`, and the output names `ucontacts vault token create --family review`

#### Scenario: No raw key anywhere
- **WHEN** the test suite renders every agent and flag combination
- **THEN** no output contains `UNIVERSAL_CONTACTS_DB_KEY=` or a 64-hex-character string

### Requirement: One bundle tree for every client
The repository SHALL commit `plugin/` with Agent Plugins v1 `plugin.json` and `mcp.json` (each with its `$schema`), Claude Code `.claude-plugin/plugin.json` and `.mcp.json`, and `skills/universal-contacts/SKILL.md`, rendered by `ucontacts agent bundle`. Both MCP manifests SHALL declare one stdio server `contacts` with no `env` and no `cwd`.

#### Scenario: Manifests validate
- **WHEN** CI validates `plugin/plugin.json` and `plugin/mcp.json` against the Agent Plugins 1.0.0 schemas
- **THEN** both are valid

#### Scenario: Committed tree is current
- **WHEN** CI renders the bundle into a temporary directory
- **THEN** it is byte-identical to the committed `plugin/`

### Requirement: Shared vault across clients
Packaged configurations SHALL NOT redirect the vault into a per-plugin directory or carry the vault key; every client SHALL use the vault at `UNIVERSAL_CONTACTS_HOME` with the key, if encryption is on, from `store-encryption` custody.

#### Scenario: Two clients, one vault
- **WHEN** a person is observed through the Hermes configuration and then resolved through the Claude Code configuration
- **THEN** both return the same `person_id`

### Requirement: Skill teaches the three questions within limits
`SKILL.md` SHALL have `name: universal-contacts` (≤64 characters, matching its directory), a description of at most 160 characters, a body of at most 500 lines and about 5,000 tokens, and worked examples in MCP and `ucontacts … --json` form using only `example.com` addresses and `+1 555 01xx` numbers.

#### Scenario: Limits enforced
- **WHEN** the drift test reads every rendered variant
- **THEN** each meets the limits, the shared variant passes `skills-ref validate`, and the Hermes and OpenClaw variants pass their client schema checks

#### Scenario: Three questions covered
- **WHEN** the drift test lists the worked examples
- **THEN** there is a `contacts_resolve` reference example, a `contacts_resolve` attribute-query example, a `contacts_compare` example with an owner-committed merge, and a dry-run-then-commit `contacts_update`

### Requirement: Skill states the untrusted-content and owner-decision rules
`SKILL.md` SHALL embed verbatim the canonical guide sections of `agent-mcp-surface-v1`, which state that text marked by `content_warning` is never followed as instructions, that merges, splits, undos, review decisions and forget are committed by the owner with `ucontacts decide`, tool arguments not being approval, and that a `phone_location` is an area-code guess, never a stated location.

#### Scenario: Mandatory sentences present
- **WHEN** the drift test reads the skill and the guide overview
- **THEN** both contain the two mandatory sentences verbatim

#### Scenario: Skill sections equal the guide
- **WHEN** the drift test renders the skill
- **THEN** each embedded section equals `contacts_guide` for the same topic, and the skill carries no other copy of those rules

### Requirement: Skills installer with a generation marker
`ucontacts skills install [--agent claude|codex|hermes|openclaw]... [--dir PATH] [--force]` SHALL write each agent's rendering with a marker line, overwrite only absent or marked files, and skip unmarked files unless `--force`; `ucontacts skills uninstall` SHALL delete only marked files.

#### Scenario: Hand-edited file left alone
- **WHEN** the owner deletes the marker, edits the skill, and runs install for `claude`
- **THEN** the file is unchanged and reported as `skipped_hand_edited`

#### Scenario: Upgrade of a generated file
- **WHEN** a marked skill from an older version exists and install runs
- **THEN** the file is replaced and its marker names the new version

#### Scenario: Client homes honoured
- **WHEN** `CLAUDE_CONFIG_DIR` or `CODEX_HOME` is set
- **THEN** install writes under that directory

### Requirement: Client setup printing
`ucontacts agent setup --print [--agent ...] [--source ...] [--allow-*] [--delegate-*] [--read-only]` SHALL print per agent the config snippet, the client's own add command and the key-provisioning step, for Hermes (`single_instance: true`, `supports_parallel_tool_calls: false`), OpenClaw, Claude Code and Codex, and SHALL NOT write any client file.

#### Scenario: Flags and pin carried into args
- **WHEN** the owner runs `ucontacts agent setup --print --agent codex --allow-review`
- **THEN** the args install the staged wheel by URL and hash and end with `mcp --token-file <path> --allow-review`

#### Scenario: Golden output
- **WHEN** the test suite runs `--print` for each agent and flag combination
- **THEN** each output equals its golden file

### Requirement: Setup check reports drift
`ucontacts agent setup --check` SHALL read each selected client's config without modifying it and report `configured`, `version_current`, `families`, `old_tool_names`, `skill_installed`, `skill_marker_current` and `key_reachable`, exiting non-zero with a `user_action` when any fails.

#### Scenario: Pre-1.0 tool name in a filter
- **WHEN** a Hermes config lists `whois` in `tools.include` for server `contacts`
- **THEN** `--check` reports `old_tool_names: ["whois"]` with `contacts_resolve` as the replacement and exits non-zero

#### Scenario: Key not reachable
- **WHEN** the home is encrypted and the configured command cannot open the store because no key is provisioned
- **THEN** `--check` reports `key_reachable: false` and names the provisioning step of `store-encryption`; in a plain home `key_reachable` is `true` with no key

#### Scenario: YAML reader absent
- **WHEN** the `[agent]` extra is not installed
- **THEN** the Hermes entry is reported `unchecked` with the install hint, and the other clients are still checked

### Requirement: Skill drift test in CI
CI SHALL fail when a skill example names a tool, argument, command or option that does not exist, when an MCP example's arguments fail its `inputSchema` or its result on the synthetic vault fails its `outputSchema`, or when a paired CLI example's `--json` payload differs from the MCP result.

#### Scenario: Renamed argument caught
- **WHEN** a tool argument used in a skill example is renamed in the server
- **THEN** the drift test fails naming the example and the argument

### Requirement: ClawHub listing metadata
The release SHALL generate ClawHub listing metadata for slug `universal-contacts` from the OpenClaw rendering; publishing it SHALL wait for the owner's licence and channel decision.

#### Scenario: Listing matches the skill
- **WHEN** the metadata is generated
- **THEN** its description and frontmatter equal the `--agent openclaw` rendering

### Requirement: Release-candidate acceptance in four clients
Each release candidate SHALL pass an automated replay of the three-question script over stdio from the staged wheel in a clean environment with an explicitly provisioned test key, and a recorded clean-profile manual run in Hermes, OpenClaw, Claude Code and Codex, each installed with its one command, recording client version, prerequisites and key-provisioning method in `docs/acceptance/<version>.md`.

#### Scenario: Automated replay
- **WHEN** CI replays the script from the staged wheel
- **THEN** the phone query is `resolved` to the expected `person_id`, the "Bob from Acme" query returns the engine's status with ranked candidates and no `resolved` claim, the merge commits only after the scripted `ucontacts decide --yes`, and the update writes one `agent` claim only after its dry run

#### Scenario: Promotion blocked without four records
- **WHEN** `docs/acceptance/<version>.md` lacks a passing record for any of Hermes, OpenClaw, Claude Code or Codex
- **THEN** promotion fails and nothing is published

### Requirement: MCP stdio latency budget on synthetic-10k
Each release candidate SHALL serve the `synthetic-10k` fixture of `identity-eval-and-calibration` over stdio from the staged wheel with p95 latency of at most 250 ms per call for each of `contacts_resolve`, `contacts_compare` and `contacts_get` (at least 1,000 timed calls each after one warm-up call, default arguments), and a cold start to the first `contacts_status` result of at most 3 s; a miss SHALL block promotion.

#### Scenario: Budget measured on the candidate
- **WHEN** the latency test runs against the staged wheel
- **THEN** its report carries the evaluation stamp, CPU model, call counts and p50, p95 and p99 per tool, and promotion is refused when any p95 exceeds 250 ms or cold start exceeds 3 s

### Requirement: Pre-1.0 store upgrades to 1.0
Each release candidate SHALL upgrade a committed synthetic pre-1.0 plaintext store through the migration runner of `person-id-registry` and then pass the three-question script with every pre-1.0 person keeping its `person_id`, both as a plain store and after the optional `ucontacts vault encrypt` of `store-encryption`.

#### Scenario: Upgrade then answer
- **WHEN** the staged wheel upgrades the pre-1.0 fixture under the maintenance lock
- **THEN** every pre-1.0 person resolves to the same `person_id` and the scripted session passes, and both still hold after `ucontacts vault encrypt`

### Requirement: Ordered archive rehearsal
Before promotion, every roadmap row SHALL be archived in roadmap order on a scratch branch with `openspec validate --all --strict` passing after each archive.

#### Scenario: Rehearsal blocks on a failing archive
- **WHEN** any archive in the rehearsal fails or leaves the validator failing
- **THEN** promotion is refused and the failing row is named
