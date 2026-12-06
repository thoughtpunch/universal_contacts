"""The semantic-input digest (RZI-037): the ONE stable hash over a caller's semantic inputs.

Vendored from the host's work-ledger contract; only the digest survived — the people store's
identity-projection replay boundary is its sole consumer here.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any


def compute_semantic_input_digest(payload: dict[str, Any] | list[Any]) -> str:
    """The SINGLE home for the RZI-037 semantic-input digest (RZI-014 single ownership).

    A stable sha256 over the canonical JSON of the caller's *semantic* input payload — stable
    source item ids + output-determining content ONLY. Callers MUST NOT include volatile values
    (a last-sync timestamp, an ingest-run id, a checked/observed-at stamp): identical semantic
    inputs must yield a byte-identical digest across runs, or digest-triggered work re-fires
    forever (the exact failure RZI-037 clause 1 forbids).

    ``payload`` must already be JSON-ready (e.g. ``model.model_dump(mode="json")`` with volatile
    fields removed) — a non-serializable value raises loudly rather than being coerced, so a
    volatile ``datetime`` can never silently leak into the digest as ``str(dt)``.

    Do NOT re-implement this hash elsewhere — import it. Adopters: the identity projection
    replay boundary (``universal-contacts``), dirty-dyad marking (``the relationship consumer``), and the
    work-ledger ``data_digest`` producers.
    """
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
