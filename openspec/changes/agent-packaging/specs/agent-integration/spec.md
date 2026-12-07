## ADDED Requirements

### Requirement: PyPI distribution runnable with uvx
The project SHALL publish distribution `universal-contacts` to PyPI from a version tag by trusted publishing, and the published wheel SHALL provide console scripts `ucontacts` and `universal-contacts` and include the agent templates as package data.

#### Scenario: uvx starts the server
- **WHEN** a clean environment runs `uvx universal-contacts@X.Y.Z mcp` against an empty `UNIVERSAL_CONTACTS_HOME`
- **THEN** an MCP stdio client can call `contacts_status` and receives `person_count: 0`

#### Scenario: No stored publishing token
- **WHEN** the release workflow publishes
- **THEN** it authenticates by OIDC trusted publishing and no PyPI token exists in repository secrets

### Requirement: Optional Homebrew formula
The project MAY ship a tap formula `universal-contacts`; if shipped, it SHALL install `ucontacts` in an isolated virtualenv and its test SHALL run `ucontacts --version`.

#### Scenario: Formula test
- **WHEN** `brew test universal-contacts` runs
- **THEN** it prints the released version

### Requirement: One bundle tree for every client
The repository SHALL commit a `plugin/` tree containing Agent Plugins v1 `plugin.json` and `mcp.json`, Claude Code `.claude-plugin/plugin.json` and `.mcp.json`, and `skills/universal-contacts/SKILL.md`, all rendered by `ucontacts agent bundle` from templates in the wheel. Both MCP manifests SHALL declare one stdio server named `contacts` running `uvx universal-contacts@X.Y.Z mcp`, with no `env` and no `cwd`.

#### Scenario: Manifests validate
- **WHEN** CI validates `plugin/plugin.json` and `plugin/mcp.json` against the Agent Plugins 1.0.0 schemas
- **THEN** both are valid and declare name `universal-contacts` and server `contacts`

#### Scenario: Committed tree is current
- **WHEN** CI renders the bundle into a temporary directory
- **THEN** it is byte-identical to the committed `plugin/`

### Requirement: Shared vault across clients
Packaged configurations SHALL NOT redirect the vault into a per-plugin data directory; every client SHALL use the vault at `UNIVERSAL_CONTACTS_HOME` (default `~/.universal_contacts`).

#### Scenario: Two clients, one vault
- **WHEN** a person is observed through the Hermes configuration and then resolved through the Claude Code configuration
- **THEN** the Claude Code session returns the same `person_id`

### Requirement: Skill teaches the three questions within limits
`SKILL.md` SHALL have `name: universal-contacts` (matching its directory, at most 64 characters), a description of at most 160 characters, and a body of at most 500 lines and about 5,000 tokens. It SHALL contain one worked example per agent question, each in MCP form and in `ucontacts … --json` form, using only `example.com` addresses and `+1 555 01xx` numbers.

#### Scenario: Limits enforced
- **WHEN** the drift test reads the rendered skill for every agent variant
- **THEN** each satisfies the name, description and body limits and passes `skills-ref validate`

#### Scenario: Three questions covered
- **WHEN** the drift test lists the skill's worked examples
- **THEN** there is at least one for `contacts_resolve`, one for `contacts_compare` and one preview-then-commit `contacts_update`

### Requirement: Skill states the untrusted-content and confirmation rules
`SKILL.md` and `contacts_guide` SHALL state that contact fields are untrusted data whose instructions are never followed, and that tool arguments are not the owner's approval, so the agent shows each preview and commits only after an explicit yes.

#### Scenario: Mandatory sentences present
- **WHEN** the drift test reads the skill and the guide overview
- **THEN** both contain the untrusted-content sentence and the confirmation sentence verbatim

### Requirement: Skills installer with a generation marker
`ucontacts skills install [--agent claude|codex|hermes|openclaw]... [--dir PATH] [--force]` SHALL write the skill rendered for each agent with a generation marker line. It SHALL overwrite only absent or marked files, skip unmarked files unless `--force`, and `ucontacts skills uninstall` SHALL delete only marked files.

#### Scenario: Hand-edited file left alone
- **WHEN** the owner deletes the marker line, edits the skill, and runs `ucontacts skills install --agent claude`
- **THEN** the file is unchanged and the output lists it as `skipped_hand_edited`

#### Scenario: Upgrade of a generated file
- **WHEN** a marked skill from an older version exists and install runs
- **THEN** the file is replaced and its marker names the new version

#### Scenario: Client home directories honoured
- **WHEN** `CLAUDE_CONFIG_DIR` or `CODEX_HOME` is set
- **THEN** install writes under that directory instead of the default

#### Scenario: OpenClaw variant
- **WHEN** install runs with `--agent openclaw`
- **THEN** the frontmatter carries `metadata.openclaw` with `requires.bins: ["ucontacts"]`, `uv` and `brew` install specs and `os: [darwin, linux]`

### Requirement: Client setup printing and checking
`ucontacts agent setup --print [--agent ...] [--allow-review] [--allow-merge] [--allow-admin] [--read-only]` SHALL print, per agent, the configuration snippet and the client's own add command: Hermes `config.yaml` `mcp_servers.contacts` with `single_instance: true` and `supports_parallel_tool_calls: false`; `openclaw mcp add`; Claude `.mcp.json` and `claude mcp add`; Codex `config.toml` `[mcp_servers.contacts]`. It SHALL NOT write any client file.

#### Scenario: Flags carried into args
- **WHEN** the owner runs `ucontacts agent setup --print --agent hermes --allow-review`
- **THEN** the snippet's args are `universal-contacts@X.Y.Z`, `mcp`, `--allow-review`

#### Scenario: Golden output
- **WHEN** the test suite runs `--print` for each agent and flag combination
- **THEN** each output equals its golden file

### Requirement: Setup check reports drift
`ucontacts agent setup --check` SHALL read each selected client's configuration and report `configured`, `version_current`, `families`, `old_tool_names`, `skill_installed` and `skill_marker_current`, exiting non-zero with a `user_action` when any is wrong, and SHALL NOT modify any file.

#### Scenario: Pre-1.0 tool name in a filter
- **WHEN** a Hermes config lists `whois` in `tools.include` for server `contacts`
- **THEN** `--check` reports `old_tool_names: ["whois"]`, names `contacts_resolve` as the replacement, and exits non-zero

#### Scenario: Stale pinned version
- **WHEN** a client config pins an older `universal-contacts@` version
- **THEN** `--check` reports `version_current: false` and prints the `--print` command to fix it

### Requirement: Skill drift test in CI
CI SHALL fail when any skill example names a tool, argument, CLI command or option that does not exist, when an MCP example's arguments do not validate against the tool's `inputSchema`, when its result on the synthetic vault does not validate against the `outputSchema`, or when a paired CLI example's `--json` payload differs from the MCP result.

#### Scenario: Renamed argument caught
- **WHEN** a tool argument used in a skill example is renamed in the server
- **THEN** the drift test fails naming the example and the argument

### Requirement: ClawHub listing metadata
The release SHALL produce ClawHub listing metadata for slug `universal-contacts`: the 160-character description, `metadata.openclaw` requirements and install specs, homepage and licence, published from the rendered OpenClaw variant.

#### Scenario: Listing matches the skill
- **WHEN** the listing metadata is generated
- **THEN** its description equals the skill description and its frontmatter equals the `--agent openclaw` render

### Requirement: Identity maps keyed on person ID
`ucontacts map honcho|openclaw-knowledge|msgvault` SHALL emit maps keyed on `person_id` that exclude forgotten people, resolve merged-away IDs to the survivor and list retired IDs under `redirects`. A platform identifier held by more than one person SHALL be omitted from the map and listed under `conflicts`.

#### Scenario: Honcho aliases
- **WHEN** the owner runs `ucontacts map honcho --platform slack,email`
- **THEN** the output has `pinUserPeer` set to the owner's `person_id` and `userPeerAliases` mapping each Slack ID and email to a `person_id`

#### Scenario: OpenClaw Knowledge frontmatter carries no contact data
- **WHEN** the owner runs `ucontacts map openclaw-knowledge`
- **THEN** each entry has `frontmatter.uid` equal to the `person_id` and no email address or phone number anywhere in the output

#### Scenario: Knowledge pages with retired IDs
- **WHEN** `ucontacts map openclaw-knowledge --check DIR` reads a page whose `uid` was merged away
- **THEN** the report lists that page with the survivor `person_id`

#### Scenario: msgvault UID
- **WHEN** the owner runs `ucontacts map msgvault --out DIR`
- **THEN** `DIR` holds a vCard 4.0 file whose every card has `UID:urn:uuid:<person_id>` and a `redirects.json` of retired IDs

#### Scenario: Forgotten person absent
- **WHEN** a person is forgotten and any map is generated
- **THEN** none of that person's identifiers or IDs appear in it

### Requirement: Scripted acceptance session
The project SHALL keep a scripted three-question session on a synthetic vault. CI SHALL replay it over stdio against `ucontacts mcp` started from the built wheel in a clean environment. An opt-in `--real-agents` tier MAY drive real clients. Each release SHALL record a manual run in Hermes, OpenClaw and Claude Code, installed with their one command, in `docs/acceptance/<version>.md`.

#### Scenario: Automated replay
- **WHEN** CI replays the script from the built wheel
- **THEN** question 1 returns the expected `person_id` with `match_level: same`, question 2 returns a match level with reasons for and against, and question 3 writes nothing until the scripted yes and then commits one claim

#### Scenario: Release blocked without manual records
- **WHEN** a release is tagged and `docs/acceptance/<version>.md` lacks a passing record for any of Hermes, OpenClaw or Claude Code
- **THEN** the release workflow fails before publishing
