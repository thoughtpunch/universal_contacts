"""``schemas.llm``: fence stripping, the sync bridge, and ``batch_extract`` batching/parsing."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import pytest
from pydantic import BaseModel

from universal_contacts.schemas.llm import (
    LLMResult,
    _parse_batch_array,
    batch_extract,
    call_llm_sync,
    strip_markdown_fences,
)


class _Name(BaseModel):
    name: str


def _result(value: str) -> LLMResult[str]:
    return LLMResult(
        value=value,
        model="m",
        provider_name="p",
        quality_tier="lightweight",
        latency_ms=1.0,
        prompt_tokens=1,
        response_tokens=1,
        cost_usd=0.0,
        was_fallback=False,
        fallback_reason=None,
    )


class _ScriptedLLM:
    """Returns one scripted raw response per ``complete`` call (``None`` → raise)."""

    def __init__(self, responses: list[str | None]) -> None:
        self.responses = responses
        self.prompts: list[tuple[str, dict[str, Any]]] = []

    async def complete(self, prompt: str, **kwargs: Any) -> LLMResult[str]:
        self.prompts.append((prompt, kwargs))
        raw = self.responses.pop(0)
        if raw is None:
            raise RuntimeError("model unavailable")
        return _result(raw)


@pytest.mark.unit
@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ('  [{"a": 1}]  ', '[{"a": 1}]'),
        ('```json\n[{"a": 1}]\n```', '[{"a": 1}]'),
        ('```\n[{"a": 1}]', '[{"a": 1}]'),
    ],
)
def test_strip_markdown_fences(raw: str, expected: str) -> None:
    assert strip_markdown_fences(raw) == expected


@pytest.mark.unit
def test_call_llm_sync_returns_value_and_reports_errors() -> None:
    async def ok() -> int:
        return 7

    async def boom() -> int:
        raise RuntimeError("nope")

    assert call_llm_sync(ok()) == 7
    errors: list[Exception] = []
    assert call_llm_sync(boom(), on_error=errors.append) is None
    assert [str(e) for e in errors] == ["nope"]
    # Without an error callback a failure is still reported as None (unavailable).
    assert call_llm_sync(boom()) is None


@pytest.mark.unit
def test_call_llm_sync_from_inside_a_running_loop_uses_a_worker_thread() -> None:
    async def ok() -> str:
        return "threaded"

    async def outer() -> Any:
        return call_llm_sync(ok())

    assert asyncio.run(outer()) == "threaded"


@pytest.mark.unit
def test_parse_batch_array_strict_repaired_and_failures() -> None:
    assert _parse_batch_array('[{"name": "Zorvex"}]') == ([{"name": "Zorvex"}], "strict")
    assert _parse_batch_array('Sure! [{"name": "Zorvex"},]') == ([{"name": "Zorvex"}], "repaired")
    assert _parse_batch_array("no array here") == (None, "")
    assert _parse_batch_array("] backwards [") == (None, "")
    assert _parse_batch_array("[not json at all]") == (None, "")
    assert _parse_batch_array('x [1] y {"k": [2]}') == (None, "")


@pytest.mark.unit
def test_batch_extract_empty_items_makes_no_call() -> None:
    llm = _ScriptedLLM([])
    assert batch_extract(llm, [], str, "sys", _Name, batch_size=2) == []
    assert llm.prompts == []


@pytest.mark.unit
def test_batch_extract_chunks_solos_oversized_and_maps_results(
    caplog: pytest.LogCaptureFixture,
) -> None:
    long_item = "x" * 40  # 40 // 4 = 10 tokens > max_tokens_per_item=5 → solo call
    items = ["a", "b", long_item, "c"]
    llm = _ScriptedLLM(
        [
            '```json\n[{"name": "Avelith"}, null]\n```',  # chunk [a, b]
            '[{"name": "Solo"}]',  # oversized item alone
            'here you go: [{"bad": 1},]',  # chunk [c] — repaired, but fails the schema
        ]
    )
    with caplog.at_level(logging.DEBUG, logger="universal_contacts.llm.batch"):
        out = batch_extract(
            llm, items, lambda s: s, "sys", _Name, batch_size=2, max_tokens_per_item=5
        )
    assert out == [_Name(name="Avelith"), None, _Name(name="Solo"), None]
    assert len(llm.prompts) == 3
    first_prompt, first_kwargs = llm.prompts[0]
    assert "exactly 2 object(s)" in first_prompt
    assert first_kwargs["system"] == "sys"
    assert llm.prompts[1][1]["_batch_size_config"] == 1
    messages = [r.getMessage() for r in caplog.records]
    assert "batch_extract_parse_repaired" in messages
    assert "batch_extract_item_invalid" in messages


@pytest.mark.unit
def test_batch_extract_drops_batch_on_no_response_parse_failure_or_short_array(
    caplog: pytest.LogCaptureFixture,
) -> None:
    llm = _ScriptedLLM([None, "total garbage", '[{"name": "Quillon"}]'])
    with caplog.at_level(logging.WARNING, logger="universal_contacts.llm.batch"):
        out = batch_extract(llm, ["a", "b", "c"], str, "sys", _Name, batch_size=1)
    assert out == [None, None, _Name(name="Quillon")]
    messages = [r.getMessage() for r in caplog.records]
    assert "batch_extract_no_response" in messages
    assert "batch_extract_parse_failed" in messages


@pytest.mark.unit
def test_batch_extract_short_array_leaves_trailing_items_none() -> None:
    llm = _ScriptedLLM(['[{"name": "Brenvik"}]'])
    out = batch_extract(llm, ["a", "b", "c"], str, "sys", _Name, batch_size=3)
    assert out == [_Name(name="Brenvik"), None, None]
