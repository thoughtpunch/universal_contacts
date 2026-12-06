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
from uuid import uuid4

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
        # The id is minted here (as merge.queue_merge_candidate does) so the evidence row can be
        # attached without re-querying for the candidate just inserted.
        candidate_id = str(uuid4())
        inserted = storage.insert_merge_candidate(
            conn,
            candidate_id,
            pair.a_canonical_id,
            pair.b_canonical_id,
            pair.confidence,
            reasons,
            now,
        )
        if not inserted:
            continue  # pair already queued — idempotent, no duplicate suggestion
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
