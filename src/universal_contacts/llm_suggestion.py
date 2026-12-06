"""Optional, flag-gated LLM merge-candidate suggestion (architecture v2 N7).

The LLM may **propose** candidate pairs the deterministic blockers (token + phonetic) miss. It
never **resolves**: proposals are queued into the SAME ``merge_candidates`` review queue and flow
through the existing corroborator gate (``run_deep_dive``: merge only when *allowed AND
corroborated AND the LLM did not veto*) and the owner-confirmation bridge. This module only adds a
candidate *source* — off by default — plus provenance. No merge decision is made here.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from universal_contacts import merge as merge_ops
from universal_contacts import storage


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
    LLM rationale (and ``source_run_id`` when produced by a perceiver) for audit; it is QUEUED
    only — merging still requires the deterministic corroborator gate or owner confirmation.
    """
    if not enabled:
        return []

    queued: list[str] = []
    for pair in proposer(conn):
        reasons: dict[str, object] = {
            "source": "llm",
            "rationale": pair.rationale,
            "llm_confidence": pair.confidence,
        }
        if source_run_id is not None:
            reasons["source_run_id"] = source_run_id
        inserted = merge_ops.queue_merge_candidate(
            conn,
            pair.a_canonical_id,
            pair.b_canonical_id,
            pair.confidence,
            reasons,
            now,
        )
        if not inserted:
            continue  # pair already queued — idempotent, no duplicate suggestion
        candidate_id = _candidate_id_for_pair(conn, pair.a_canonical_id, pair.b_canonical_id)
        if candidate_id is not None:
            storage.append_candidate_evidence(
                conn,
                candidate_id,
                {
                    "source": "llm",
                    "rationale": pair.rationale,
                    "ts": now,
                    "source_run_id": source_run_id,
                },
                pair.confidence,
            )
            queued.append(candidate_id)
    return queued


def _candidate_id_for_pair(conn: sqlite3.Connection, a: str, b: str) -> str | None:
    row = conn.execute(
        "SELECT id FROM merge_candidates "
        "WHERE (a_canonical_id = ? AND b_canonical_id = ?) "
        "OR (a_canonical_id = ? AND b_canonical_id = ?) "
        "ORDER BY created_at DESC LIMIT 1",
        (a, b, b, a),
    ).fetchone()
    return str(row[0]) if row else None
