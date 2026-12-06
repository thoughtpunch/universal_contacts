"""Optional, flag-gated LLM merge-candidate suggestion (architecture v2 N7).

The LLM may **propose** candidate pairs the deterministic blockers miss. It never **resolves**
and its confidence never enters the score: every proposal is scored by the same probabilistic
matcher as any other pair (``resolution.queue_scored_pair``) and is queued only when the
deterministic evidence reaches the review threshold and no owner veto stands. This module only
adds a candidate *source* — off by default — plus provenance. No merge decision is made here.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from universal_contacts import resolution, storage


@dataclass(frozen=True)
class ProposedPair:
    """An LLM-proposed candidate pair (a suggestion, never a decision)."""

    a_canonical_id: str
    b_canonical_id: str
    confidence: float
    rationale: str


# The (LLM) source of candidate pairs — injected so the flag gates it and it is testable without
# naming or calling a concrete LLM backend here.
PairProposer = Callable[[sqlite3.Connection], Sequence[ProposedPair]]


def suggest_llm_candidates(
    conn: sqlite3.Connection,
    now: str,
    *,
    enabled: bool,
    proposer: PairProposer,
    source_run_id: str | None = None,
) -> list[str]:
    """Queue LLM-proposed merge candidates into the gated review queue. Off by default.

    Returns the ids of newly-queued candidates. When ``enabled`` is False this is a no-op
    (returns ``[]``) — candidate generation is off by default. Each queued candidate carries the
    scorer's explanation plus the LLM rationale (and ``source_run_id`` when produced by a
    perceiver) for audit; it is QUEUED only — merging still requires a hard identifier link or
    owner confirmation.
    """
    if not enabled:
        return []

    queued: list[str] = []
    context: resolution.MatchContext | None = None
    for pair in proposer(conn):
        if context is None:
            context = resolution.match_context(conn)
        extra: dict[str, object] = {
            "source": "llm",
            "rationale": pair.rationale,
            "llm_confidence": pair.confidence,
        }
        if source_run_id is not None:
            extra["source_run_id"] = source_run_id
        outcome = resolution.queue_scored_pair(
            conn,
            context,
            pair.a_canonical_id,
            pair.b_canonical_id,
            now,
            producer="llm_suggestion",
            extra=extra,
        )
        if outcome != "queued":
            # Already queued, vetoed, or the deterministic evidence does not earn review:
            # a model's opinion alone never puts a pair in front of the owner.
            continue
        candidate_id = _candidate_id_for_pair(conn, pair.a_canonical_id, pair.b_canonical_id)
        candidate = storage.get_merge_candidate(conn, candidate_id)
        storage.append_candidate_evidence(
            conn,
            candidate_id,
            {
                "source": "llm",
                "rationale": pair.rationale,
                "ts": now,
                "source_run_id": source_run_id,
            },
            candidate["score"],
        )
        queued.append(candidate_id)
    return queued


def _candidate_id_for_pair(conn: sqlite3.Connection, a: str, b: str) -> str:
    row = conn.execute(
        "SELECT id FROM merge_candidates WHERE canonical_pair_key = ?",
        (storage.canonical_pair_key(a, b),),
    ).fetchone()
    return str(row[0])
