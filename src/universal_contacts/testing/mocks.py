"""Mock implementations of the universal_contacts Protocols.

All mocks are stateless between instantiations (fresh state on __init__).
Use these in tests — never in production code.

Usage:
    from universal_contacts.testing.mocks import FakeLLM, MockIdentitySink, RecordingHealthSink
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from datetime import datetime
from typing import Any

from universal_contacts.schemas.errors import UniversalContactsError
from universal_contacts.schemas.evidence import (
    IdentitySignal,
    PersonObservation,
    RelationshipEvidence,
)
from universal_contacts.schemas.health import IssueSeverity, IssueType
from universal_contacts.schemas.ids import CanonicalID
from universal_contacts.schemas.llm import LLMResult, LLMUsageStats, StreamChunk


class TestingError(UniversalContactsError):
    """A test double was used in a way its configuration forbids."""

    __test__ = False  # not a pytest test class


# ── Protocol mocks ─────────────────────────────────────────────────────────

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
        stream_chunks: tuple[StreamChunk, ...] = (),
    ) -> None:
        self._text = text
        self._stream_chunks = stream_chunks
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
        chunks = self._stream_chunks

        async def _replay() -> AsyncGenerator[StreamChunk, None]:
            for chunk in chunks:
                yield chunk

        return _replay()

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
