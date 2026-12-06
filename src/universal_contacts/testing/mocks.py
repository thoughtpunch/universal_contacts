"""Mock implementations of the universal_contacts Protocols.

All mocks are stateless between instantiations (fresh state on __init__).
Use these in tests — never in production code.

Usage:
    from universal_contacts.testing.mocks import MockPersonResolver, MockLLMProvider, MockHTTPClient
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from datetime import UTC, datetime
from typing import Any

from universal_contacts.schemas.evidence import IdentitySignal, PersonObservation, RelationshipEvidence
from universal_contacts.schemas.identity import (
    IdentifierType,
    PersonSummary,
    RawIdentifier,
)
from universal_contacts.schemas.ids import CanonicalID
from universal_contacts.schemas.llm import LLMResult, LLMUsageStats, StreamChunk
from universal_contacts.schemas.errors import UniversalContactsError
from universal_contacts.schemas.health import IssueSeverity, IssueType



class TestingError(UniversalContactsError):
    """A test double was used in a way its configuration forbids."""

    __test__ = False  # not a pytest test class


# ── Protocol mocks ─────────────────────────────────────────────────────────

_MOCK_NOW = datetime(2026, 5, 11, 9, 0, 0, tzinfo=UTC)

_MOCK_PEOPLE: dict[str, tuple[CanonicalID, str]] = {
    "alice@example.com": (CanonicalID.new(), "Alice Example"),
    "bob@example.com": (CanonicalID.new(), "Bob Example"),
    "carol@testcorp.internal": (CanonicalID.new(), "Carol Test"),
    "dave@testcorp.internal": (CanonicalID.new(), "Dave Test"),
    "eve@example.com": (CanonicalID.new(), "Eve Example"),
}


def _make_person_summary(email: str, cid: CanonicalID, name: str) -> PersonSummary:
    return PersonSummary(
        canonical_id=cid,
        preferred_name=name,
        identifiers=[
            RawIdentifier(
                identifier_type=IdentifierType.email,
                value=email,
                source="mock",
                observed_at=_MOCK_NOW,
            ),
        ],
    )


class MockPersonResolver:
    """Mock PersonResolver Protocol implementation.

    Pre-seeded with 5 canonical person entries.
    resolve() returns deterministic CanonicalID results by email identifier value.
    """

    def __init__(self) -> None:
        self._by_value: dict[str, CanonicalID] = {
            email: cid for email, (cid, _) in _MOCK_PEOPLE.items()
        }
        self._summaries: dict[str, PersonSummary] = {
            str(cid.value): _make_person_summary(email, cid, name)
            for email, (cid, name) in _MOCK_PEOPLE.items()
        }

    def resolve(self, identifier: RawIdentifier) -> CanonicalID | None:
        return self._by_value.get(identifier.value)

    def resolve_batch(self, identifiers: list[RawIdentifier]) -> dict[str, CanonicalID]:
        result: dict[str, CanonicalID] = {}
        for ident in identifiers:
            cid = self._by_value.get(ident.value)
            if cid is not None:
                result[ident.value] = cid
        return result

    def get_person(self, canonical_id: CanonicalID) -> PersonSummary | None:
        return self._summaries.get(str(canonical_id.value))

    def get_all_known(self) -> list[PersonSummary]:
        return list(self._summaries.values())

    def search(self, query: str, limit: int = 10) -> list[PersonSummary]:
        """Fuzzy name search — case-insensitive substring match against preferred_name."""
        q = query.lower()
        results = [
            s
            for s in self._summaries.values()
            if q in s.preferred_name.lower()
            or any(q in ident.value.lower() for ident in s.identifiers)
        ]
        return results[:limit]

    # person-forget predicate (RZI-022) — part of the runtime-checkable PersonResolver Protocol.
    def is_forgotten(self, canonical_id: CanonicalID) -> bool:
        return False

    def forgotten_ids(self) -> frozenset[CanonicalID]:
        return frozenset()

    def is_forgotten_identifier(self, identifier: RawIdentifier) -> bool:
        return False

    def get_forgotten(self) -> list[Any]:
        return []


class MockIdentitySink:
    """Mock IdentitySink — records all assert_identities calls, returns stub CanonicalIDs."""

    def __init__(self) -> None:
        self.calls: list[list[IdentitySignal]] = []

    def assert_identities(self, signals: list[IdentitySignal]) -> list[CanonicalID]:
        self.calls.append(signals)
        return [CanonicalID.new() for _ in signals]

    @property
    def all_signals(self) -> list[IdentitySignal]:
        """Flattened list of every signal submitted across all calls."""
        return [sig for batch in self.calls for sig in batch]


class MockEvidenceSink:
    """Mock EvidenceSink — records all submit calls."""

    def __init__(self) -> None:
        self.evidence_calls: list[list[RelationshipEvidence]] = []
        self.observation_calls: list[list[PersonObservation]] = []

    def submit_evidence(self, evidence: list[RelationshipEvidence]) -> None:
        self.evidence_calls.append(evidence)

    def submit_person_observations(self, observations: list[PersonObservation]) -> None:
        self.observation_calls.append(observations)

    def reconcile_day_aggregates(self, day_anchor: datetime, keep_ids: list[CanonicalID]) -> int:
        """Protocol conformance stub — the mock retracts nothing."""
        return 0


class MockLLMProvider:
    """Mock LLMProvider — returns canned responses.

    Set responses via: mock_llm.responses["my prompt prefix"] = "response text"
    Or use strict=True to raise on unexpected prompts.

    complete() is async per the LLMProvider Protocol.
    """

    def __init__(
        self,
        responses: dict[str, Any] | None = None,
        strict: bool = False,
    ) -> None:
        self.responses: dict[str, Any] = responses or {}
        self.strict = strict
        self.calls: list[dict[str, Any]] = []

    @property
    def provider_name(self) -> str:
        return "mock"

    def available(self) -> bool:
        return True

    async def complete(self, prompt: str, **kwargs: Any) -> str:
        self.calls.append({"prompt": prompt, **kwargs})
        for key, response in self.responses.items():
            if key in prompt:
                return str(response)
        if self.strict:
            raise TestingError(f"MockLLMProvider: unexpected prompt (strict mode): {prompt[:100]!r}")
        return ""

    async def complete_structured(self, prompt: str, schema: Any, **kwargs: Any) -> LLMResult[Any]:
        """Async structured output matching the real LLMProvider protocol shape.

        Returns an ``LLMResult`` whose ``.value`` is the validated ``schema`` instance —
        the same shape engines ``await`` and read ``.value`` from. (Historically this was a
        *synchronous* helper returning a bare model; that protocol-shape mismatch is the root
        cause that forced ~18+ enrichment tests to re-roll their own async stub. Prefer the
        async :class:`FakeLLM` for new enrichment tests.)
        """
        self.calls.append({"prompt": prompt, "schema": schema, **kwargs})
        for key, response in self.responses.items():
            if key in prompt:
                value = schema.model_validate(response) if isinstance(response, dict) else response
                return mock_llm_result(value)
        if self.strict:
            raise TestingError(f"MockLLMProvider: unexpected prompt (strict mode): {prompt[:100]!r}")
        return mock_llm_result(schema.model_validate({}))


def mock_llm_result(payload: Any, *, cost_usd: float = 0.0) -> LLMResult[Any]:
    """Wrap a ``str`` or Pydantic model in a fully-populated :class:`LLMResult`.

    The canonical one-liner for any enrichment test that only cares about ``.value``. Uses an
    opaque ``quality_tier`` ("auto") and a backend-agnostic ``model``/``provider_name`` ("mock")
    so no LLM-backend name leaks (LLM-backend opacity preserved).
    """
    return LLMResult(
        value=payload,
        model="mock",
        provider_name="mock",
        quality_tier="auto",
        latency_ms=0.0,
        prompt_tokens=0,
        response_tokens=0,
        cost_usd=cost_usd,
        was_fallback=False,
        fallback_reason=None,
    )


class FakeLLM:
    """Async fake LLMProvider matching the REAL ``universal_contacts.schemas.protocols.LLMProvider`` shape.

    Construct it with the value(s) it should return, then inject it where an engine expects an
    ``LLMProvider``:

        FakeLLM(text="raw response")          # await complete(...) -> LLMResult[str]
        FakeLLM(text=["first", "second"])     # sequential complete() calls
        FakeLLM(structured=Schema(...))       # await complete_structured(...) -> LLMResult[Schema]
        FakeLLM(structured=[m1, m2])          # sequential complete_structured() calls

    ``complete`` / ``complete_structured`` are ``async`` and return an ``LLMResult`` whose
    ``.value`` is the configured payload — exactly what engines ``await`` and read ``.value`` from.
    This matches the real protocol so the shared mock can't drift back into the sync trap that
    forced every enrichment test to re-roll its own stub. Every call is recorded in ``.calls`` for
    assertions.
    """

    def __init__(
        self,
        *,
        text: str | list[str] | None = None,
        structured: Any | list[Any] | None = None,
        cost_usd: float = 0.0,
        is_available: bool = True,
    ) -> None:
        self._text = text
        self._structured = structured
        self._cost_usd = cost_usd
        self._is_available = is_available
        self._text_idx = 0
        self._structured_idx = 0
        self.calls: list[dict[str, Any]] = []

    @property
    def provider_name(self) -> str:
        return "fake"

    def available(self) -> bool:
        return self._is_available

    def _next(self, value: Any, attr: str) -> Any:
        if isinstance(value, list):
            idx = getattr(self, attr)
            chosen = value[min(idx, len(value) - 1)] if value else None
            setattr(self, attr, idx + 1)
            return chosen
        return value

    async def complete(
        self, prompt: str, *, system: str | None = None, **kwargs: Any
    ) -> LLMResult[str]:
        self.calls.append({"method": "complete", "prompt": prompt, "system": system, **kwargs})
        text = self._next(self._text, "_text_idx")
        return mock_llm_result("" if text is None else text, cost_usd=self._cost_usd)

    async def complete_structured(
        self,
        prompt: str,
        schema: Any,
        max_retries: int = 2,
        *,
        system: str | None = None,
        **kwargs: Any,
    ) -> LLMResult[Any]:
        self.calls.append(
            {"method": "complete_structured", "prompt": prompt, "schema": schema, **kwargs}
        )
        value = self._next(self._structured, "_structured_idx")
        if value is None:
            raise TestingError(
                "FakeLLM.complete_structured called but no `structured=` value was configured"
            )
        return mock_llm_result(value, cost_usd=self._cost_usd)

    def stream(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        **kwargs: Any,
    ) -> AsyncGenerator[StreamChunk, None]:
        async def _empty() -> AsyncGenerator[StreamChunk, None]:
            chunks: tuple[StreamChunk, ...] = ()
            for chunk in chunks:
                yield chunk

        return _empty()

    def usage_stats(self) -> LLMUsageStats:
        return LLMUsageStats(
            total_calls=len(self.calls),
            total_tokens_in=0,
            total_tokens_out=0,
            estimated_cost_usd=0.0,
            total_latency_ms=0.0,
            cache_hits=0,
        )

    def batch_size_for(self, task_type: str, default: int) -> int:
        return default

    @property
    def max_tokens_per_item(self) -> int:
        return 100_000


class MockSecretStore:
    """Mock SecretStore — in-memory dict with common test keys pre-seeded."""

    def __init__(self) -> None:
        self._store: dict[str, str] = {
            "ANTHROPIC_API_KEY": "sk-test-anthropic",
            "GOOGLE_CALENDAR_OAUTH_TOKEN": "test-oauth-token",
            "SLACK_TOKEN": "xoxb-test",
        }

    def get(self, key: str) -> str | None:
        return self._store.get(key)

    def set(self, key: str, value: str) -> None:
        self._store[key] = value

    def delete(self, key: str) -> None:
        self._store.pop(key, None)


class RecordedIssue:
    """One issue captured by :class:`RecordingHealthSink`."""

    def __init__(
        self,
        issue_id: str,
        engine: str,
        issue_type: IssueType,
        severity: IssueSeverity,
        description: str,
        source: str | None,
        entity_canonical_id: str | None,
        idempotency_key: str,
    ) -> None:
        self.id = issue_id
        self.engine = engine
        self.issue_type = issue_type
        self.severity = severity
        self.description = description
        self.source = source
        self.entity_canonical_id = entity_canonical_id
        self.idempotency_key = idempotency_key
        self.occurrence_count = 1


class RecordingHealthSink:
    """In-memory ``HealthSink``: records reported issues, de-duplicated by idempotency key.

    Mirrors the dedup rule of the persistent ledger this replaces in tests: a repeat
    report of the same open issue class bumps ``occurrence_count`` instead of appending.
    """

    def __init__(self) -> None:
        self._issues: dict[str, RecordedIssue] = {}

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
        key = (
            idempotency_key or f"{engine}:{issue_type.value}:{entity_canonical_id or source or ''}"
        )
        existing = self._issues.get(key)
        if existing is not None:
            existing.occurrence_count += 1
            return existing.id
        issue = RecordedIssue(
            f"issue-{len(self._issues) + 1}",
            engine,
            issue_type,
            severity,
            description,
            source,
            entity_canonical_id,
            key,
        )
        self._issues[key] = issue
        return issue.id

    def get_open_issues(self, limit: int = 100) -> list[RecordedIssue]:
        return list(self._issues.values())[:limit]
