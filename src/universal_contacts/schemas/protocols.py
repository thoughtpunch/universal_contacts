"""Runtime-checkable Protocol interfaces for the Universal Contacts platform.

These protocols define the contracts between engines and providers.
Engines accept these via injection — they never import concrete implementations.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator, Collection
from datetime import datetime
from typing import Any, Protocol, TypeVar, runtime_checkable

from pydantic import BaseModel

from universal_contacts.schemas.directory import DirectoryCard, DirectoryUpsertSummary
from universal_contacts.schemas.enrichment import EnrichmentResult
from universal_contacts.schemas.evidence import (
    IdentitySignal,
    PersonObservation,
    RelationshipEvidence,
)
from universal_contacts.schemas.identity import (
    ForgetRecord,
    ForgetScope,
    IdentifierType,
    PersonSummary,
    RawIdentifier,
)
from universal_contacts.schemas.ids import CanonicalID
from universal_contacts.schemas.llm import LLMResult, LLMUsageStats, StreamChunk
from universal_contacts.schemas.providers import ProviderManifest
from universal_contacts.schemas.health import IssueSeverity, IssueType

_T = TypeVar("_T", bound=BaseModel)


@runtime_checkable
class PersonResolver(Protocol):
    """Read-only access to resolved person identities.

    Two distinct lookup modes:
    - resolve() / resolve_batch(): exact typed-identifier lookup (email, phone, slack_uid).
      Deterministic — one typed identifier maps to at most one canonical person.
      Returns None if not found. Raises AmbiguousMergeError if the store is inconsistent.
      A FORGOTTEN holder is also answered with None (their id is never exposed), so None
      means "no person you may see", not "unknown". Before treating None as a new person,
      call is_forgotten_identifier(): True means the value is suppressed and must not be
      used to create, re-activate, or attach to anyone.
    - search(): fuzzy name/text lookup returning ranked candidates.
      Use this when the caller has a display name ("Scott") rather than a typed identifier.
      Callers must choose among results — the engine never auto-selects on ambiguous names.
    """

    def resolve(self, identifier: RawIdentifier) -> CanonicalID | None:
        """Exact typed-identifier lookup. Returns None if no match found.

        Also returns None when the holder is forgotten. None therefore does not prove the
        identifier is unknown: a caller about to create a person for it MUST first check
        ``is_forgotten_identifier(identifier)`` and create nothing when that is True.
        """
        ...

    def resolve_batch(self, identifiers: list[RawIdentifier]) -> dict[str, CanonicalID]:
        """Batch exact lookup. Returns map of normalized value -> CanonicalID for matches.

        A forgotten holder's identifier is omitted, exactly like an unknown one. A missing
        key does not prove the identifier is unknown: check ``is_forgotten_identifier()``
        before treating it as a new person.
        """
        ...

    def get_person(self, canonical_id: CanonicalID) -> PersonSummary | None:
        """Look up a person by their canonical ID."""
        ...

    def get_all_known(self) -> list[PersonSummary]:
        """Return all known resolved persons."""
        ...

    def search(self, query: str, limit: int = 10) -> list[PersonSummary]:
        """Fuzzy name/text search — returns ranked candidates, best match first.

        Use when you have a display name or partial identifier (e.g. "Scott",
        "scott@", "Scott from marketing"). Returns an empty list if no candidates
        meet the minimum confidence threshold.
        """
        ...

    # ── person-forget predicate (RZI-022) — the ONE forgotten reader ───────────────
    # Every derivation channel + read choke-point consults THESE, never a local
    # `WHERE forgotten_at` filter of its own (RZI-012 single read-model). `resolve()`
    # and `resolve_batch()` answer None / omit the key for a forgotten holder, so a consumer
    # tells "forgotten" from "unknown" ONLY through `is_forgotten_identifier()` — it must
    # ask before creating a person for an unresolved identifier.

    def is_forgotten(self, canonical_id: CanonicalID) -> bool:
        """True when the owner has forgotten this canonical identity (tombstone present).

        Fail-closed reader backed by the people.db forget tombstone. The single
        forget-admissibility predicate (RZI-022). The owner is never forgotten.
        """
        ...

    def forgotten_ids(self) -> frozenset[CanonicalID]:
        """The materialize-once exclusion set of every forgotten canonical id (typically a few)."""
        ...

    def is_forgotten_identifier(self, identifier: RawIdentifier) -> bool:
        """True when a raw identifier is in the forget suppression set.

        The tombstone-aware counterpart of ``resolve()``, which answers None for a forgotten
        holder. Consult it whenever ``resolve()`` is None and the caller would otherwise
        create a person, so a re-observed handle/email/phone cannot resurrect a forgotten
        person under a fresh canonical id.
        """
        ...

    def get_forgotten(self) -> list[ForgetRecord]:
        """The shared forget/list read-model — one ``ForgetRecord`` per forgotten person."""
        ...


@runtime_checkable
class ForgetSink(Protocol):
    """Write-only intake for person-forget tombstones (RZI-022).

    Implemented by ``PeopleEngine`` (the people read-model owner), invoked by the backplane
    forget cascade. Mirrors ``IdentitySink``: writes only, no reads. The owner is unforgettable —
    ``forget_person`` on the owner fails closed. Both ops are idempotent (RZI-010).
    """

    def forget_person(
        self,
        canonical_id: CanonicalID,
        *,
        reason: str | None,
        scope: ForgetScope,
        now: datetime,
    ) -> ForgetRecord:
        """Set the tombstone + populate the identifier suppression set. Owner → fail-closed."""
        ...

    def unforget_person(self, canonical_id: CanonicalID, *, now: datetime) -> None:
        """Clear the tombstone + suppression set → next sync re-derives the person (RZI-010)."""
        ...


@runtime_checkable
class RelationshipContextReader(Protocol):
    """Read-only relationship-graph context for the identity resolver (cross-engine read).

    Lets ``PeopleEngine`` read sphere + thread/channel co-occurrence from the relationship
    graph WITHOUT importing ``RelationshipEngine`` or opening ``relationships.db`` directly.
    Implemented by ``RelationshipEngine``, injected by the backplane. Narrow and purpose-specific
    — it returns plain values, never raw rows, a DB handle, or a whole-database query surface.
    """

    def get_sphere(self, canonical_id: CanonicalID) -> str | None:
        """Return the resolved sphere for a person (e.g. 'work'/'family'), or None if unknown."""
        ...

    def share_thread(self, a: CanonicalID, b: CanonicalID) -> bool:
        """True when two people co-occur in a shared thread/channel.

        Used as NEGATIVE merge evidence — two people in one thread are usually distinct, so
        co-occurrence suppresses an auto-merge of a phonetic/name candidate pair.
        """
        ...


@runtime_checkable
class IdentitySink(Protocol):
    """Write-only intake for identity signals."""

    def assert_identities(self, signals: list[IdentitySignal]) -> list[CanonicalID]:
        """Submit identity signals for processing.

        Returns one CanonicalID per input signal — the canonical ID that was
        asserted or created for that signal's identifier cluster.
        """
        ...


@runtime_checkable
class DirectoryCardSink(Protocol):
    """Write-only intake for raw directory cards (first-run-critical-path D1).

    The address book is a directory, never a population: cards land in the raw index with no
    resolution and no model; canonical People are minted only through activation (Me card,
    relation-web seed, interaction match, owner pick). Implemented by PeopleEngine; injected by
    the backplane into the Contacts provider.
    """

    def upsert_directory_cards(
        self, cards: list[DirectoryCard], now: datetime
    ) -> DirectoryUpsertSummary:
        """Upsert one complete read's cards into the raw index (chunked, digest-gated)."""
        ...

    def retract_absent_directory_cards(
        self, source: str, seen_card_ids: set[str], now: datetime
    ) -> int:
        """Remove index rows whose card no longer exists in the complete read (deletion truth)."""
        ...

    def activate_relation_web(self, now: datetime) -> int:
        """Activate the cards named by the Me card's relations (the bounded family seed)."""
        ...


@runtime_checkable
class SourceRecordRetractor(Protocol):
    """Write-only intake for the source-record set a COMPLETE provider read observed.

    The identity counterpart of calendar delete-retraction. A provider that reads its whole source
    in one pass (Contacts) reports every source-record id it saw; the engine then retracts the
    identifier rows for records that no longer exist. Without it a deleted contact card lives on
    forever and the product keeps claiming a source record that is gone (RZI-007 honesty).

    Injected separately from :class:`IdentitySink` because only whole-source readers can honestly
    report a complete set — an incremental provider must never be able to trigger a retraction.
    """

    def retract_absent_source_records(
        self,
        identifier_type: IdentifierType,
        seen_values: Collection[str],
        now: datetime,
    ) -> int:
        """Drop ``identifier_type`` rows whose value is absent from ``seen_values``.

        Retraction is SOURCE TRUTH, not an owner correction — it writes no ``identifier_remove``
        correction, so it never becomes a standing removal and a re-created record simply
        re-links. Derived identity (names, emails, phones) and other sources' history are
        untouched: only the source-record pointer goes. Idempotent; returns rows removed.
        """
        ...


@runtime_checkable
class EvidenceSink(Protocol):
    """Write-only intake for relationship evidence."""

    def submit_evidence(self, evidence: list[RelationshipEvidence]) -> None:
        """Submit relationship evidence for processing."""
        ...

    def submit_person_observations(self, observations: list[PersonObservation]) -> None:
        """Submit person observations for processing."""
        ...

    def reconcile_day_aggregates(self, day_anchor: datetime, keep_ids: list[CanonicalID]) -> int:
        """Retract day-anchored aggregate evidence a re-perceived day no longer emits.

        The day-pass fanout writes ONE per-counterparty aggregate keyed to the owner-day;
        a re-perception's emission set is authoritative for that day — rows for
        counterparties absent from ``keep_ids`` are stale (their meetings were deleted)
        and must be retracted, never left serving old topics. Returns rows deleted.
        """
        ...


@runtime_checkable
class LLMProvider(Protocol):
    """LLM inference interface. Implemented by a caller-supplied model provider."""

    @property
    def provider_name(self) -> str:
        """Human-readable name of the LLM backend."""
        ...

    async def complete(
        self,
        prompt: str,
        *,
        system: str | None = None,
        **kwargs: Any,
    ) -> LLMResult[str]:
        """Generate a completion for the given prompt.

        When *system* is provided it forms a STABLE, cacheable prefix (the cache
        breakpoint is placed on the system block) and *prompt* carries the variable
        per-call user content. Pass a repeated instruction template as *system* so
        it is served from the provider's prefix cache across a batch. Omit *system*
        to keep the single-prompt behavior.
        """
        ...

    async def complete_structured(
        self,
        prompt: str,
        schema: type[_T],
        max_retries: int = 2,
        *,
        system: str | None = None,
        **kwargs: Any,
    ) -> LLMResult[_T]:
        """Generate a completion and parse it into a Pydantic model.

        *system* behaves as in :meth:`complete` — a cacheable instruction prefix.
        """
        ...

    def available(self) -> bool:
        """Return True if this provider is ready to serve requests."""
        ...

    def stream(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        **kwargs: Any,
    ) -> AsyncGenerator[StreamChunk, None]:
        """Stream token and tool-call chunks for a multi-turn message list.

        Yields TokenChunk, ThinkingChunk, or ToolCallChunk dicts.
        Tool calls are yielded as a single complete ToolCallChunk after all
        partial deltas are accumulated — callers never see partial JSON.
        """
        ...

    def usage_stats(self) -> LLMUsageStats:
        """Return accumulated usage statistics."""
        ...

    def batch_size_for(self, task_type: str, default: int) -> int:
        """Return the configured batch size for task_type, or default if not set."""
        ...

    @property
    def max_tokens_per_item(self) -> int:
        """Token threshold above which an item is sent solo instead of batched."""
        ...


@runtime_checkable
class HealthSink(Protocol):
    """Write-only data quality issue intake. Implemented by StewardDB."""

    def report_issue(
        self,
        engine: str,
        issue_type: IssueType,
        severity: IssueSeverity,
        description: str,
        *,
        source: str | None = None,
        entity_canonical_id: str | None = None,
        auto_fixable: bool = False,
        idempotency_key: str | None = None,
    ) -> str | None: ...


class NullHealthSink:
    """No-op HealthSink. Default when no health sink is injected."""

    def report_issue(
        self,
        engine: str,
        issue_type: IssueType,
        severity: IssueSeverity,
        description: str,
        *,
        source: str | None = None,
        entity_canonical_id: str | None = None,
        auto_fixable: bool = False,
        idempotency_key: str | None = None,
    ) -> str | None:
        return None


@runtime_checkable
class PhoneEnrichmentSink(Protocol):
    """Write-only intake for phone-number enrichment. Implemented by PhoneEnrichmentEngine.

    Providers (chat / contacts) submit unknown numbers for enrichment through this
    sink so they never need to import universal-contacts directly.
    """

    def enqueue_enrichment(
        self,
        number: str,
        context_messages: list[str],
        source: str,
    ) -> None:
        """Submit a number for enrichment.

        ``context_messages`` is a rolling window of recent message texts from the
        thread (up to 20), optionally with structured metadata (e.g. a WhatsApp
        Business / pushname sentinel JSON) prepended as the first entry.
        """
        ...

    def is_enriched(self, number: str) -> bool:
        """Return True if ``number`` already has a non-stale cache entry.

        Lets a provider skip the cost of building a context window for numbers
        that are already enriched. Normalization failures return False.
        """
        ...


@runtime_checkable
class PhoneEnrichmentStore(Protocol):
    """Read/write cache used by ``PhoneEnrichmentEngine``.

    Implemented by ``PeopleEngine``. Kept separate from ``IdentitySink`` because
    the enrichment engine needs only the phone-enrichment cache, not the whole
    identity engine surface.
    """

    def get_enrichment(self, number: str, now: datetime) -> EnrichmentResult | None:
        """Return a cached enrichment result for ``number`` or None."""
        ...

    def save_enrichment(self, result: EnrichmentResult) -> None:
        """Persist an enrichment result."""
        ...


@runtime_checkable
class PhoneEnrichmentProvider(Protocol):
    """A single source of phone-number enrichment signal.

    The engine runs all configured providers and aggregates their results;
    providers never know about each other. Returning None means "no signal for
    this number." Paid providers fetch credentials from a ``SecretStore`` by name
    inside :meth:`enrich` and return None (no network call) when a key is absent.
    """

    MANIFEST: ProviderManifest

    def enrich(
        self,
        number: str,
        context_messages: list[str],
        now: datetime,
    ) -> EnrichmentResult | None:
        """Return an EnrichmentResult for ``number``, or None if no signal."""
        ...
