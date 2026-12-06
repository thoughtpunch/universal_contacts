"""Chunked-commit proof for identity projection (first-run-critical-path D7).

Operation-count assertion, never a stopwatch: asserting a large batch of fresh identity
signals commits in ceil(n / PROJECTION_COMMIT_BATCH) + C transactions — not one per signal.
The commit count is observed via sqlite's own trace callback (COMMIT statements), so a future
regression to per-signal commits fails loudly regardless of machine speed.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from universal_contacts.engine import PROJECTION_COMMIT_BATCH, PeopleEngine
from universal_contacts.schemas.identity import IdentityName
from universal_contacts.testing.factories import make_identifier, make_identity_signal

pytestmark = pytest.mark.unit

NOW = datetime(2026, 9, 5, 12, 0, 0, tzinfo=UTC)


def _signals(n: int) -> list:
    out = []
    for i in range(n):
        out.append(
            make_identity_signal(
                [make_identifier(f"person{i}@example.com", observed_at=NOW)],
                co_occurrence_context=f"card {i}",
                display_name=IdentityName(value=f"Person {i}", source="test", confidence=0.9),
                observed_at=NOW,
            )
        )
    return out


def test_fresh_batch_commit_count_is_chunk_bounded() -> None:
    n = 400
    engine = PeopleEngine(db_path=":memory:", now=NOW)
    engine.initialize()
    conn = engine._conn_or_raise()

    commits = {"n": 0}

    def _trace(stmt: str) -> None:
        if stmt.strip().upper().startswith("COMMIT"):
            commits["n"] += 1

    conn.set_trace_callback(_trace)
    try:
        resolved = engine.assert_identities(_signals(n))
    finally:
        conn.set_trace_callback(None)

    assert len(resolved) == n
    expected_chunks = -(-n // PROJECTION_COMMIT_BATCH)  # ceil
    # chunks + the batch-scan txn + merge-candidate txn + small constant headroom
    assert commits["n"] <= expected_chunks + 4, (
        f"{commits['n']} commits for {n} signals — projection has regressed toward "
        f"per-signal commits (expected ≤ {expected_chunks + 4})"
    )
    # And it genuinely batched (not one giant txn hiding a different regression).
    assert commits["n"] >= expected_chunks


def test_replay_batch_is_all_cache_hits_with_constant_commits() -> None:
    n = 150
    engine = PeopleEngine(db_path=":memory:", now=NOW)
    engine.initialize()
    sigs = _signals(n)
    engine.assert_identities(sigs)

    conn = engine._conn_or_raise()
    commits = {"n": 0}

    def _trace(stmt: str) -> None:
        if stmt.strip().upper().startswith("COMMIT"):
            commits["n"] += 1

    conn.set_trace_callback(_trace)
    try:
        engine.assert_identities(sigs)
    finally:
        conn.set_trace_callback(None)

    counters = engine.last_replay_counters
    assert counters["hits"] == n  # replay cache: no resolver work at all
    assert commits["n"] <= 2  # the hit-stamp txn (+ headroom), never per-signal
