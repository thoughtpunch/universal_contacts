"""Identifier resolution algorithms for PeopleEngine.

Pure functions (or thin helpers accepting conn) for:
- normalize_identifier: wraps normalization.normalize
- resolve_hard_keys: hard-key database lookup
- resolve_soft_matches: soft-key scoring, candidate queueing, merge decision
- attempt_name_only_merge: name-rarity-based merge attempt
- process_signal: main per-signal dispatch

review_threshold and auto_merge_threshold control the three-zone soft-merge path:
  score >= auto_merge_threshold            → merge immediately
  review_threshold <= score < threshold   → queue as pending merge_candidate
  score < review_threshold                → discard (create new / return first-seen)
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import sqlite3
from difflib import SequenceMatcher
from itertools import combinations
from typing import Any
from uuid import UUID, uuid4

import universal_contacts.merge as merge_ops
from universal_contacts import storage
from universal_contacts.name_frequency import full_name_expected_count
from universal_contacts.name_normalization import normalize_name_for_scoring
from universal_contacts.name_utils import best_preferred_name
from universal_contacts.normalization import normalize
from universal_contacts.schemas.evidence import IdentitySignal
from universal_contacts.schemas.identity import (
    MERGE_TIER,
    IdentifierType,
    IdentityNameKind,
    PersonSummary,
    RawIdentifier,
    is_opaque_identity_name,
)
from universal_contacts.schemas.ids import CanonicalID
from universal_contacts.schemas.llm import LLMJudgment, call_llm_sync
from universal_contacts.schemas.name_inference import (
    EMAIL_FAMILY_IDENTIFIER_TYPES,
    LLM_NAME_INFERENCE_SOURCE,
)
from universal_contacts.schemas.phonetic import phonetic_key
from universal_contacts.schemas.timestamps import iso_utc
from universal_contacts.scoring import score_name_only_merge, score_soft_merge

logger = logging.getLogger("universal_contacts")
_GREETING_NAME_SOURCE = "inferred-from-greeting"

# Lower bound of the review band: scores in [REVIEW_THRESHOLD, auto_merge_threshold) are queued.
REVIEW_THRESHOLD = 0.60

# Lower bound for logging to soft_match_log (below this, near-misses are silently ignored).
SOFT_LOG_THRESHOLD = 0.40

# FM is consulted when soft-merge score falls in [FM_DISAMBIGUATION_THRESHOLD,
# auto_merge_threshold).
FM_DISAMBIGUATION_THRESHOLD = 0.70

# FM result confidence must be >= this to act on it (merge or split).
FM_CONFIDENCE_THRESHOLD = 0.75

# Same rare full-name records with distinct strong identifiers are review candidates, never an
# automatic merge. Names above this expected-population count are too common to surface by name
# alone.
NAME_COLLISION_REVIEW_MAX_EXPECTED = 5000.0


# Deep-dive idempotency reuses the same 7-day backoff window as the FM disambiguation pattern.
DEEP_DIVE_BACKOFF_DAYS = 7


def _has_recent_deep_dive(evidence_log: list[dict[str, Any]], now: str) -> bool:
    """True when a ``deep_dive`` evidence entry exists within the backoff window (idempotency)."""
    import datetime as _dt

    for entry in evidence_log:
        if entry.get("kind") != "deep_dive":
            continue
        try:
            ts = _dt.datetime.fromisoformat(str(entry.get("ts", "")))
            age = _dt.datetime.fromisoformat(now) - ts
        except (ValueError, TypeError):
            continue
        if abs(age.total_seconds()) < DEEP_DIVE_BACKOFF_DAYS * 86400:
            return True
    return False


def run_deep_dive(
    conn: sqlite3.Connection,
    candidate_id: str,
    now: str,
    reader: Any | None = None,
    llm: Any = None,
    fts_available: bool = True,
) -> str:
    """Ambiguous-band per-person fan-out deep-dive (gap A) — EXTENDS ``disambiguate_with_fm``.

    Pulls the candidate pair's cross-source context (sphere + thread co-occurrence) through the
    injected ``RelationshipContextReader`` (NOT by opening another engine's DB, NOT via an LLM),
    optionally issues ONE LLM call for EVIDENCE + a recommendation, then the DETERMINISTIC resolver
    decides the gated merge: it merges ONLY when the relationship gate allows AND there is
    corroboration (shared contact IDs or a shared non-null sphere) — an LLM "merge" recommendation
    WITHOUT corroboration never merges (E11d). Idempotent via the 7-day ``evidence_log`` backoff;
    event-sourced via ``merge_log`` (and reversible via ``split_person``). Returns the outcome:
    ``merged`` | ``queued`` | ``skipped_backoff`` | ``skipped``.
    """
    candidate = storage.get_merge_candidate(conn, candidate_id)
    if candidate is None or candidate["status"] != "pending":
        return "skipped"

    log_row = conn.execute(
        "SELECT evidence_log FROM merge_candidates WHERE id = ?", (candidate_id,)
    ).fetchone()
    ev_log: list[dict[str, Any]] = json.loads(log_row[0]) if log_row and log_row[0] else []
    if _has_recent_deep_dive(ev_log, now):
        return "skipped_backoff"

    a_id, b_id = candidate["a_canonical_id"], candidate["b_canonical_id"]
    a_person = storage.get_person(conn, a_id)
    b_person = storage.get_person(conn, b_id)
    name_a = a_person["preferred_name"] if a_person else ""
    name_b = b_person["preferred_name"] if b_person else ""

    # Cross-source context via the reader (the data pull — no DB open, no LLM).
    has_identifier_link = bool(
        set(storage.get_apple_contact_ids(conn, a_id))
        & set(storage.get_apple_contact_ids(conn, b_id))
    )
    first_name_only = _first_name_only_match(name_a, name_b)
    allowed, reason = relationship_merge_allowed(
        reader,
        a_id,
        b_id,
        has_identifier_link=has_identifier_link,
        first_name_only=first_name_only,
    )
    same_sphere = False
    if reader is not None:
        sphere_a = reader.get_sphere(CanonicalID(value=UUID(a_id)))
        sphere_b = reader.get_sphere(CanonicalID(value=UUID(b_id)))
        same_sphere = sphere_a is not None and sphere_a == sphere_b
    corroborated = has_identifier_link or same_sphere

    # ONE optional LLM call — EVIDENCE + recommendation only; never the decision (E11d).
    llm_reco: bool | None = None
    if llm is not None and a_person is not None and b_person is not None:
        from universal_contacts.schemas.ids import CanonicalID as _CID

        a_summary = PersonSummary(
            canonical_id=_CID(value=UUID(a_id)), preferred_name=name_a, identifiers=[]
        )
        b_summary = PersonSummary(
            canonical_id=_CID(value=UUID(b_id)), preferred_name=name_b, identifiers=[]
        )
        llm_reco = disambiguate_with_fm(a_summary, b_summary, candidate["score"], llm).result

    # Deterministic gated decision: merge only when allowed AND corroborated AND the LLM (if any)
    # did not veto. An LLM merge-recommendation without corroboration does NOT merge.
    do_merge = allowed and corroborated and (llm_reco is not False)
    entry = {
        "ts": now,
        "kind": "deep_dive",
        "reason": reason,
        "corroborated": corroborated,
        "llm_reco": llm_reco,
        "allowed": allowed,
    }
    storage.append_candidate_evidence(conn, candidate_id, entry, candidate["score"])
    if do_merge:
        merge_ops.accept_merge(conn, candidate_id, "deep_dive", now, fts_available)
        return "merged"
    return "queued"


def _first_name_only_match(a_name: str, b_name: str) -> bool:
    """True when two names share a first token but have differing (or absent) last tokens.

    This is the E9 trap: a common first name shared across two people. Last names must NOT
    both be present and equal for this to be True.
    """
    pa = normalize_name_for_scoring(a_name).split()
    pb = normalize_name_for_scoring(b_name).split()
    if not pa or not pb or pa[0] != pb[0]:
        return False
    # First tokens match. Distinct iff last tokens are both present and equal.
    same_last = len(pa) >= 2 and len(pb) >= 2 and pa[-1] == pb[-1]
    return not same_last


def relationship_merge_allowed(
    reader: Any | None,
    id_a: str,
    id_b: str,
    *,
    has_identifier_link: bool,
    first_name_only: bool,
) -> tuple[bool, str]:
    """Decide whether two EXISTING canonicals may auto-merge given relationship-graph context.

    Encodes the E11d/E9 safety rules over the injected ``RelationshipContextReader`` (never by
    opening another engine's DB). Returns ``(allowed, reason)``:
      - a positive identifier link always allows;
      - same-thread / same-channel co-occurrence is NEGATIVE evidence → suppress;
      - a common-first-name pair across different spheres with no link is held distinct;
      - with no reader, degrades to allowed (the caller's own score/evidence gate still applies).
    Reader errors are NOT swallowed — they propagate (fail-fast), unlike the legacy direct-DB path.
    """
    if has_identifier_link:
        return (True, "identifier_link")
    if reader is None:
        return (True, "no_reader")
    if reader.share_thread(CanonicalID(value=UUID(id_a)), CanonicalID(value=UUID(id_b))):
        return (False, "co_occurrence_negative")
    if first_name_only:
        sphere_a = reader.get_sphere(CanonicalID(value=UUID(id_a)))
        sphere_b = reader.get_sphere(CanonicalID(value=UUID(id_b)))
        if sphere_a is not None and sphere_b is not None and sphere_a != sphere_b:
            return (False, "cross_sphere_first_name")
    return (True, "allowed")


def disambiguate_with_fm(
    a: PersonSummary,
    b: PersonSummary,
    score: float,
    llm: Any,
) -> LLMJudgment[bool]:
    """Ask the LLM whether two PersonSummary records represent the same person.

    Returns LLMJudgment[bool] where result=True means same person.
    fallback_used=True when the LLM call failed and a score heuristic was used.
    """
    from pydantic import BaseModel

    class _FMResponse(BaseModel):
        same_person: bool
        confidence: float
        reason: str = ""

    a_ids = ", ".join(f"{i.identifier_type.value}:{i.value}" for i in a.identifiers[:5])
    b_ids = ", ".join(f"{i.identifier_type.value}:{i.value}" for i in b.identifiers[:5])
    prompt = (
        f"Are these two contact records the same person?\n"
        f"Record A: name={a.preferred_name!r}, identifiers=[{a_ids}]\n"
        f"Record B: name={b.preferred_name!r}, identifiers=[{b_ids}]\n"
        f"Soft-match score: {score:.2f}\n"
        f'Return JSON: {{"same_person": bool, "confidence": 0.0-1.0, "reason": str}}'
    )
    _llm_result = call_llm_sync(
        llm.complete_structured(prompt, _FMResponse, task_type="person-disambiguation"),
        timeout_seconds=2.0,
    )
    response = _llm_result.value if _llm_result is not None else None
    if response is not None:
        return LLMJudgment(
            result=response.same_person,
            confidence=response.confidence,
            reasoning=response.reason,
            fallback_used=False,
        )
    return LLMJudgment(
        result=score >= FM_CONFIDENCE_THRESHOLD,
        confidence=score,
        reasoning="llm_timeout_or_error",
        fallback_used=True,
    )


def normalize_identifier(ident: RawIdentifier) -> str:
    """Normalize a single RawIdentifier value."""
    return normalize(ident)


def preferred_name_from_signal(signal: IdentitySignal) -> str:
    """Extract the best-effort preferred name from an IdentitySignal.

    Priority (when an email identifier is present):
    1. Typed display name/candidate (corrupt CN= values filtered)
    2. Raw email address as last resort (names are never fabricated from the email
       local-part; richer names come from display-name evidence + the batch candidate
       pass, never a corpus lookup)

    When no email identifier is present:
    1. Typed display name/geo label
    2. First identifier value
    """
    raw_name = _typed_name_value(signal)

    # Find first email-family identifier
    email: str | None = None
    for ident in signal.identifiers:
        if ident.identifier_type in (
            IdentifierType.email,
            IdentifierType.zoom_email,
            IdentifierType.slack_email,
            IdentifierType.calendar_email,
        ):
            email = ident.value
            break

    if email:
        # best_preferred_name: cleans raw_name first, infers from email if needed
        return best_preferred_name(raw_name, email)

    # No email — use raw context name if present, else first identifier value
    if raw_name:
        return raw_name
    return signal.identifiers[0].value if signal.identifiers else "Unknown"


def _typed_name_value(signal: IdentitySignal) -> str | None:
    if signal.display_name is None:
        return None
    if _is_greeting_name_candidate(signal):
        return None
    value = signal.display_name.value.strip()
    if value in ("Unknown Contact", "Unknown"):
        return None
    return value


_PHONE_RE = re.compile(r"^\+?[\d\s\-().]{7,}$")
_EMAIL_RE = re.compile(r"@")


def _is_valid_name_variant(name: str) -> bool:
    """Return True only if name is plausibly a human name, not a phone, email, or event title."""
    if not name or len(name) < 2 or len(name) > 80:
        return False
    if _PHONE_RE.match(name):
        return False
    if _EMAIL_RE.search(name):
        return False
    return any(c.isalpha() for c in name)


def _is_excluded_from_name_merge(name: str) -> bool:
    """Return True if this name should be excluded from the name-only merge path."""
    stripped = name.strip()
    if not stripped or len(stripped) < 4:
        return True
    norm = normalize_name_for_scoring(stripped)
    if not norm:
        return True
    parts = norm.split()
    if len(parts) < 2:
        return True
    first = parts[0]
    return bool(re.match(r"^[a-z]\.?$", first))


def _identifier_review_key(identifier: dict[str, Any]) -> tuple[str, str]:
    identifier_type = str(identifier.get("identifier_type") or "")
    normalized = str(identifier.get("normalized_value") or identifier.get("value") or "").lower()
    if identifier_type in storage._EMAIL_IDENTIFIER_TYPES:
        return ("email", normalized)
    return (identifier_type, normalized)


def _identifier_review_context(conn: sqlite3.Connection, canonical_id: str) -> list[dict[str, str]]:
    context: list[dict[str, str]] = []
    for identifier in storage.get_identifiers_for_canonical(conn, canonical_id):
        identifier_type = str(identifier.get("identifier_type") or "")
        normalized = str(
            identifier.get("normalized_value") or identifier.get("value") or ""
        ).lower()
        if not identifier_type or not normalized:
            continue
        digest = hashlib.sha256(f"{identifier_type}:{normalized}".encode()).hexdigest()[:12]
        context.append(
            {
                "identifier_type": identifier_type,
                "source": str(identifier.get("source") or ""),
                "fingerprint": digest,
            }
        )
    return sorted(
        context, key=lambda item: (item["identifier_type"], item["source"], item["fingerprint"])
    )


def _identifier_key_set(conn: sqlite3.Connection, canonical_id: str) -> set[tuple[str, str]]:
    return {
        _identifier_review_key(identifier)
        for identifier in storage.get_identifiers_for_canonical(conn, canonical_id)
    }


def _sources_for_review_context(context: list[dict[str, str]]) -> list[str]:
    return sorted({item["source"] for item in context if item["source"]})


def _name_collision_reasons(
    conn: sqlite3.Connection,
    a_canonical_id: str,
    b_canonical_id: str,
    a_name: str,
    b_name: str,
    score: float,
    breakdown: dict[str, float],
) -> dict[str, Any]:
    normalized_name = normalize_name_for_scoring(a_name).lower()
    a_identifiers = _identifier_review_context(conn, a_canonical_id)
    b_identifiers = _identifier_review_context(conn, b_canonical_id)
    a_sources = _sources_for_review_context(a_identifiers)
    b_sources = _sources_for_review_context(b_identifiers)
    return {
        "source": "deterministic_name_collision",
        "match_type": "rare_normalized_full_name",
        "normalized_name": normalized_name,
        "score": round(score, 6),
        "name_similarity": breakdown.get("name_similarity", 0.0),
        "token_similarity": breakdown.get("token_similarity", 0.0),
        "phonetic_match": breakdown.get("phonetic_match", 0.0),
        "rarity_weight": breakdown.get("rarity_weight", 0.0),
        "expected_count": breakdown.get("expected_count", 0.0),
        "no_shared_identifier": True,
        "a_identifier_context": a_identifiers[:8],
        "b_identifier_context": b_identifiers[:8],
        "a_sources": a_sources,
        "b_sources": b_sources,
        "cross_provider": bool(a_sources and b_sources and set(a_sources) != set(b_sources)),
        "review_action": "confirm_or_reject_merge",
    }


def generate_name_collision_merge_candidates(
    conn: sqlite3.Connection,
    now: str,
) -> dict[str, int]:
    """Queue deterministic review candidates for rare same-name identity splits.

    This is a positive producer gate for the identity-fragmentation recurrence class: if two active
    canonicals share a rare normalized full name but do not share any normalized identifier key,
    they are surfaced in ``merge_candidates`` for owner review. It never auto-merges.
    """
    grouped: dict[str, list[dict[str, str | float]]] = {}
    skipped_common_name = 0
    for person in storage.get_all_persons(conn):
        name = str(person["preferred_name"] or "")
        if _is_excluded_from_name_merge(name):
            continue
        norm_name = normalize_name_for_scoring(name).lower()
        parts = norm_name.split()
        if len(parts) < 2:
            continue
        expected = full_name_expected_count(parts[0], parts[-1])
        if expected > NAME_COLLISION_REVIEW_MAX_EXPECTED:
            skipped_common_name += 1
            continue
        grouped.setdefault(norm_name, []).append(
            {
                "id": str(person["id"]),
                "preferred_name": name,
                "expected_count": expected,
            }
        )

    summary = {
        "groups_evaluated": 0,
        "pairs_evaluated": 0,
        "inserted": 0,
        "skipped_common_name": skipped_common_name,
        "skipped_existing": 0,
        "skipped_vetoed": 0,
        "skipped_shared_identifier": 0,
        "skipped_below_review": 0,
    }
    for group in grouped.values():
        if len(group) < 2:
            continue
        summary["groups_evaluated"] += 1
        ordered_group = sorted(group, key=lambda item: str(item["id"]))
        for index, left in enumerate(ordered_group):
            for right in ordered_group[index + 1 :]:
                summary["pairs_evaluated"] += 1
                left_id = str(left["id"])
                right_id = str(right["id"])
                contact_vetoed = storage.check_veto(
                    conn,
                    storage.get_apple_contact_ids(conn, left_id),
                    storage.get_apple_contact_ids(conn, right_id),
                )
                if storage.is_pair_vetoed(conn, left_id, right_id) or contact_vetoed:
                    summary["skipped_vetoed"] += 1
                    continue
                left_keys = _identifier_key_set(conn, left_id)
                right_keys = _identifier_key_set(conn, right_id)
                if left_keys & right_keys:
                    summary["skipped_shared_identifier"] += 1
                    continue
                if storage.candidate_pair_exists(conn, left_id, right_id):
                    summary["skipped_existing"] += 1
                    continue
                score, breakdown = score_name_only_merge(
                    str(left["preferred_name"]),
                    str(right["preferred_name"]),
                )
                if score < REVIEW_THRESHOLD:
                    summary["skipped_below_review"] += 1
                    continue
                reasons = _name_collision_reasons(
                    conn,
                    left_id,
                    right_id,
                    str(left["preferred_name"]),
                    str(right["preferred_name"]),
                    score,
                    breakdown,
                )
                if merge_ops.queue_merge_candidate(conn, left_id, right_id, score, reasons, now):
                    summary["inserted"] += 1
                else:
                    summary["skipped_existing"] += 1
    return summary


def resolve_soft_matches(
    conn: sqlite3.Connection,
    unique_soft: list[str],
    signal: IdentitySignal,
    normalized_pairs: list[tuple[RawIdentifier, str]],
    person_name: str,
    auto_merge_threshold: float,
    now: str,
    fts_available: bool = True,
) -> str:
    """Score soft-key match candidates and decide whether to merge, queue, or create.

    Deterministic only (first-run-critical-path D3): the ambiguous band parks a pending
    merge candidate for the ledgered adjudication drain — no model call happens here.

    Single match (len == 1):
      - Vetoed pair → create new person
      - score >= auto_merge_threshold → add identifiers to existing, log merge
      - REVIEW_THRESHOLD <= score < threshold → queue candidate, return existing (no merge)
      - score < REVIEW_THRESHOLD → create new person

    Multiple matches (len >= 2):
      - Score first non-vetoed pair
      - score >= auto_merge_threshold → merge all non-vetoed
      - REVIEW_THRESHOLD <= score < threshold → queue candidate pair, attach to first
      - score < REVIEW_THRESHOLD → attach to first non-vetoed
    """
    shared_soft_keys = min(
        1,
        sum(1 for ident, _ in normalized_pairs if MERGE_TIER[ident.identifier_type] == "soft"),
    )
    new_contact_ids = [
        v for (i, v) in normalized_pairs if i.identifier_type.value == "apple_contact_id"
    ]

    if len(unique_soft) == 1:
        existing_id = unique_soft[0]
        existing_contact_ids = storage.get_apple_contact_ids(conn, existing_id)

        if storage.check_veto(conn, new_contact_ids, existing_contact_ids):
            return _create_person(conn, signal, normalized_pairs, person_name, now, fts_available)

        existing_person = storage.get_person(conn, existing_id)
        existing_name = existing_person["preferred_name"] if existing_person else ""

        score, breakdown = score_soft_merge(
            a_name=person_name,
            b_name=existing_name,
            shared_soft_keys=shared_soft_keys,
            a_org=None,
            b_org=None,
        )

        if score >= auto_merge_threshold:
            snapshot = new_contact_ids + existing_contact_ids
            merge_ops.add_identifiers_from_signal(
                conn, existing_id, signal, normalized_pairs, now, fts_available
            )
            storage.insert_merge_log_row(
                conn,
                "incoming",
                existing_id,
                f"soft-key match via {signal.source}",
                now,
                "soft",
                score,
                snapshot,
            )
            return existing_id

        # Ambiguous band (below auto-merge): fall through to the deterministic
        # queue path below — the ledgered drain adjudicates parked candidates
        # (first-run-critical-path D3); no model call here.
        if score >= REVIEW_THRESHOLD:
            # Task 2.8: check for existing pending candidate before creating a new one
            norm_vals = [v for _, v in normalized_pairs]
            existing_cands = storage.get_pending_candidates_matching_identifiers(conn, norm_vals)
            matching_pending = [
                c
                for c in existing_cands
                if c["a_canonical_id"] == existing_id and c["status"] == "pending"
            ]
            if matching_pending:
                # Append evidence entry and re-score instead of creating a new candidate
                rescore_entry = {
                    "ts": now,
                    "source": signal.source,
                    "kind": "soft_rescore",
                    "score": score,
                    "detail": json.dumps(breakdown),
                }
                storage.append_candidate_evidence(
                    conn, matching_pending[0]["id"], rescore_entry, score
                )
                return existing_id

            # Task 2.7: check canonical-level veto before queueing
            # (We'll create the person then check — veto means we create without queuing)
            new_person_id = _create_person(
                conn, signal, normalized_pairs, person_name, now, fts_available
            )
            if storage.is_pair_vetoed(conn, existing_id, new_person_id):
                return new_person_id

            merge_ops.queue_merge_candidate(conn, existing_id, new_person_id, score, breakdown, now)
            conn.execute(
                """INSERT INTO soft_match_log
                   (id, a_canonical_id, b_canonical_id, score, reasons, logged_at,
                    created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    str(uuid4()),
                    existing_id,
                    new_person_id,
                    score,
                    json.dumps(breakdown),
                    now,
                    now,
                    now,
                ),
            )
            return new_person_id

        # Below review threshold — log for observability if above soft-log floor, then create new
        # person
        if score >= SOFT_LOG_THRESHOLD:
            conn.execute(
                """INSERT INTO soft_match_log
                   (id, a_canonical_id, b_canonical_id, score, reasons, logged_at,
                    created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (str(uuid4()), existing_id, "new", score, json.dumps(breakdown), now, now, now),
            )
        return _create_person(conn, signal, normalized_pairs, person_name, now, fts_available)

    # Multiple soft-key matches — filter out vetoed candidates
    non_vetoed = [
        cid
        for cid in unique_soft
        if not storage.check_veto(conn, new_contact_ids, storage.get_apple_contact_ids(conn, cid))
    ]
    if not non_vetoed:
        return _create_person(conn, signal, normalized_pairs, person_name, now, fts_available)

    a_id = non_vetoed[0]
    b_id = non_vetoed[1] if len(non_vetoed) > 1 else non_vetoed[0]

    names: dict[str, str] = {}
    for cid in (a_id, b_id):
        row = storage.get_person(conn, cid)
        if row:
            names[cid] = row["preferred_name"]

    score, breakdown = score_soft_merge(
        a_name=names.get(a_id, ""),
        b_name=names.get(b_id, ""),
        shared_soft_keys=shared_soft_keys,
        a_org=None,
        b_org=None,
    )

    if score >= auto_merge_threshold:
        return merge_ops.merge_persons(
            conn,
            non_vetoed,
            signal,
            normalized_pairs,
            now,
            merge_type="soft",
            confidence=score,
            fts_available=fts_available,
        )

    if score >= REVIEW_THRESHOLD:
        merge_ops.queue_merge_candidate(conn, a_id, b_id, score, breakdown, now)
        conn.execute(
            """INSERT INTO soft_match_log
               (id, a_canonical_id, b_canonical_id, score, reasons, logged_at,
                created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (str(uuid4()), a_id, b_id, score, json.dumps(breakdown), now, now, now),
        )

    # Attach signal to first candidate
    merge_ops.add_identifiers_from_signal(conn, a_id, signal, normalized_pairs, now, fts_available)
    return a_id


def attempt_name_only_merge(
    conn: sqlite3.Connection,
    _signal: IdentitySignal | None,
    normalized_pairs: list[tuple[RawIdentifier, str]],
    person_name: str,
    now: str,
    *,
    allow_auto_merge: bool = True,
    exclude_id: str | None = None,
) -> tuple[str | None, str | None]:
    """Find an existing person matching purely by name (rarity + phonetic).

    Candidate generation blocks on BOTH the token LIKE-on-last-name query AND a phonetic-key
    match (E11a) — phonetic surfaces variants the token matcher misses (Cathy/Kathy), as
    candidates ONLY. A phonetic match never decides a merge on its own (the phonetic feature in
    ``score_name_only_merge`` is floored below the 0.92 auto-merge gate).

    Returns ``(merge_id, review_id)``:
      - ``merge_id`` set → token-strong, rare-name match eligible to auto-merge;
      - else ``review_id`` set → a phonetic/near candidate in the review band, to be queued (the
        caller creates the new person first, then queues the pair) — never silently dropped.
    """
    if _is_excluded_from_name_merge(person_name):
        return (None, None)

    norm_name = normalize_name_for_scoring(person_name)
    parts = norm_name.split()
    if len(parts) < 2:
        return (None, None)
    first, last = parts[0], parts[-1]

    expected = full_name_expected_count(first, last)
    if expected > 5000:
        return (None, None)

    # Candidate generation: token blocking (LIKE on last name) UNION phonetic-key blocking.
    candidates: dict[str, str] = {}
    for row in conn.execute(
        "SELECT id, preferred_name FROM persons WHERE LOWER(preferred_name) LIKE ?",
        (f"%{last.lower()}%",),
    ).fetchall():
        candidates[row[0]] = row[1]
    incoming_primary = phonetic_key(person_name)[0]
    if incoming_primary:
        # Bounded phonetic scan — no stored phonetic_key column yet (future optimization).
        for row in conn.execute("SELECT id, preferred_name FROM persons LIMIT 5000").fetchall():
            if row[0] in candidates:
                continue
            if phonetic_key(row[1])[0] == incoming_primary:
                candidates[row[0]] = row[1]

    new_contact_ids = [
        v for (i, v) in normalized_pairs if i.identifier_type.value == "apple_contact_id"
    ]

    best_id: str | None = None
    best_score = 0.0
    review_id: str | None = None
    review_score = 0.0

    for existing_id, existing_name in candidates.items():
        if exclude_id is not None and existing_id == exclude_id:
            continue
        score, breakdown = score_name_only_merge(person_name, existing_name)
        existing_contact_ids = storage.get_apple_contact_ids(conn, existing_id)
        if storage.check_veto(conn, new_contact_ids, existing_contact_ids):
            continue

        if score >= 0.92 and expected <= 500 and allow_auto_merge:
            # Token-strong + rare → eligible to auto-merge (unchanged behavior).
            if score > best_score:
                best_score, best_id = score, existing_id
        elif score >= REVIEW_THRESHOLD:
            # Phonetic / near match below the auto-merge gate → queue for review, never merge.
            if score > review_score:
                review_score, review_id = score, existing_id
        elif score >= SOFT_LOG_THRESHOLD:
            conn.execute(
                """INSERT OR IGNORE INTO soft_match_log
                   (id, a_canonical_id, b_canonical_id, score, reasons, logged_at,
                    created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    str(uuid4()),
                    existing_id,
                    "incoming",
                    score,
                    json.dumps(
                        {
                            "name_similarity": breakdown.get("name_similarity", 0),
                            "phonetic_match": breakdown.get("phonetic_match", 0),
                            "expected_count": expected,
                        }
                    ),
                    now,
                    now,
                    now,
                ),
            )

    if best_id is not None:
        return (best_id, None)
    return (None, review_id)


def _names_card_ambiguous(name_a: str, name_b: str) -> bool:
    """True when two CARD-ASSERTED person names are too dissimilar to be one person.

    An opaque/derived name (raw handle, email-shaped, empty) never blocks — the identity-healing
    path (a Contacts card absorbing a raw calendar/chat identity) must keep working. Only two
    REAL card names that score below the review threshold make a shared hard key ambiguous
    (the household-address / reassigned-address shape, ID-011/ID-016).
    """
    for name in (name_a, name_b):
        if not name or "@" in name or is_opaque_identity_name(name):
            return False
    score, _ = score_name_only_merge(name_a, name_b)
    return score < REVIEW_THRESHOLD


def _hard_link_block_reason(
    conn: sqlite3.Connection,
    cards_a: list[str],
    name_a: str,
    cards_b: list[str],
    name_b: str,
    id_a: str | None = None,
    id_b: str | None = None,
) -> str | None:
    """Why a hard-key link between two records may NOT auto-merge: ``veto`` | ``card_ambiguous``.

    RZI-023 (owner-authored control is never silently overwritten by inference): an explicit
    rejection (merge_veto / veto_pairs, written by reject_merge and split_person) blocks ANY
    later hard-key auto-merge — including a shared verified phone (ID-004). Two records that
    each carry their OWN distinct Contacts card with incompatible names sharing a bare
    identifier (a household address, a reassigned corporate address) are ambiguous — proposed
    for review, never silently merged (ID-011/ID-016).
    """
    if id_a is not None and id_b is not None and storage.is_pair_vetoed(conn, id_a, id_b):
        return "veto"
    if cards_a and cards_b and storage.check_veto(conn, cards_a, cards_b):
        return "veto"
    if (
        cards_a
        and cards_b
        and not (set(cards_a) & set(cards_b))
        and _names_card_ambiguous(name_a, name_b)
    ):
        return "card_ambiguous"
    return None


def _shared_hard_types(
    conn: sqlite3.Connection,
    canonical_id: str,
    normalized_pairs: list[tuple[RawIdentifier, str]],
) -> list[str]:
    """The hard identifier types the incoming signal shares with one canonical (evidence)."""
    existing = {
        str(row.get("normalized_value") or "")
        for row in storage.get_identifiers_for_canonical(conn, canonical_id)
    }
    return sorted(
        {
            ident.identifier_type.value
            for ident, norm_val in normalized_pairs
            if MERGE_TIER[ident.identifier_type] == "hard"
            and ident.identifier_type.value != "apple_contact_id"
            and norm_val in existing
        }
    )


def _refresh_person_fts(conn: sqlite3.Connection, canonical_id: str, fts_available: bool) -> None:
    """Rebuild one person's FTS row from their current identifier set (post-repoint)."""
    storage.refresh_fts_for_person(conn, canonical_id, fts_available)


def _quarantine_disputed_identifiers(
    conn: sqlite3.Connection,
    normalized_pairs: list[tuple[RawIdentifier, str]],
    claimants: list[str],
    now: str,
    fts_available: bool,
) -> str | None:
    """Move a multi-claimed identifier to a neutral cardless holder (the address entity).

    A value claimed by two incompatible Contacts cards (a household address, a reassigned
    corporate address, a shared line) is proof of NEITHER person. The disputed identifier
    rows are repointed to a neutral stub person named by the value, and canonical-level veto
    pairs pin the stub against each claimant so a later bare re-observation can never fold it
    back into an arbitrary claimant. Returns the stub id, or ``None`` when the signal shares
    nothing with the claimants.
    """
    claimant_values: dict[str, set[str]] = {
        cid: {
            str(row.get("normalized_value") or "")
            for row in storage.get_identifiers_for_canonical(conn, cid)
        }
        for cid in claimants
    }
    disputed: list[tuple[RawIdentifier, str]] = [
        (ident, norm)
        for ident, norm in normalized_pairs
        if MERGE_TIER[ident.identifier_type] == "hard"
        and ident.identifier_type.value != "apple_contact_id"
        and any(norm in values for values in claimant_values.values())
    ]
    if not disputed:
        return None

    stub_id = str(uuid4())
    storage.create_person(conn, stub_id, disputed[0][0].value, now)
    email_family = tuple(EMAIL_FAMILY_IDENTIFIER_TYPES)
    touched: set[str] = set()
    for ident, norm in disputed:
        if ident.identifier_type.value in storage._EMAIL_IDENTIFIER_TYPES:
            types: tuple[str, ...] = email_family
        else:
            types = (ident.identifier_type.value,)
        placeholders = ",".join("?" for _ in types)
        holders = [
            str(r[0])
            for r in conn.execute(
                "SELECT DISTINCT canonical_id FROM identifiers "
                f"WHERE normalized_value = ? AND identifier_type IN ({placeholders})",
                (norm, *types),
            ).fetchall()
        ]
        conn.execute(
            "UPDATE identifiers SET canonical_id = ? "
            f"WHERE normalized_value = ? AND identifier_type IN ({placeholders})",
            (stub_id, norm, *types),
        )
        touched.update(holders)
    for cid in set(claimants) | touched:
        if cid != stub_id:
            storage.veto_pair(conn, stub_id, cid, "disputed shared identifier", now)
        _refresh_person_fts(conn, cid, fts_available)
    _refresh_person_fts(conn, stub_id, fts_available)
    logger.info(
        "disputed_identifier_quarantined",
        extra={"disputed_values": len(disputed), "claimants": len(set(claimants) | touched)},
    )
    return stub_id


def _resolve_blocked_hard(
    conn: sqlite3.Connection,
    unique_hard: list[str],
    signal: IdentitySignal,
    normalized_pairs: list[tuple[RawIdentifier, str]],
    person_name: str,
    new_contact_ids: list[str],
    now: str,
    fts_available: bool,
) -> str | None:
    """Resolve a hard-key match set that contains a vetoed or card-ambiguous link.

    Returns ``None`` when nothing is blocked (caller proceeds with the normal hard-key
    absorb/merge). Otherwise NO merge happens at all; the ambiguity is queued as a reviewable
    ``merge_candidates`` row (never silent); a card-ambiguous SHARED identifier is quarantined
    onto a neutral address-entity stub (so relationship attribution never picks an arbitrary
    claimant — ID-011/ID-016); and the signal attaches to:
      1. the canonical sharing the signal's own ``apple_contact_id`` (its own card), else
      2. a NEW person when the signal carries its own card (the second household card), else
      3. an existing CARDLESS matched canonical (the shared-address stub), else a new person.
    """
    infos: dict[str, dict[str, Any]] = {}
    for cid in unique_hard:
        person = storage.get_person(conn, cid)
        infos[cid] = {
            "cards": storage.get_apple_contact_ids(conn, cid),
            "name": str((person or {}).get("preferred_name") or ""),
            "shared_types": _shared_hard_types(conn, cid, normalized_pairs),
        }

    blocked_pairs: list[tuple[str, str, str]] = []
    for id_a, id_b in combinations(unique_hard, 2):
        reason = _hard_link_block_reason(
            conn,
            infos[id_a]["cards"],
            infos[id_a]["name"],
            infos[id_b]["cards"],
            infos[id_b]["name"],
            id_a,
            id_b,
        )
        if reason is not None:
            blocked_pairs.append((id_a, id_b, reason))

    signal_blocked: dict[str, str] = {}
    for cid in unique_hard:
        if set(new_contact_ids) & set(infos[cid]["cards"]):
            continue  # the signal's own card — never blocked against itself
        reason = _hard_link_block_reason(
            conn, new_contact_ids, person_name, infos[cid]["cards"], infos[cid]["name"]
        )
        if reason is not None:
            signal_blocked[cid] = reason

    if not blocked_pairs and not signal_blocked:
        return None

    # A card-ambiguous shared identifier is proof of neither claimant — quarantine it to a
    # neutral holder BEFORE creating/attaching, so no claimant (old or new) keeps it.
    ambiguous_claimants = [c for c, r in signal_blocked.items() if r == "card_ambiguous"]
    quarantine_stub: str | None = None
    if ambiguous_claimants and new_contact_ids:
        quarantine_stub = _quarantine_disputed_identifiers(
            conn, normalized_pairs, ambiguous_claimants, now, fts_available
        )

    exact = next(
        (cid for cid in unique_hard if set(new_contact_ids) & set(infos[cid]["cards"])), None
    )
    if exact is not None:
        target = exact
        merge_ops.add_identifiers_from_signal(
            conn, target, signal, normalized_pairs, now, fts_available
        )
    elif new_contact_ids:
        target = _create_person(conn, signal, normalized_pairs, person_name, now, fts_available)
    else:
        cardless = next(
            (cid for cid in unique_hard if not infos[cid]["cards"] and cid not in signal_blocked),
            None,
        )
        if cardless is not None:
            target = cardless
            merge_ops.add_identifiers_from_signal(
                conn, target, signal, normalized_pairs, now, fts_available
            )
        else:
            target = _create_person(conn, signal, normalized_pairs, person_name, now, fts_available)

    if quarantine_stub is not None and quarantine_stub != target:
        # Pin the neutral holder against the NEW claimant too — a later re-observation of the
        # disputed value must never fold the address entity into either claimant.
        storage.veto_pair(conn, quarantine_stub, target, "disputed shared identifier", now)

    def _queue(
        id_a: str, id_b: str, name_a: str, name_b: str, reason: str, shared: list[str]
    ) -> None:
        score, _ = score_name_only_merge(name_a, name_b)
        reasons = {
            "source": "ambiguous_hard_link",
            "match_type": reason,
            "shared_identifier_types": shared,
            "score": round(score, 6),
            "a_identifier_context": _identifier_review_context(conn, id_a)[:8],
            "b_identifier_context": _identifier_review_context(conn, id_b)[:8],
            "review_action": "confirm_or_reject_merge",
        }
        merge_ops.queue_merge_candidate(conn, id_a, id_b, score, reasons, now)

    for id_a, id_b, reason in blocked_pairs:
        if reason == "veto":
            continue  # explicitly rejected — do not re-propose what the owner rejected
        _queue(
            id_a,
            id_b,
            infos[id_a]["name"],
            infos[id_b]["name"],
            reason,
            sorted(set(infos[id_a]["shared_types"]) | set(infos[id_b]["shared_types"])),
        )
    for cid, reason in signal_blocked.items():
        if reason == "veto" or cid == target:
            continue
        _queue(cid, target, infos[cid]["name"], person_name, reason, infos[cid]["shared_types"])

    logger.info(
        "hard_link_blocked",
        extra={
            "matched": len(unique_hard),
            "blocked_pairs": len(blocked_pairs),
            "signal_blocked": len(signal_blocked),
            "source": signal.source,
        },
    )
    return target


def process_signal(
    conn: sqlite3.Connection,
    signal: IdentitySignal,
    auto_merge_threshold: float,
    now: str,
    fts_available: bool = False,
    relationship_context_reader: Any | None = None,
) -> str:
    """Main per-signal dispatch. Returns canonical_id string.

    Must be called inside a transaction, and NEVER makes a model or network call
    (first-run-critical-path D3): ambiguous soft matches are PARKED as pending merge
    candidates for the ledgered adjudication drain — the resolve path holds no model handle.

    Routing:
    1. Normalize all identifiers.
    2. Hard-key path: any match → add identifiers / merge.
    3. Soft-key-only path: score candidates → merge / queue / create (deterministic only).
    4. No matches: name-only attempt → create.
    5. After resolving canonical, extract and record name variant.
    """
    normalized_pairs: list[tuple[RawIdentifier, str]] = [
        (ident, normalize_identifier(ident)) for ident in signal.identifiers
    ]

    hard_pairs = [(i, v) for i, v in normalized_pairs if MERGE_TIER[i.identifier_type] == "hard"]
    soft_pairs = [(i, v) for i, v in normalized_pairs if MERGE_TIER[i.identifier_type] == "soft"]

    # ── Hard-key path ──────────────────────────────────
    hard_matched: list[str] = []
    attribution_matched: list[str] = []
    for ident, norm_val in hard_pairs:
        # Time-sliced ownership: a value that has provably changed hands is ATTRIBUTION-grade
        # only. It still resolves as-of the observation's instant — a signal whose only key is
        # the sliced value attaches to that instant's holder — but it stops authorizing
        # merges: a stale card listing a transferred address must never bridge the prior and
        # next holders into one person.
        if storage.value_has_sliced_ownership(conn, ident.identifier_type.value, norm_val):
            sliced_cid = storage.lookup_identifier(
                conn, ident.identifier_type.value, norm_val, as_of=iso_utc(ident.observed_at)
            )
            if sliced_cid:
                attribution_matched.append(sliced_cid)
            continue
        if ident.identifier_type.value in storage._EMAIL_IDENTIFIER_TYPES:
            # Email is email — match across all email identifier types.
            # Returns a list because the same address can live under different types
            # across two canonical IDs (split-record case); all are hard-key matches.
            hard_matched.extend(
                storage.lookup_email_any_type(conn, norm_val, as_of=iso_utc(ident.observed_at))
            )
        else:
            cid = storage.lookup_identifier(
                conn, ident.identifier_type.value, norm_val, as_of=iso_utc(ident.observed_at)
            )
            if cid:
                hard_matched.append(cid)

    # Release/collapse opaque day_pass stubs (provider-auth-completeness-alarm, RZI-018): a person
    # whose ONLY name is a raw opaque handle (e.g. a Slack 'U08SD2RDWNS') arriving now as a typed
    # hard identifier IS that identity. Pull such stubs into the hard-match set so the resolved real
    # person absorbs them (and the held record releases to its real name). Scoped to opaque-shaped
    # identifier values so a real-named person is never collapsed.
    stub_matched: list[str] = []
    for ident, _norm_val in hard_pairs:
        if is_opaque_identity_name(ident.value):
            stub_matched.extend(storage.lookup_opaque_name_stubs(conn, ident.value))

    unique_hard = list(dict.fromkeys(hard_matched + stub_matched))
    if not unique_hard and attribution_matched:
        unique_attr = list(dict.fromkeys(attribution_matched))
        if len(unique_attr) == 1:
            # Attribution-grade attach: the whole signal's only anchor is a sliced value —
            # attach to its as-of holder (no merge authority was exercised).
            unique_hard = unique_attr

    person_name = preferred_name_from_signal(signal)

    if unique_hard:
        blocked_target = _resolve_blocked_hard(
            conn,
            unique_hard,
            signal,
            normalized_pairs,
            person_name,
            new_contact_ids=[
                v for (i, v) in normalized_pairs if i.identifier_type.value == "apple_contact_id"
            ],
            now=now,
            fts_available=fts_available,
        )
        if blocked_target is not None:
            _record_name_variant(conn, blocked_target, signal, now, fts_available=fts_available)
            return blocked_target
        if len(unique_hard) == 1:
            canonical_id_str = unique_hard[0]
            merge_ops.add_identifiers_from_signal(
                conn,
                canonical_id_str,
                signal,
                normalized_pairs,
                now,
                fts_available,
            )
        else:
            canonical_id_str = merge_ops.merge_persons(
                conn,
                unique_hard,
                signal,
                normalized_pairs,
                now,
                fts_available=fts_available,
            )
        # Task 2.9: hard-key confirmation — update any pending candidates for this canonical
        norm_vals = [v for _, v in normalized_pairs]
        pending_cands = storage.get_pending_candidates_matching_identifiers(conn, norm_vals)
        for cand in pending_cands:
            if cand["a_canonical_id"] == canonical_id_str and cand["status"] == "pending":
                confirm_entry = {
                    "ts": now,
                    "source": signal.source,
                    "kind": "hard_key_confirm",
                    "score": 1.0,
                    "detail": "hard-key identifier match confirmed same person",
                }
                storage.append_candidate_evidence(conn, cand["id"], confirm_entry, 1.0)
                storage.update_candidate_status(conn, cand["id"], "merged")
        _record_name_variant(conn, canonical_id_str, signal, now, fts_available=fts_available)
        return canonical_id_str

    # ── Soft-key lookups ───────────────────────────────
    soft_matched: list[str] = []
    for ident, norm_val in soft_pairs:
        if ident.identifier_type.value in storage._EMAIL_IDENTIFIER_TYPES:
            soft_matched.extend(
                storage.lookup_email_any_type(conn, norm_val, as_of=iso_utc(ident.observed_at))
            )
        else:
            cid = storage.lookup_identifier(
                conn, ident.identifier_type.value, norm_val, as_of=iso_utc(ident.observed_at)
            )
            if cid:
                soft_matched.append(cid)

    unique_soft = list(dict.fromkeys(soft_matched))

    if not unique_soft:
        # ── Name-only path ─────────────────────────────
        allow_name_auto_merge = not hard_pairs
        name_match_id, review_id = attempt_name_only_merge(
            conn,
            signal,
            normalized_pairs,
            person_name,
            now,
            allow_auto_merge=allow_name_auto_merge,
        )
        if name_match_id is not None:
            new_contact_ids = [
                v for (i, v) in normalized_pairs if i.identifier_type.value == "apple_contact_id"
            ]
            existing_contact_ids = storage.get_apple_contact_ids(conn, name_match_id)
            snapshot = new_contact_ids + existing_contact_ids
            existing_person = storage.get_person(conn, name_match_id)
            existing_name = existing_person["preferred_name"] if existing_person else ""
            _, breakdown = score_name_only_merge(person_name, existing_name)
            merge_ops.add_identifiers_from_signal(
                conn,
                name_match_id,
                signal,
                normalized_pairs,
                now,
                fts_available,
            )
            storage.insert_merge_log_row(
                conn,
                "incoming",
                name_match_id,
                f"name-only match via {signal.source}",
                now,
                "name_only",
                breakdown["final_score"],
                snapshot,
            )
            _record_name_variant(conn, name_match_id, signal, now, fts_available=fts_available)
            return name_match_id

        # ── Create new person ──────────────────────────
        canonical_id_str = _create_person(
            conn,
            signal,
            normalized_pairs,
            person_name,
            now,
            fts_available,
        )
        # A phonetic / near name candidate below the auto-merge gate is queued for review
        # (E11a/E11d: phonetic never auto-merges; the pair is never silently dropped). This is
        # the AMBIGUOUS BAND — when a relationship-context reader is injected, escalate to the
        # bounded per-person deep-dive (gap A); without a reader it stays a queued candidate.
        if review_id is not None and review_id != canonical_id_str:
            existing_person = storage.get_person(conn, review_id)
            existing_name = existing_person["preferred_name"] if existing_person else ""
            review_score, review_breakdown = score_name_only_merge(person_name, existing_name)
            review_reasons = _name_collision_reasons(
                conn,
                canonical_id_str,
                review_id,
                person_name,
                existing_name,
                review_score,
                review_breakdown,
            )
            merge_ops.queue_merge_candidate(
                conn,
                canonical_id_str,
                review_id,
                review_score,
                review_reasons,
                now,
            )
            # The queued candidate is adjudicated by the ledgered drain (run_deep_dive there)
            # — never inline: no model/network call may run inside this transaction.
        _record_name_variant(conn, canonical_id_str, signal, now, fts_available=fts_available)
        return canonical_id_str

    # ── Soft-key path ──────────────────────────────────
    canonical_id_str = resolve_soft_matches(
        conn,
        unique_soft,
        signal,
        normalized_pairs,
        person_name,
        auto_merge_threshold,
        now,
        fts_available,
    )
    _record_name_variant(conn, canonical_id_str, signal, now, fts_available=fts_available)
    return canonical_id_str


# ── Private helpers ───────────────────────────────────────────────────────────


def _create_person(
    conn: sqlite3.Connection,
    signal: IdentitySignal,
    normalized_pairs: list[tuple[RawIdentifier, str]],
    preferred_name: str,
    now: str,
    fts_available: bool = True,
) -> str:
    """Insert a new person row and all identifiers. Returns the new person ID."""
    person_id = str(uuid4())
    storage.create_person(conn, person_id, preferred_name, now)
    for ident, norm_val in normalized_pairs:
        storage.insert_identifier(
            conn,
            person_id,
            ident.identifier_type.value,
            ident.value,
            norm_val,
            signal.source,
            ident.observed_at.isoformat(),
        )
    storage.refresh_fts_for_person(conn, person_id, fts_available)
    return person_id


#: Name sources the product DERIVES from an identifier rather than READS from a source. A name
#: from one of these is a placeholder standing in for a real one — it must never outrank a
#: source-supplied display name (Contacts card, provider display name, owner correction).
DERIVED_NAME_SOURCES: frozenset[str] = frozenset({"email_local_part"})

# A contact card is the owner's deliberately curated address book.  Its resolved display name is
# therefore stronger than an attendee label emitted by a calendar event, even if the latter has
# accumulated over many meetings.  Keep this a source allowlist rather than treating every
# provider display label as interchangeable: a calendar attendee name remains useful evidence,
# but it must not prevent Contacts from correcting the person's presentation.
CONTACT_DIRECTORY_NAME_SOURCES: frozenset[str] = frozenset({"apple_contacts"})


def _name_support_is_derived_only(
    conn: sqlite3.Connection, canonical_id: str, current_name: str
) -> bool:
    """True iff every recorded variant supporting ``current_name`` is a DERIVED placeholder."""
    support = [
        v for v in storage.get_name_variants(conn, canonical_id) if v["variant"] == current_name
    ]
    return bool(support) and all(str(v["source"]) in DERIVED_NAME_SOURCES for v in support)


def _name_support_has_source(
    conn: sqlite3.Connection,
    canonical_id: str,
    current_name: str,
    sources: frozenset[str],
) -> bool:
    """Whether ``current_name`` has a recorded variant from one of ``sources``."""
    return any(
        v["variant"] == current_name and str(v["source"]) in sources
        for v in storage.get_name_variants(conn, canonical_id)
    )


def _record_name_variant(
    conn: sqlite3.Connection,
    canonical_id: str,
    signal: IdentitySignal,
    _now: str,
    *,
    fts_available: bool = False,
) -> None:
    """Record a typed display-name candidate in name_variants.

    After upserting, promotes preferred_name if the new variant's count is both
    >= 3 and strictly greater than the current preferred_name's count.
    """
    if signal.display_name is None or signal.display_name.kind == IdentityNameKind.geo_label:
        return
    name = signal.display_name.value.strip()
    if not name:
        return
    # Strip quoting artifacts from older provider labels.
    name = name.strip("'\"")
    if not _is_valid_name_variant(name):
        return

    source = signal.display_name.source or signal.source
    name_kind = signal.display_name.kind

    # RZI-005/RZI-006 guard (lightweight-name-inference-batches): LLM-inferred names are
    # candidate-only. Repeated LLM observations MUST NOT reach canonical promotion by count.
    # These candidates live in the name_candidates review store; deterministic promotion needs
    # non-LLM corroboration (a source display/signature variant) or an explicit owner correction.
    # We do not even record the variant here, so an LLM rerun cannot inflate a shared count row.
    if source == LLM_NAME_INFERENCE_SOURCE:
        return

    new_count = storage.upsert_name_variant(conn, canonical_id, name, source)

    # RZI-023: a standing owner display-name correction is durable control. Observed variants are
    # still recorded ABOVE (provenance the owner can inspect), but no promotion path may overwrite
    # the owner's chosen name — accretion, greeting corroboration, or opaque-stub upgrade alike.
    # Before this guard a source name seen three times silently replaced the correction.
    if storage.owner_asserted_preferred_name(conn, canonical_id) is not None:
        return

    if _is_greeting_name_candidate(signal):
        if _greeting_candidate_is_corroborated(conn, canonical_id, name):
            storage.update_preferred_name(conn, canonical_id, name)
            storage.refresh_fts_for_person(conn, canonical_id, fts_available)
        return

    # Release/upgrade an opaque stub immediately (provider-auth-completeness-alarm, RZI-018).
    # A person whose current preferred_name is still a raw opaque handle (e.g. a Slack 'U08SD2RDWNS'
    # left behind while the provider's auth was incomplete) is upgraded by the FIRST real typed
    # display name — the count>=3 accretion gate must not strand a held identity behind an
    # unresolved id. The incoming name itself must be a real name, not another opaque handle.
    person = storage.get_person(conn, canonical_id)
    if (
        person
        and person["preferred_name"] != name
        and is_opaque_identity_name(str(person["preferred_name"]))
        and not is_opaque_identity_name(name)
    ):
        storage.update_preferred_name(conn, canonical_id, name)
        storage.refresh_fts_for_person(conn, canonical_id, fts_available)
        return

    # Release a DERIVED placeholder or a calendar-only label (behavioral GOLD-001/GOLD-021). The
    # opaque-release above promotes the FIRST typed name — which, for a calendar-first person with
    # no display name on the invite,
    # is the low-confidence label the product INFERRED from the address itself ("Sally" from
    # sally@…). That derived label then sat behind the count>=3 accretion gate and a later
    # verified Contacts card ("Sally Jones") could NEVER upgrade it: the existing history kept a
    # product-derived name over the owner's own curated source. The accretion gate exists for
    # weak REPEATED signals, not for a curated source, so the first real source-supplied display
    # name replaces a name whose only support is derived-from-the-identifier.  A Contacts
    # display name also replaces a calendar-only attendee label: Contacts is the owner's curated
    # directory, whereas Calendar only reports how an event happened to spell an attendee.
    #
    # RZI-005/RZI-006: only a RESOLVED display name a source actually READ (``display_name`` kind
    # — a Contacts card, a provider attendee label, an owner correction) is that curated read. A
    # ``candidate`` is perception output — a co-attendance guess, a greeting/signature extraction,
    # a day-pass label, a provisional enrichment. Releasing on a candidate let ONE unverified,
    # single-observation guess become the canonical name on first sight, and made the outcome
    # depend on WHEN the candidate was folded: the live assert created the person under its
    # derived name, then a later projection replay of the same stored candidate renamed it — the
    # same inputs producing two different names (an unreplayable, non-rebuildable identity,
    # RZI-010). A candidate is still recorded above as provenance and must earn promotion the
    # ordinary way, through the count>=3 accretion gate or an explicit owner correction. An
    # OPAQUE incumbent (a raw handle, released above) is untouched by this: a handle is not a
    # name at all, so a candidate may still upgrade it (RZI-018 — never strand a held identity).
    if (
        person
        and person["preferred_name"] != name
        and name_kind == IdentityNameKind.display_name
        and source not in DERIVED_NAME_SOURCES
        and (
            _name_support_is_derived_only(conn, canonical_id, str(person["preferred_name"]))
            or (
                source in CONTACT_DIRECTORY_NAME_SOURCES
                and not _name_support_has_source(
                    conn,
                    canonical_id,
                    str(person["preferred_name"]),
                    CONTACT_DIRECTORY_NAME_SOURCES,
                )
            )
        )
    ):
        storage.update_preferred_name(conn, canonical_id, name)
        storage.refresh_fts_for_person(conn, canonical_id, fts_available)
        return

    # Conversely, a repeated Calendar attendee label cannot vote a Contacts-card name back down.
    # ``observed_count`` measures repeated observations, not authority: first-run sync can see a
    # short invite label on dozens of meetings after it has already read the owner's curated card.
    # Without this guard, the calendar's volume silently beat the directory's quality and made the
    # final name depend on provider execution order.
    if (
        person
        and person["preferred_name"] != name
        and source not in CONTACT_DIRECTORY_NAME_SOURCES
        and _name_support_has_source(
            conn,
            canonical_id,
            str(person["preferred_name"]),
            CONTACT_DIRECTORY_NAME_SOURCES,
        )
    ):
        return

    if new_count >= 3:
        person = storage.get_person(conn, canonical_id)
        if person and person["preferred_name"] != name:
            current_name = person["preferred_name"]
            variants = storage.get_name_variants(conn, canonical_id)
            current_count = next(
                (v["observed_count"] for v in variants if v["variant"] == current_name),
                0,
            )
            if new_count > current_count:
                storage.update_preferred_name(conn, canonical_id, name)
                storage.refresh_fts_for_person(conn, canonical_id, fts_available)


def _is_greeting_name_candidate(signal: IdentitySignal) -> bool:
    return (
        signal.display_name is not None
        and signal.display_name.source == _GREETING_NAME_SOURCE
        and signal.display_name.kind == IdentityNameKind.candidate
    )


def _greeting_candidate_is_corroborated(
    conn: sqlite3.Connection,
    canonical_id: str,
    candidate: str,
) -> bool:
    candidate_token = _first_name_token(candidate)
    if candidate_token is None:
        return False

    values: list[tuple[str, str]] = []
    person = storage.get_person(conn, canonical_id)
    if person:
        values.append((str(person["preferred_name"] or ""), "preferred_name"))
    values.extend(
        (str(v["variant"]), str(v["source"])) for v in storage.get_name_variants(conn, canonical_id)
    )

    for value, source in values:
        if value == candidate and source == _GREETING_NAME_SOURCE:
            continue
        if _first_name_corrob(candidate_token, value):
            return True
    return False


def _first_name_token(value: str) -> str | None:
    tokens = re.findall(r"[A-Za-z][A-Za-z']+", value.lower())
    return tokens[0] if tokens else None


def _first_name_corrob(candidate: str, existing: str) -> bool:
    for token in re.findall(r"[A-Za-z][A-Za-z']+", existing.lower()):
        if candidate == token:
            return True
        if len(candidate) < 4 or len(token) < 4 or candidate[0] != token[0]:
            continue
        if SequenceMatcher(None, candidate, token).ratio() >= 0.66:
            return True
    return False


def queue_activation_name_review(
    conn: sqlite3.Connection,
    canonical_id: str,
    person_name: str,
    now: str,
) -> bool:
    """Post-activation near-duplicate review (first-run-critical-path D2).

    A card activated onto an existing canonical never soft-scores at assert time (its own hard
    key resolves first), so the phonetic review pair the bulk path used to produce
    (Cathy/Kathy) would be silently lost. This runs the SAME name-only matcher at the
    activation beat — candidates only, never a merge, vetoes honored — and queues the pair
    for the review/adjudication machinery.
    """
    _merge_id, review_id = attempt_name_only_merge(
        conn, None, [], person_name, now, allow_auto_merge=False, exclude_id=canonical_id
    )
    if review_id is None or review_id == canonical_id:
        return False
    if storage.is_pair_vetoed(conn, canonical_id, review_id):
        return False
    existing = storage.get_person(conn, review_id)
    existing_name = str(existing["preferred_name"]) if existing else ""
    score, breakdown = score_name_only_merge(person_name, existing_name)
    reasons = _name_collision_reasons(
        conn, canonical_id, review_id, person_name, existing_name, score, breakdown
    )
    return bool(merge_ops.queue_merge_candidate(conn, canonical_id, review_id, score, reasons, now))
