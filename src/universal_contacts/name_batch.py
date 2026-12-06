"""Lightweight, candidate-only person-name inference over batches of name-poor people.

This is the perception half of the perception-vs-canonicalization split for names: it asks the
injected opaque ``lightweight`` LLM tier to *propose* a display name for people whose canonical
name is still email/identifier-shaped, using only compact evidence (identifier features, display
variants, signature-derived name lines, short snippets). It emits **candidate** evidence only —
it NEVER writes a canonical ``preferred_name``. Deterministic projection (non-LLM corroboration)
or an explicit owner correction is the only path to canonical promotion.

The pass is bounded (100-500 items/run), fingerprinted (unchanged people are skipped with no LLM
call), and fail-closed (LLM unavailable / parse failure / low confidence → held work + aggregate
counts, never a fabricated name). Logs and returned summaries carry counts only — no raw emails,
prompt bodies, message bodies, signature text, or candidate names.
"""

from __future__ import annotations

import logging
import re
import sqlite3

from pydantic import BaseModel, ConfigDict, Field

from universal_contacts import storage
from universal_contacts.schemas.identity import is_opaque_identity_name
from universal_contacts.schemas.llm import batch_extract
from universal_contacts.schemas.name_inference import (
    EMAIL_FAMILY_IDENTIFIER_TYPES,
    LLM_NAME_INFERENCE_SOURCE,
    NAME_CANDIDATE_TASK_TYPE,
    NameCandidateBatchSummary,
    NameCandidateInput,
    clamp_batch_size,
)
from universal_contacts.schemas.protocols import LLMProvider

logger = logging.getLogger("universal_contacts.name_batch")

# Re-export for callers wiring the ingest trigger (engine.assert_identities).
__all__ = ["EMAIL_FAMILY_IDENTIFIER_TYPES", "NameCandidateResult", "run_name_inference_pass"]

# Minimum model confidence for a proposal to be stored as a pending candidate. Below this the
# item is treated as an abstain (held, never fabricated).
_MIN_CANDIDATE_CONFIDENCE = 0.5

# The stable per-task instruction template — passed as the cacheable ``system`` prefix so it is
# served from the provider's prefix cache across a batch. It names no backend/model (opacity).
NAME_CANDIDATE_SYSTEM_PROMPT = (
    "You infer a person's real display name from compact contact evidence. For each item, return "
    "an object with fields: candidate_name (the person's real name, or null if you cannot tell), "
    "confidence (0.0-1.0), rationale_code (one of: signature, display_variant, localpart, other), "
    "abstain_reason (short code when candidate_name is null). Use a real human name only when the "
    "evidence supports it; prefer null over guessing from a bare email local-part. Never invent a "
    "name. Return null for items with no usable evidence."
)

_NAME_RE = re.compile(r"[A-Za-z]")
_EMAIL_RE = re.compile(r"[^@\s]+@[^@\s]+")


class NameCandidateResult(BaseModel):
    """One parsed per-item LLM result (Tier-2 parsing DTO — tolerant of messy model output)."""

    model_config = ConfigDict(extra="ignore")

    candidate_name: str | None = Field(default=None)
    confidence: float = Field(default=0.0)
    evidence_ids: list[str] = Field(default_factory=list)
    rationale_code: str | None = Field(default=None)
    abstain_reason: str | None = Field(default=None)


def build_item_prompt(item: NameCandidateInput) -> str:
    """Build the compact, evidence-cited per-person context (never a raw message body)."""
    local_part = item.identifier_value.split("@", 1)[0] if "@" in item.identifier_value else ""
    domain = item.identifier_value.split("@", 1)[1] if "@" in item.identifier_value else ""
    lines = [
        f"email_local_part: {local_part}",
        f"email_domain_class: {'free' if _is_free_domain(domain) else 'org'}",
    ]
    if item.display_variants:
        lines.append("display_variants: " + "; ".join(item.display_variants[:6]))
    if item.signature_name_lines:
        lines.append("signature_name_lines: " + "; ".join(item.signature_name_lines[:4]))
    if item.summary_snippets:
        lines.append("summary_snippets: " + "; ".join(s[:120] for s in item.summary_snippets[:3]))
    return "\n".join(lines)


def _is_free_domain(domain: str) -> bool:
    from universal_contacts.schemas.name_utils import is_free_provider

    return bool(domain) and is_free_provider(f"x@{domain}")


def _is_valid_candidate_name(name: str) -> bool:
    stripped = name.strip()
    if len(stripped) < 2 or len(stripped) > 80:
        return False
    if not _NAME_RE.search(stripped):
        return False
    if _EMAIL_RE.search(stripped) or stripped.startswith("+"):
        return False
    return not is_opaque_identity_name(stripped)


def run_name_inference_pass(
    conn: sqlite3.Connection,
    llm: LLMProvider | None,
    now_iso: str,
    *,
    limit: int = 200,
    batch_size: int | None = None,
    dry_run: bool = False,
    run_id: str | None = None,
) -> NameCandidateBatchSummary:
    """Run one bounded name-candidate batch. Returns aggregate, PII-free counts.

    Selection → (enqueue backfill) → drain queued → lightweight batch LLM → candidate persist.
    Fail-closed: an unavailable tier or a parse failure holds work as pending and emits no name.
    """
    limit = clamp_batch_size(limit)
    effective_batch = clamp_batch_size(batch_size) if batch_size is not None else limit

    scanned = skipped_unchanged = 0
    inputs: list[NameCandidateInput]
    row_id_by_person: dict[str, str] = {}

    if dry_run:
        # Backfill scan only; never persist queue/candidate rows.
        inputs = storage.select_name_poor_candidates(conn, limit=limit)
    else:
        # Enqueue the current name-poor backlog (idempotent by fingerprint), then drain the queue.
        for candidate in storage.select_name_poor_candidates(conn, limit=limit):
            if storage.person_has_candidate_fingerprint(
                conn, candidate.canonical_id, candidate.fingerprint
            ):
                skipped_unchanged += 1
                continue
            storage.enqueue_name_candidate(
                conn,
                candidate.canonical_id,
                candidate.evidence_ids,
                candidate.fingerprint,
                now_iso,
                source=LLM_NAME_INFERENCE_SOURCE,
            )
        queued = storage.list_queued_name_candidates(conn, limit)
        row_id_by_person = {q["canonical_id"]: q["id"] for q in queued}
        inputs = storage.select_name_poor_candidates(
            conn, limit=limit, canonical_ids=[q["canonical_id"] for q in queued]
        )

    scanned = len(inputs)
    if scanned == 0:
        return NameCandidateBatchSummary(
            scanned=0, skipped_unchanged=skipped_unchanged, dry_run=dry_run
        )

    if llm is None or not llm.available():
        # Fail-closed: hold every item as pending lifecycle work; fabricate nothing.
        logger.info(
            "name_inference_held_llm_unavailable",
            extra={"scanned": scanned, "skipped_unchanged": skipped_unchanged},
        )
        return NameCandidateBatchSummary(
            scanned=scanned,
            skipped_unchanged=skipped_unchanged,
            pending=scanned,
            llm_unavailable=True,
            dry_run=dry_run,
        )

    results = batch_extract(
        llm,
        inputs,
        build_item_prompt,
        NAME_CANDIDATE_SYSTEM_PROMPT,
        NameCandidateResult,
        batch_size=effective_batch,
        task_type=NAME_CANDIDATE_TASK_TYPE,
    )

    candidates = abstained = parse_failed = errors = pending = 0
    for item, result in zip(inputs, results, strict=True):
        if result is None:
            parse_failed += 1  # malformed chunk — item held (row stays queued)
            continue
        name = (result.candidate_name or "").strip()
        is_hit = (
            bool(name)
            and result.confidence >= _MIN_CANDIDATE_CONFIDENCE
            and (_is_valid_candidate_name(name))
        )
        if is_hit:
            candidates += 1
            if not dry_run:
                row_id = row_id_by_person.get(item.canonical_id)
                if row_id is None:
                    errors += 1
                    continue
                storage.record_name_candidate_result(
                    conn,
                    row_id,
                    status="pending",
                    now=now_iso,
                    candidate_name=name,
                    confidence=float(result.confidence),
                    rationale_code=result.rationale_code,
                    run_id=run_id,
                )
                pending += 1
        else:
            abstained += 1
            if not dry_run:
                row_id = row_id_by_person.get(item.canonical_id)
                if row_id is not None:
                    storage.record_name_candidate_result(
                        conn,
                        row_id,
                        status="abstained",
                        now=now_iso,
                        abstain_reason=result.abstain_reason or "low_confidence",
                        run_id=run_id,
                    )

    if not dry_run:
        conn.commit()

    logger.info(
        "name_inference_pass_complete",
        extra={
            "scanned": scanned,
            "skipped_unchanged": skipped_unchanged,
            "candidates": candidates,
            "abstained": abstained,
            "parse_failed": parse_failed,
            "errors": errors,
            "pending": pending,
            "dry_run": dry_run,
        },
    )
    return NameCandidateBatchSummary(
        scanned=scanned,
        skipped_unchanged=skipped_unchanged,
        candidates=candidates,
        abstained=abstained,
        parse_failed=parse_failed,
        errors=errors,
        pending=pending,
        dry_run=dry_run,
    )
