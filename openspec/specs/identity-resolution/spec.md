# Identity Resolution Specification

## Purpose

Defines the deterministic normalization, hard-identifier auto-merging, soft-key and name-only scoring, review queue adjudication, veto persistence, merge and split provenance, name variant promotion, entity-kind classification, owner confirmation, and owner correction behaviors implemented across `normalization.py`, `name_normalization.py`, `name_frequency.py`, `scoring.py`, `resolution.py`, `merge.py`, `classification.py`, `name_batch.py`, `llm_suggestion.py`, and `engine.py`.

## Requirements

### Requirement: Deterministic identifier normalization
The engine SHALL normalize every `RawIdentifier` through pure, deterministic functions with no clock, network, or model dependencies, and storage and lookup paths SHALL apply the exact same normalization function.

#### Scenario: Email normalization with Gmail folding
- **WHEN** `normalize()` receives an `IdentifierType.email` value for `gmail.com` or `googlemail.com`
- **THEN** it strips whitespace, lowercases the address, removes `+tag` suffixes and dots from the local part, and normalizes `googlemail.com` to `gmail.com`
- **AND** for non-Gmail domains and for `slack_email`, `zoom_email`, and `calendar_email`, it strips whitespace and lowercases without folding dots or `+` tags

#### Scenario: E.164 phone normalization with default region
- **WHEN** `normalize_phone_e164()` parses a raw phone string using `phonenumbers` with `default_region="US"`
- **THEN** it returns the `+E.164` string only when `phonenumbers.is_possible_number()` succeeds
- **AND** when parsing fails or the input is not a possible number (such as a 3-6 digit shortcode), it returns `None` rather than coercing a guessed key via regex

#### Scenario: Handle, URL, and provider ID normalization
- **WHEN** `normalize()` processes non-email, non-phone identifiers
- **THEN** `github_handle`, `twitter_handle`, `instagram_handle`, `url`, `service_shortcode`, `system`, and `owner_self` are stripped, lowercased, and have leading `@` removed
- **AND** `linkedin_url` strips query parameters, fragments, and trailing slashes; `facebook_url` preserves `profile.php?id=<digits>` and strips query params on vanity URLs
- **AND** `slack_uid`, `teams_uid`, `notion_uid`, and `apple_contact_id` are stripped preserving case, while `imessage_id`, `imessage_handle`, `whatsapp_phone`, `whatsapp_user_jid`, and `whatsapp_jid` are stripped and lowercased

### Requirement: Deterministic name normalization and phonetic blocking
The engine SHALL normalize human names deterministically for similarity comparison and SHALL restrict phonetic matching to candidate generation and a capped scoring floor below the auto-merge gate.

#### Scenario: Name normalization pipeline
- **WHEN** `normalize_name_for_scoring()` receives a display name
- **THEN** it strips diacritics via `unidecode`, parses components via `nameparser.HumanName` retaining only first and last name (removing titles, middle initials, and suffixes), and expands English nicknames to their canonical form via `nicknames.NickNamer` (picking the alphabetically first canonical when the token is not itself canonical)

#### Scenario: Phonetic key blocking and auto-merge cap
- **WHEN** `phonetic_key()` computes `(primary, alternate)` using Double Metaphone (falling back to classic Soundex on the first token if Double Metaphone returns empty)
- **THEN** `attempt_name_only_merge()` unions last-name substring blocking with phonetic-key blocking (bounded to 5,000 rows) to surface phonetic spelling variants
- **AND** `score_name_only_merge()` floors phonetic similarity at `_PHONETIC_SIMILARITY_FLOOR = 0.90`, strictly below the `0.92` name-only auto-merge threshold so phonetic similarity alone never triggers an auto-merge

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
- **WHEN** two distinct contact cards with dissimilar real names (name-only score below `0.60`) claim the same hard identifier (such as a household email or reassigned address)
- **THEN** `_resolve_blocked_hard()` performs no merge, quarantines the disputed identifier onto a neutral cardless stub person, inserts canonical veto pairs between the stub and every claimant, and queues a review candidate with `source = "ambiguous_hard_link"`

#### Scenario: Time-sliced ownership restricts merge authority
- **WHEN** a hard identifier has closed historical intervals (`value_has_sliced_ownership()` is true)
- **THEN** `process_signal()` resolves the identifier at `as_of = signal.observed_at` for attribution only and does NOT exercise merge authority across prior and successor holders

#### Scenario: Opaque provider-handle stub collapse
- **WHEN** a hard identifier value matches `is_opaque_identity_name()` (such as a raw Slack `U0…` or AAD UUID handle) and an active non-owner stub person has that exact value as `preferred_name`
- **THEN** `process_signal()` includes that stub in the hard-match set so the resolved real person absorbs it

### Requirement: Soft-key and name-only scoring with three-zone review queue
The engine SHALL score soft-key and name-only candidate pairs deterministically into auto-merge, human-review, and ignore/log zones, and SHALL deduplicate queued review candidates.

#### Scenario: Soft-key scoring formula and thresholds
- **WHEN** a signal matches existing canonicals only on soft-tier identifiers (`owner_self`, `imessage_handle`, `url`, `service_shortcode`, `system`, `org`, `job_title`, `department`)
- **THEN** `score_soft_merge()` computes `0.40` (flat soft-key weight) + `0.45 * (token_sort_ratio / 100.0)` + `0.15` (if both orgs share a token)
- **AND** scores `>= soft_merge_threshold` (default `0.85`) auto-merge; scores in `[0.60, soft_merge_threshold)` queue a pending `merge_candidates` row (or append `soft_rescore` evidence to an existing pending candidate) and log to `soft_match_log`; scores in `[0.40, 0.60)` log to `soft_match_log` only

#### Scenario: Name-only rarity scoring and post-projection collision review
- **WHEN** a signal has no hard-key or soft-key database matches and carries a multi-token non-initial full name with US expected population `<= 5000`
- **THEN** `score_name_only_merge()` computes `name_similarity * rarity_weight` using bundled US Census/SSA tables
- **AND** only when the signal carries NO hard keys, `score >= 0.92`, and `expected_count <= 500` does `attempt_name_only_merge()` auto-merge; otherwise scores `>= 0.60` queue a review candidate after creating the new person
- **AND** post-projection `generate_name_collision_merge_candidates()` surfaces pairs sharing a rare normalized full name (`expected <= 5000`, `score >= 0.60`, no shared identifier, not vetoed) into `merge_candidates` without ever auto-merging

#### Scenario: Optional LLM adjudication and candidate suggestion never decide alone
- **WHEN** `run_merge_adjudication()` runs `run_deep_dive()` on a pending non-owner candidate
- **THEN** it checks relationship-graph constraints via `RelationshipContextReader` (suppressing co-occurring thread participants and cross-sphere first-name-only pairs), optionally asks an injected `LLMProvider` for a recommendation, records a 7-day backoff entry in `evidence_log`, and merges ONLY when `allowed AND corroborated (shared contact ID or shared non-null sphere) AND llm_reco is not False`
- **AND** `suggest_llm_candidates()` is a no-op unless `IdentityConfig.llm_candidate_suggestion_enabled` is explicitly `True`, and any proposals enter `merge_candidates` for the same corroboration or owner review

### Requirement: Vetoes survive re-ingest and projection rebuild
The engine SHALL honor rejected merge pairs and post-split vetoes across all subsequent merge paths, source re-ingests, and projection rebuilds.

#### Scenario: Rejecting a merge candidate writes dual vetoes
- **WHEN** `reject_merge(candidate_id)` rejects a pending or asked merge candidate whose canonicals are both live
- **THEN** it inserts cross-pairs of source contact IDs into `merge_veto`, inserts the canonical pair into `veto_pairs`, and updates the candidate status to `'rejected'`

#### Scenario: Vetoed pairs block future hard, soft, and name merges
- **WHEN** a later signal or candidate generator connects two records whose source contact IDs appear in `merge_veto` or whose canonical IDs appear in `veto_pairs`
- **THEN** hard-key matching, soft-key matching, name-only matching, and name-collision candidate generation all refuse to merge or re-propose the pair

### Requirement: Reversible merge and split provenance
The engine SHALL record full audit provenance on every merge and split, SHALL prevent invalid splits, and SHALL keep projection replay state consistent across mutations.

#### Scenario: Accepting a candidate or executing an owner merge
- **WHEN** `accept_merge()` or `PeopleEngine.merge_persons()` merges two active canonicals
- **THEN** identifiers and `identity_projection_state` rows repoint to the survivor, `merge_log` appends a row with `merge_type`, `confidence`, and `source_identifiers_snapshot`, superseded candidates for the absorbed person are retired, and `merges_since(min_seq)` exposes the event in ascending `seq` order

#### Scenario: Splitting identifiers into a new canonical person
- **WHEN** `split_person()` or `merge_persons_split_person()` splits a non-empty proper subset of identifiers off a live person
- **THEN** it creates a new canonical person (seeded with a non-stolen opaque identifier value on `merge_persons_split_person` rather than copying the original person's name), repoints the specified identifiers, invalidates projection replay cache for the original canonical, records provenance (`merge_log` with `merge_type = 'split'` and post-split `merge_veto` rows, or `corrections` with `correction_type = 'split'`), and rejects empty or total splits with `InvalidSplitError` or `moved_count == 0`

### Requirement: Name variant promotion and candidate-only LLM name inference
The engine SHALL promote observed display names deterministically while protecting owner corrections and curated directory names, and SHALL keep LLM-inferred names strictly candidate-only.

#### Scenario: Name variant promotion hierarchy
- **WHEN** `_record_name_variant()` processes a valid non-geo display name on a signal
- **THEN** it ignores `llm-name-inference` sources completely, upserts the variant into `name_variants`, and never overwrites a standing owner `preferred_name` correction
- **AND** it immediately upgrades opaque handle names (`is_opaque_identity_name()`) and derived placeholders (`email_local_part`) when a resolved `display_name` arrives, promotes curated directory names (`apple_contacts`) over non-directory labels, prevents non-directory high-volume labels from overwriting directory names, and otherwise promotes a variant only when `observed_count >= 3` and strictly exceeds the incumbent name's count

#### Scenario: Batch LLM name inference stays candidate-only
- **WHEN** `infer_name_candidates()` processes name-poor email-backed non-owner persons
- **THEN** it fails closed when no `LLMProvider` is available, stores proposals with `confidence >= 0.5` as `'pending'` in `name_candidates` without modifying `persons.preferred_name`, and promotes a candidate only when `accept_name_candidate()` writes an owner correction via `correct_person()`

### Requirement: Owner facts, entity classification, and forget suppression
The engine SHALL enforce that owner-asserted facts outrank inferred data and survive rebuilds, SHALL require explicit owner confirmation for owner-scoped operations, and SHALL prevent the owner from being forgotten or demoted.

#### Scenario: Standing owner corrections survive re-ingest and rebuild
- **WHEN** the owner calls `correct_person(field='preferred_name')`, `remove_identifier()`, `add_identifier()`, `record_identifier_release()`, `record_identifier_transfer()`, or `assert_entity_kind()`
- **THEN** an append-only row is written to `corrections` (and `entity_kind_assertions` for entity kind), standing identifier removals block signal re-attachment until superseded by a later `identifier_add`, releases/transfers maintain half-open intervals re-applied during `project_identities()`, and `reclassify_entity_kinds()` never overwrites owner-asserted entity kinds
- **AND** a preferred-name correction or entity-kind assertion made on a person later merged into another stays attached to its original canonical ID and is read through the merge lineage: an unopposed assertion applies to the survivor (entity kind stamped `owner_lineage`, each applied or withdrawn value recorded as a `system` audit row), conflicting assertions are held and none is newly applied, and undoing the merge restores the survivor's exact prior name and entity-kind stamp

#### Scenario: Explicit owner confirmation and conflict holding
- **WHEN** `confirm_owner()` is called with a `CanonicalID` or `OwnerCandidate`
- **THEN** it stamps `is_owner = 1`, `owner_source = 'user_confirmed'`, and `owner_confirmed_at` on exactly one person so `require_confirmed_owner()` succeeds
- **AND** if any source, whatever its trust, emits `is_self = True` for a canonical other than the established owner, `_apply_owner_projection()` folds it into the owner (an `owner_fold` merge event through `execute_merge`) only when the stamp itself carries a usable hard identifier that the owner alone holds as of the observation; otherwise it merges nothing, emits an `owner_stamp_blocked` health issue, and queues an owner-paired review candidate skipped by automated LLM adjudication
- **AND** a vetoed owner pair is neither folded nor queued again, and a source's repeated unproven self-stamp lands on the one record already held for review rather than a new record per sync

#### Scenario: Forget and unforget semantics
- **WHEN** `forget_person()` is called on a non-owner canonical ID
- **THEN** it stamps `forgotten_at`/`forgotten_reason`/`forgotten_scope` and writes a `'forget'` correction, causing `search()`, `is_forgotten()`, `forgotten_ids()`, and `is_forgotten_identifier()` to suppress the person; `resolve()`, `resolve_batch()`, `get_active_person()`, and `find_or_activate_person()` return no match for the forgotten holder, so `is_forgotten_identifier()` is the only way to tell a forgotten identifier from an unknown one
- **AND** re-observing a forgotten person's identifier (ingest, file import, a single add) creates no person, re-activates nobody, authorizes no merge, and leaves the identifier bound to the tombstone; attaching it to another person fails closed without naming the forgotten person
- **AND** calling `forget_person()` or `demote_person()` on the owner fails closed with `OwnerCannotBeForgottenError` or `PersonNotFoundError`, and `unforget_person()` clears the tombstone and advances `forget_epoch()`
