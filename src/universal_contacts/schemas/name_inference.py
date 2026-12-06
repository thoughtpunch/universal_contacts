"""Typed contracts for the product-wired lightweight name-candidate batch pass.

The batch name-inference pass (``lightweight-name-inference-batches``) is a bounded,
candidate-only perception pass over existing person/email evidence. It never writes a
canonical ``preferred_name``: it emits *candidate* evidence that deterministic projection
(or an explicit owner correction) may later promote.

This module owns the cross-boundary vocabulary so ``universal-contacts`` (selection + persistence),
host applications (perceiver + mail-ingest queue), and the admin/product surfaces all agree on the
shape and the candidate *source* string. No concrete LLM backend is named here (RZI Third-Order):
callers request the opaque ``lightweight`` tier via the injected provider.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

# The canonical candidate *source* for LLM-inferred person names. Deterministic projection
# treats this source as candidate-only: repeated observations under it can NEVER promote a
# canonical preferred_name by count. Promotion needs non-LLM corroboration or owner correction.
LLM_NAME_INFERENCE_SOURCE = "llm-name-inference"

# The stable task id used consistently in config, logs, and budget accounting for the batch pass.
NAME_CANDIDATE_TASK_TYPE = "people-name-candidate-generation"

# Identifier types that make a person "email-backed" for name-inference eligibility.
EMAIL_FAMILY_IDENTIFIER_TYPES = ("email", "slack_email", "zoom_email", "calendar_email")

# Batch-size bounds for one run (spec: default 200, configurable within [100, 500]).
NAME_CANDIDATE_BATCH_MIN = 100
NAME_CANDIDATE_BATCH_MAX = 500
NAME_CANDIDATE_BATCH_DEFAULT = 200


class NameCandidateInput(BaseModel):
    """Compact, evidence-cited input for one name-poor person (Tier-1 cross-boundary model).

    Carries only the compact evidence needed for name inference — never raw message bodies.
    The ``fingerprint`` is derived from the stable identifier + evidence ids (not mutable
    display output) so an unchanged person is a no-op on rerun.
    """

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    canonical_id: str = Field(description="Existing canonical person id this candidate keys to.")
    identifier_type: str = Field(description="Email-family identifier type (e.g. 'email').")
    identifier_value: str = Field(description="The person's email-family identifier value.")
    source: str = Field(description="Provider/source that first observed this person.")
    first_observed_at: datetime = Field(description="First-observed timestamp for stable ordering.")
    evidence_ids: list[str] = Field(
        default_factory=list, description="Source evidence ids backing this person."
    )
    display_variants: list[str] = Field(
        default_factory=list, description="Compact display-name variants seen for this person."
    )
    signature_name_lines: list[str] = Field(
        default_factory=list, description="Signature-derived name lines (compact, not raw bodies)."
    )
    summary_snippets: list[str] = Field(
        default_factory=list,
        description="Short existing summaries/snippets when already available.",
    )
    fingerprint: str = Field(description="Stable input fingerprint over identifier + evidence ids.")


class NameCandidateBatchSummary(BaseModel):
    """Aggregate, PII-free counters for one batch run (the only thing logged/returned).

    Contains counts and opaque keys only — never a raw email, prompt body, message body,
    signature text, or candidate display name.
    """

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    scanned: int = Field(default=0, description="Eligible name-poor people examined.")
    skipped_unchanged: int = Field(
        default=0, description="People skipped by fingerprint (no new evidence)."
    )
    candidates: int = Field(default=0, description="Valid candidate names emitted.")
    abstained: int = Field(default=0, description="Items the model abstained on.")
    parse_failed: int = Field(default=0, description="Items lost to a malformed batch chunk.")
    errors: int = Field(default=0, description="Items that errored during processing.")
    pending: int = Field(default=0, description="Candidates now pending owner review.")
    promoted: int = Field(default=0, description="Candidates promoted (corroboration/owner).")
    llm_unavailable: bool = Field(
        default=False, description="True when the lightweight tier was unavailable (held work)."
    )
    dry_run: bool = Field(default=False, description="True when no candidate rows were persisted.")


def name_candidate_fingerprint(
    identifier_values: Iterable[str], evidence_ids: Iterable[str]
) -> str:
    """Stable fingerprint over a person's identifier(s) + backing evidence ids.

    Deliberately excludes mutable display output (names/summaries) so a rerun with unchanged
    inputs is a no-op. New evidence for a person yields a new fingerprint → a fresh candidate.
    """
    idents = "|".join(sorted({v.strip().lower() for v in identifier_values if v and v.strip()}))
    evidence = "|".join(sorted({e.strip() for e in evidence_ids if e and e.strip()}))
    digest = hashlib.sha256(f"{idents}#{evidence}".encode()).hexdigest()
    return digest[:16]


def clamp_batch_size(batch_size: int | None) -> int:
    """Clamp a requested batch size into the inclusive [100, 500] range (default 200)."""
    if batch_size is None:
        return NAME_CANDIDATE_BATCH_DEFAULT
    return max(NAME_CANDIDATE_BATCH_MIN, min(NAME_CANDIDATE_BATCH_MAX, batch_size))
