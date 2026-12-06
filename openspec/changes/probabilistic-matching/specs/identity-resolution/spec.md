## ADDED Requirements

### Requirement: Probabilistic match scoring
The engine SHALL score a pair of records with one deterministic Fellegi–Sunter scorer (`matching.score_pair`) that returns a posterior in `[0, 1]` and an explanation naming, for each evidence family, the comparison level chosen and its weight.

#### Scenario: Independent evidence adds, correlated evidence counts once
- **WHEN** two records are scored
- **THEN** the log-odds are the prior (`0.0001`) plus one weight per family (name, title, email or employer, phone, account, city), each `log2(m/u)` of a single level
- **AND** a missing field contributes `0`, a disagreement contributes a negative weight, a phone and a WhatsApp account of one number count as one number, and a name derived from a mailbox or phone adds only what that mailbox or phone has not already contributed

#### Scenario: Name weight follows the name's local frequency
- **WHEN** two records agree on a full name, exactly or at nickname or spelling-variant level
- **THEN** the level's weight is moved by `log2(reference / frequency)`, where `frequency` is estimated from the store's own counts shrunk toward the bundled reference tables and clamped
- **AND** a nickname-level agreement is symmetric and weighs less than an exact one

#### Scenario: A given name alone counts only in a small shared context
- **WHEN** two records agree on a given name and at least one has no surname
- **THEN** the name contributes `0` unless both hold mailboxes at one non-public domain with at most 50 people, where its weight comes from the given name's frequency times the size of that context and never exceeds an exact full name at reference frequency

#### Scenario: Relatives, titles and squashed names
- **WHEN** two records share a surname and carry different given names, or a kinship or generational title appears on one side only
- **THEN** the weight is negative
- **AND** a name written without a space that equals the other record's given and family name compares as the same name and is flagged mailbox-derived

#### Scenario: The scorer is pure and symmetric
- **WHEN** the same two records, model and frequency tables are scored again or in the other order
- **THEN** the posterior and the chosen levels are identical, and no model, network or clock is consulted

### Requirement: Soft evidence queues review and never changes membership
The engine SHALL attach or merge automatically only on an exact, valid, unambiguous hard identifier, and SHALL route every other pair through the scorer into the review queue.

#### Scenario: Review threshold and stored explanation
- **WHEN** a candidate producer (ingest, the bulk pass, activation, or an enabled LLM proposer) scores a pair with no owner veto
- **THEN** it inserts a pending `merge_candidates` row only at posterior `>= 0.20`, with `score` equal to the posterior and `reasons` holding the model version, the prior, and each family's level and weight

#### Scenario: Weak evidence never reaches the queue on its own
- **WHEN** the only evidence for a pair is a shared given name, a phonetic resemblance, or a shared surname with different given names
- **THEN** no candidate is inserted

#### Scenario: This looks like you
- **WHEN** a record carries a name of the confirmed owner (exactly or as a direct nickname with the same surname) and a mailbox at a domain the owner already holds
- **THEN** it is queued against the owner with `looks_like_owner = true`, listed before every other pending candidate, and never merged without the owner's confirmation

#### Scenario: Legacy candidates are re-scored
- **WHEN** `rescore_merge_candidates(apply=True)` runs
- **THEN** each pending candidate without the current model version is re-scored; one below the threshold becomes `superseded` with an `fs_rescore` evidence entry, one at or above it keeps its place with the new explanation and its legacy score and reasons preserved, and policy candidates (`ambiguous_hard_link`, blocked owner stamp) are left alone
- **AND** with `apply=False` the same counts are reported and nothing is written

## MODIFIED Requirements

### Requirement: Deterministic name normalization and phonetic blocking
The engine SHALL normalize human names deterministically for comparison, and SHALL treat phonetic similarity as one half of a spelling-variant test that carries no weight of its own.

#### Scenario: Name normalization pipeline
- **WHEN** `normalize_name_for_scoring()` receives a display name
- **THEN** it strips diacritics via `unidecode`, parses components via `nameparser.HumanName` retaining only first and last name (removing titles, middle initials, and suffixes), and expands English nicknames to their canonical form via `nicknames.NickNamer` (picking the alphabetically first canonical when the token is not itself canonical)
- **AND** `matching.parse_name()` additionally keeps kinship titles, generational suffixes and honorifics as separate fields so that they can be compared

#### Scenario: Phonetic key blocking and auto-merge cap
- **WHEN** `phonetic_key()` computes `(primary, alternate)` using Double Metaphone (falling back to classic Soundex on the first token if Double Metaphone returns empty)
- **THEN** two given names are a spelling variant only when their primary keys are equal AND their Jaro–Winkler similarity is at least `0.83`
- **AND** a phonetic resemblance alone contributes no weight, queues no candidate, and never merges

### Requirement: Hard-identifier auto-merge and ambiguity fail-closed
The engine SHALL auto-merge records only on exact matches of hard-tier identifiers defined in `MERGE_TIER`, SHALL treat email-family types as equivalent for matching, and SHALL fail closed on ambiguous or vetoed hard links.

#### Scenario: Hard-key match absorbs or merges oldest-first
- **WHEN** `process_signal()` matches one canonical person on a hard identifier (`email`, `phone_e164`, `slack_uid`, `slack_email`, `github_handle`, `apple_contact_id`, `whatsapp_phone`, `whatsapp_user_jid`, `whatsapp_jid`, `imessage_id`, `teams_uid`, `notion_uid`, `zoom_email`, `calendar_email`, `linkedin_url`, `facebook_url`, `twitter_handle`, `instagram_handle`)
- **THEN** the signal's identifiers are added to that canonical and any matching pending merge candidates are confirmed as `'merged'`
- **AND** when two or more non-blocked canonicals match, `merge_persons()` merges them into the oldest canonical (`created_at ASC, rowid ASC`)

#### Scenario: Email-family equivalence and read ambiguity fail-closed
- **WHEN** an identifier of type `email`, `calendar_email`, `zoom_email`, or `slack_email` is looked up via `lookup_identifier()` at `as_of`
- **THEN** it matches stored rows across all four email-family types without retyping stored provenance
- **AND** if multiple distinct canonicals hold that normalized email at `as_of`, `lookup_identifier()` fails closed by returning `None` rather than picking an arbitrary winner

#### Scenario: Card-ambiguous hard link quarantine
- **WHEN** two distinct contact cards whose names contradict each other (`matching.names_contradict`: incompatible full names, the same surname with different given names, or a kinship or generational title on one side) claim the same hard identifier (such as a household email or reassigned address)
- **THEN** `_resolve_blocked_hard()` performs no merge, quarantines the disputed identifier onto a neutral cardless stub person, inserts canonical veto pairs between the stub and every claimant, and queues a review candidate with `source = "ambiguous_hard_link"` whatever its score
- **AND** a phonetic resemblance between the two names does not lift the block

#### Scenario: Time-sliced ownership restricts merge authority
- **WHEN** a hard identifier has closed historical intervals (`value_has_sliced_ownership()` is true)
- **THEN** `process_signal()` resolves the identifier at `as_of = signal.observed_at` for attribution only and does NOT exercise merge authority across prior and successor holders

#### Scenario: Opaque provider-handle stub collapse
- **WHEN** a hard identifier value matches `is_opaque_identity_name()` (such as a raw Slack `U0…` or AAD UUID handle) and an active non-owner stub person has that exact value as `preferred_name`
- **THEN** `process_signal()` includes that stub in the hard-match set so the resolved real person absorbs it

### Requirement: Soft-key and name-only scoring with three-zone review queue
The engine SHALL score soft-key and name-only candidate pairs with the probabilistic scorer into two zones — human review and ignore — SHALL never auto-merge on them, and SHALL deduplicate queued review candidates.

#### Scenario: Soft-key scoring formula and thresholds
- **WHEN** a signal matches existing canonicals only on soft-tier identifiers (`owner_self`, `imessage_handle`, `url`, `service_shortcode`, `system`, `org`, `job_title`, `department`)
- **THEN** it resolves to an existing holder only when it is a record that holder already has (every identifier it carries is theirs and its name is one they are known by); otherwise a new person is created
- **AND** each holder (at most five) is scored against the signal's own evidence by `matching.score_pair`; posterior `>= 0.20` queues a pending `merge_candidates` row, anything lower is ignored, and no score attaches or merges

#### Scenario: Name-only rarity scoring and post-projection collision review
- **WHEN** a signal has no hard-key or soft-key database matches
- **THEN** a new person is created; a name match, however rare the name, never attaches the signal to an existing person
- **AND** post-projection `generate_name_collision_merge_candidates()` blocks live people on whole name, surname, given name plus surname initial, and given name within a non-public mail domain, scores each blocked pair, and queues those at posterior `>= 0.20` that share no identifier and are not vetoed, without ever auto-merging
- **AND** an exact full name is ranked by its rarity: an uncommon one reaches review on its own, a very common one does not

#### Scenario: Optional LLM adjudication and candidate suggestion never decide alone
- **WHEN** `run_merge_adjudication()` runs `run_deep_dive()` on a pending non-owner candidate
- **THEN** it checks relationship-graph constraints via `RelationshipContextReader` (suppressing co-occurring thread participants and cross-sphere first-name-only pairs), optionally asks an injected `LLMProvider` for a recommendation, records a 7-day backoff entry in `evidence_log`, and merges ONLY when `allowed AND a hard identifier link (shared contact ID) AND llm_reco is not False`; a shared sphere is recorded as evidence and leaves the pair queued
- **AND** `suggest_llm_candidates()` is a no-op unless `IdentityConfig.llm_candidate_suggestion_enabled` is explicitly `True`, and a proposal enters `merge_candidates` only when the probabilistic scorer puts the pair at or above the review threshold and no veto stands — the model's confidence is recorded, never scored
