"""The shared test doubles conform to the Protocols they stand in for and behave as documented."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

import pytest
from pydantic import BaseModel

from universal_contacts.schemas.health import IssueSeverity, IssueType
from universal_contacts.schemas.protocols import (
    EvidenceSink,
    HealthSink,
    IdentitySink,
    LLMProvider,
)
from universal_contacts.testing.factories import make_identity_signal
from universal_contacts.testing.mocks import (
    FakeLLM,
    MockEvidenceSink,
    MockIdentitySink,
    RecordingHealthSink,
    TestingError,
)

NOW = datetime(2026, 1, 1, tzinfo=UTC)

pytestmark = pytest.mark.unit


class _Shape(BaseModel):
    name: str


def test_identity_sink_records_batches_and_flattens() -> None:
    sink = MockIdentitySink()
    assert isinstance(sink, IdentitySink)
    first, second = make_identity_signal(), make_identity_signal()
    ids = sink.assert_identities([first])
    sink.assert_identities([second])
    assert len(ids) == 1
    assert sink.all_signals == [first, second]


def test_evidence_sink_records_and_retracts_nothing() -> None:
    sink = MockEvidenceSink()
    assert isinstance(sink, EvidenceSink)
    sink.submit_evidence([])
    sink.submit_person_observations([])
    assert sink.evidence_calls == [[]]
    assert sink.observation_calls == [[]]
    assert sink.reconcile_day_aggregates(NOW, []) == 0


def test_fake_llm_text_sequence_repeats_last_value() -> None:
    llm = FakeLLM(text=["first", "second"], cost_usd=0.25)
    assert isinstance(llm, LLMProvider)
    assert llm.provider_name == "fake"
    assert llm.available() is True
    values = [asyncio.run(llm.complete("p", system="s")).value for _ in range(3)]
    assert values == ["first", "second", "second"]
    assert asyncio.run(llm.complete("p")).cost_usd == 0.25
    assert llm.calls[0] == {"method": "complete", "prompt": "p", "system": "s"}


def test_fake_llm_empty_list_and_unset_text_return_empty_string() -> None:
    assert asyncio.run(FakeLLM(text=[]).complete("p")).value == ""
    assert asyncio.run(FakeLLM().complete("p")).value == ""


def test_fake_llm_structured_values_and_unconfigured_error() -> None:
    llm = FakeLLM(structured=[_Shape(name="a"), _Shape(name="b")])
    first = asyncio.run(llm.complete_structured("p", _Shape))
    second = asyncio.run(llm.complete_structured("p", _Shape))
    assert (first.value.name, second.value.name) == ("a", "b")
    assert first.model == "mock" and first.quality_tier == "auto"

    single = FakeLLM(structured=_Shape(name="only"))
    assert asyncio.run(single.complete_structured("p", _Shape)).value.name == "only"

    with pytest.raises(TestingError, match="no `structured=` value"):
        asyncio.run(FakeLLM().complete_structured("p", _Shape))


def test_fake_llm_stream_usage_and_batching_contract() -> None:
    llm = FakeLLM(text="x", is_available=False)
    assert llm.available() is False
    asyncio.run(llm.complete("p"))

    async def _drain() -> list[object]:
        return [chunk async for chunk in llm.stream([{"role": "user", "content": "hi"}])]

    assert asyncio.run(_drain()) == []

    chunk = {"type": "token", "content": "hi"}
    replaying = FakeLLM(stream_chunks=(chunk,))  # type: ignore[arg-type]

    async def _drain_replay() -> list[object]:
        return [c async for c in replaying.stream([])]

    assert asyncio.run(_drain_replay()) == [chunk]
    stats = llm.usage_stats()
    assert stats.total_calls == 1
    assert stats.estimated_cost_usd == 0.0
    assert llm.batch_size_for("names", 7) == 7
    assert llm.max_tokens_per_item == 100_000


def test_recording_health_sink_dedupes_by_key() -> None:
    sink = RecordingHealthSink()
    assert isinstance(sink, HealthSink)
    issue_type = next(iter(IssueType))
    severity = next(iter(IssueSeverity))
    first = sink.report_issue("people", issue_type, severity, "d", source="contacts")
    again = sink.report_issue("people", issue_type, severity, "d", source="contacts")
    other = sink.report_issue(
        "people", issue_type, severity, "d", entity_canonical_id="c1", idempotency_key="k"
    )
    assert first == again != other
    issues = sink.get_open_issues()
    assert [i.occurrence_count for i in issues] == [2, 1]
    assert issues[0].idempotency_key == f"people:{issue_type.value}:contacts"
    assert sink.get_open_issues(limit=1) == issues[:1]
