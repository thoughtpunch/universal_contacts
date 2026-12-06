"""LLM shared types: LLMResult, LLMUsageStats, LLMJudgment, batch_extract, and TypeVar T."""

from __future__ import annotations

import asyncio
import dataclasses
import json
import logging
import re
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, Literal, TypedDict, TypeVar

from pydantic import BaseModel, RootModel

if TYPE_CHECKING:
    from universal_contacts.schemas.protocols import LLMProvider

_logger = logging.getLogger("universal_contacts.llm.batch")

_OVERSIZED_TOKEN_THRESHOLD = 500  # len(text) // 4 > this → solo call


# ── Streaming chunk types ─────────────────────────────────────────────────────


class TokenChunk(TypedDict):
    """A text token yielded during streaming."""

    type: Literal["token"]
    content: str


class ThinkingChunk(TypedDict):
    """An extended-thinking token yielded during streaming."""

    type: Literal["thinking"]
    content: str


class ToolCallChunk(TypedDict):
    """A fully assembled tool call yielded when finish_reason is tool_calls."""

    type: Literal["tool_call"]
    call_id: str
    name: str
    args: dict[str, Any]


StreamChunk = TokenChunk | ThinkingChunk | ToolCallChunk
"""Union of all chunk types yielded by LLMProvider.stream()."""


@dataclasses.dataclass(frozen=True)
class LLMResult[T]:
    """Full provenance of a single LLM call.

    value         — the actual response (str or structured Pydantic model)
    model         — model string that produced the result (e.g. "apple_fm",  # noqa: E007
                    "claude-haiku-4-5")
    provider_name — provider identifier (e.g. "apple_fm",  # noqa: E007
                    "litellm/claude-haiku-4-5-20251001")  # noqa: E007
    quality_tier  — opaque tier: "lightweight" | "standard" | "deep" | "auto"
    latency_ms    — wall-clock time for the call
    prompt_tokens — input token count (approximate for FM: len(prompt) // 4)
    response_tokens — output token count (approximate for FM: len(text) // 4)
    cost_usd      — estimated cost; 0.0 for on-device models
    was_fallback  — True if the primary provider failed and a fallback was used instead
    fallback_reason — error message from the failed primary provider; None if not a fallback
    """

    value: T
    model: str
    provider_name: str
    quality_tier: str
    latency_ms: float
    prompt_tokens: int
    response_tokens: int
    cost_usd: float
    was_fallback: bool
    fallback_reason: str | None
    token_count_method: str = "len_estimate"


@dataclasses.dataclass
class LLMJudgment[J]:
    """Structured result wrapper for any FM-powered judgment.

    result       — the typed judgment value (bool, str, etc.)
    confidence   — model confidence in [0.0, 1.0]
    reasoning    — human-readable explanation from the model
    fallback_used — True when the LLM call failed and a heuristic was used instead
    """

    result: J
    confidence: float
    reasoning: str
    fallback_used: bool


@dataclasses.dataclass
class LLMUsageStats:
    """Accumulated usage statistics for an LLM provider."""

    total_calls: int
    total_tokens_in: int
    total_tokens_out: int
    estimated_cost_usd: float
    total_latency_ms: float
    cache_hits: int


T = TypeVar("T", bound=BaseModel)


def strip_markdown_fences(raw: str) -> str:
    """Strip leading/trailing markdown code fences from an LLM response.

    Apple FM and some small models wrap JSON in ```json...``` blocks.
    This function strips those fences so json.loads() can parse the result.
    """
    clean = raw.strip()
    if clean.startswith("```"):
        lines = clean.splitlines()
        clean = "\n".join(lines[1:])
        if clean.rstrip().endswith("```"):
            clean = "\n".join(clean.rstrip().splitlines()[:-1])
    return clean


def call_llm_sync(
    coro: Any,
    timeout_seconds: float = 30.0,
    on_error: Callable[[Exception], None] | None = None,
) -> Any | None:
    """Run an async LLM coroutine synchronously with a timeout.

    Returns None on any failure (timeout, exception, cancelled).
    """
    import concurrent.futures

    def _run() -> Any:
        return asyncio.run(asyncio.wait_for(coro, timeout=timeout_seconds))

    try:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None

        if loop is not None and loop.is_running():
            with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                future = pool.submit(_run)
                return future.result(timeout=timeout_seconds + 1.0)
        return _run()
    except Exception as exc:  # noqa: E002  async bridge is best-effort — caller treats None as unavailable
        if on_error is not None:
            on_error(exc)
        return None


class BatchResult(RootModel[list[Any]]):
    """JSON array wrapper for a batch LLM response.

    Use ``BatchResult.model_validate_json(raw)`` to parse.
    Access the list via ``.root``.
    """


def batch_extract[T, R: BaseModel](
    llm: LLMProvider,
    items: list[T],
    build_item_prompt: Callable[[T], str],
    system_prompt: str,
    result_schema: type[R],
    batch_size: int,
    task_type: str = "batch-extraction",
    timeout_seconds: float = 60.0,
    max_tokens_per_item: int = _OVERSIZED_TOKEN_THRESHOLD,
) -> list[R | None]:
    """Extract structured results from a list of items using batched LLM calls.

    Groups items into chunks of ``batch_size`` and sends each chunk in one LLM call.
    Items whose prompt text exceeds ``max_tokens_per_item`` tokens
    (``len(text) // 4``) are sent solo.
    Parse failures for a chunk set all items in that chunk to None.

    Returns ``list[R | None]`` in the same order as ``items``.
    """
    if not items:
        return []

    results: list[R | None] = [None] * len(items)
    chunk: list[tuple[int, str]] = []
    batch_index = 0

    def _flush() -> None:
        nonlocal batch_index
        if not chunk:
            return
        _run_batch(
            llm,
            list(chunk),
            system_prompt,
            result_schema,
            task_type,
            timeout_seconds,
            results,
            batch_index=batch_index,
            batch_size_config=batch_size,
            max_tokens_per_item=max_tokens_per_item,
        )
        batch_index += 1
        chunk.clear()

    for i, item in enumerate(items):
        text = build_item_prompt(item)
        if len(text) // 4 > max_tokens_per_item:
            _flush()
            _run_batch(
                llm,
                [(i, text)],
                system_prompt,
                result_schema,
                task_type,
                timeout_seconds,
                results,
                batch_index=batch_index,
                batch_size_config=1,
                max_tokens_per_item=max_tokens_per_item,
            )
            batch_index += 1
        else:
            chunk.append((i, text))
            if len(chunk) >= batch_size:
                _flush()

    _flush()
    return results


def _parse_batch_array(clean: str) -> tuple[list[Any] | None, str]:
    """Parse a batch JSON array, trying strict first then a lenient repair.

    Returns ``(array, method)`` where ``method`` is ``"strict"``, ``"repaired"``,
    or ``""`` on failure. Before this repair, any whole-array parse failure dropped
    every item in the batch to None (~10% silent loss observed in smoke testing).
    The repair isolates the outermost ``[...]`` slice and strips trailing commas —
    enough to recover the common LLM slips (leading prose, a stray trailing comma,
    fence remnants) without masking genuinely malformed output.
    """
    try:
        return BatchResult.model_validate_json(clean).root, "strict"
    except Exception:  # noqa: E002 — fall through to lenient repair
        pass
    start = clean.find("[")
    end = clean.rfind("]")
    if start == -1 or end == -1 or end <= start:
        return None, ""
    candidate = re.sub(r",(\s*[\]}])", r"\1", clean[start : end + 1])
    try:
        parsed = json.loads(candidate)
    except Exception:  # noqa: E002 — repair failed; caller logs and drops the batch
        return None, ""
    return (parsed, "repaired") if isinstance(parsed, list) else (None, "")


def _run_batch(
    llm: LLMProvider,
    indexed_items: list[tuple[int, str]],
    system_prompt: str,
    result_schema: type[Any],
    task_type: str,
    timeout_seconds: float,
    results: list[Any],
    batch_index: int = 0,
    batch_size_config: int = 1,
    max_tokens_per_item: int = _OVERSIZED_TOKEN_THRESHOLD,
) -> None:
    """Send one batch to the LLM and write results into ``results`` in-place."""
    n = len(indexed_items)
    items_text = "\n\n".join(
        f"--- Item {j + 1} ---\n{text}" for j, (_, text) in enumerate(indexed_items)
    )
    # The stable per-task template (system_prompt) is passed as the cacheable system
    # prefix; only the variable item content and the count instruction go in the user
    # block. This is what lets the template be served from the prefix cache across a batch.
    user_body = (
        f"Return a JSON array of exactly {n} object(s), one per input item, "
        f"in the same order. Use null for items with no findings.\n\n" + items_text
    )

    llm_result = call_llm_sync(
        llm.complete(
            user_body,
            system=system_prompt,
            task_type=task_type,
            _batch_index=batch_index,
            _n_items=n,
            _batch_size_config=batch_size_config,
            _max_tokens_per_item=max_tokens_per_item,
        ),
        timeout_seconds=timeout_seconds,
    )

    if llm_result is None:
        _logger.warning(
            "batch_extract_no_response",
            extra={"task_type": task_type, "batch_size": n},
        )
        return

    raw: str = llm_result.value
    clean = strip_markdown_fences(raw)

    array, method = _parse_batch_array(clean)
    if array is None:
        _logger.warning(
            "batch_extract_parse_failed",
            extra={
                "task_type": task_type,
                "batch_size": n,
                "batch_index": batch_index,
                "first_orig_idx": indexed_items[0][0],
                "recovered": False,
                "raw_preview": raw[:200],
            },
        )
        return
    if method == "repaired":
        _logger.info(
            "batch_extract_parse_repaired",
            extra={
                "task_type": task_type,
                "batch_size": n,
                "batch_index": batch_index,
            },
        )

    for j, (orig_idx, _) in enumerate(indexed_items):
        if j >= len(array):
            break
        elem = array[j]
        if elem is None:
            continue
        try:
            results[orig_idx] = result_schema.model_validate(elem)
        except Exception:
            _logger.debug(
                "batch_extract_item_invalid",
                extra={"batch_pos": j, "orig_idx": orig_idx},
            )
