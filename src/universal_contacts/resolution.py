"""Identifier resolution algorithms for PeopleEngine.

Thin helpers accepting ``conn`` for:
- normalize_identifier: wraps normalization.normalize
- process_signal: main per-signal dispatch
- resolve_soft_matches: a soft-key hit never attaches; it yields a scored review candidate
- generate_name_collision_merge_candidates: the ONE candidate producer (blocking + scoring)
- rescore_pending_candidates: retire legacy candidates the current scorer would not queue

Decision rule (invariant 2): only an exact, valid, unambiguous HARD identifier attaches or
merges automatically. Every softer signal — names, nicknames, shared soft keys, a shared
relationship sphere, a model's opinion — is scored by ``matching.score_pair`` and, when
``matching.reaches_review`` says so (posterior at or above ``matching.REVIEW_THRESHOLD``, or
the same full name on both records), queued in ``merge_candidates`` for the owner.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import sqlite3
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from itertools import combinations
from typing import Any
from uuid import UUID, uuid4

import universal_contacts.merge as merge_ops
from universal_contacts import matching, storage
from universal_contacts.name_normalization import normalize_name_for_scoring
from universal_contacts.name_utils import best_preferred_name
from universal_contacts.normalization import is_usable_key, normalize
from universal_contacts.public_domains import public_mail_domains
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
from universal_contacts.schemas.timestamps import iso_utc

logger = logging.getLogger("universal_contacts")
_GREETING_NAME_SOURCE = "inferred-from-greeting"

# Pairs whose posterior reaches this are queued for review (single home: ``matching``).
REVIEW_THRESHOLD = matching.REVIEW_THRESHOLD

# FM is consulted when soft-merge score falls in [FM_DISAMBIGUATION_THRESHOLD,
# auto_merge_threshold).
FM_DISAMBIGUATION_THRESHOLD = 0.70

# FM result confidence must be >= this to act on it (merge or split).
FM_CONFIDENCE_THRESHOLD = 0.75

# A block keeps at most this many members, so one very common name cannot make candidate
# generation quadratic: at most MAX_BLOCK_MEMBERS * (MAX_BLOCK_MEMBERS - 1) / 2 pairs per
# block. Members that share a corroborator (a work mail domain, an employer, a city) with
# another member are kept first, then the rest in id order. The cut is counted, never silent.
MAX_BLOCK_MEMBERS = 200

# A soft-key signal is scored against at most this many holders of its soft keys.
MAX_SOFT_MATCHES_SCORED = 5

# Candidate sources that are policy exceptions rather than name-similarity guesses: an
# ambiguous hard link and a blocked owner stamp stay queued whatever their score.
_POLICY_CANDIDATE_SOURCES = frozenset({"ambiguous_hard_link"})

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
    decides the gated merge: it merges ONLY when the relationship gate allows AND the pair shares
    a hard identifier link (a shared contact ID). A shared sphere is recorded as evidence and
    leaves the pair queued for the owner — soft corroboration never merges (invariant 2) — and
    an LLM "merge" recommendation never merges on its own (E11d). Idempotent via the 7-day
    ``evidence_log`` backoff; event-sourced via ``merge_log`` (and reversible via
    ``split_person``). Returns the outcome:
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
    # Only a hard identifier link authorises a merge. A shared sphere is context for the owner.
    corroborated = has_identifier_link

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
        "same_sphere": same_sphere,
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


# ── Evidence for the probabilistic scorer ─────────────────────────────────────

_PHONE_IDENTIFIER_TYPES = frozenset({"phone_e164", "whatsapp_phone"})
_WHATSAPP_JID_TYPES = frozenset({"whatsapp_user_jid", "whatsapp_jid"})
# A WhatsApp JID is a phone number only on the phone-based servers. A privacy id
# ("<digits>@lid") or a group id is an account handle whose digits are not a number.
_WHATSAPP_PHONE_JID = re.compile(r"\d+@(s\.whatsapp\.net|c\.us)")
_WHATSAPP_ACCOUNT_NAMESPACE = "whatsapp_account"
_ACCOUNT_IDENTIFIER_TYPES = frozenset(
    {
        "slack_uid",
        "teams_uid",
        "notion_uid",
        "github_handle",
        "twitter_handle",
        "instagram_handle",
        "linkedin_url",
        "facebook_url",
        "imessage_handle",
        "url",
    }
)


def _evidence_from_rows(
    preferred_name: str,
    variants: Iterable[tuple[str, str]],
    identifiers: Iterable[tuple[str, str]],
) -> matching.PersonEvidence:
    """Build one record's evidence from ``(variant, source)`` and ``(type, normalized)`` rows.

    A phone and a phone-based WhatsApp account land in the same family; a WhatsApp privacy
    id is an account handle, never a number; an iMessage id is a mailbox or a number
    depending on its shape. A name is marked mailbox-derived when its source says so or when
    a single-word name is just the record's own mailbox local part, and it keeps the
    mailboxes it can have come from so the scorer counts a shared origin once.
    """
    emails: list[str] = []
    phones: list[str] = []
    orgs: list[str] = []
    accounts: list[tuple[str, str]] = []
    for identifier_type, value in identifiers:
        if identifier_type in storage._EMAIL_IDENTIFIER_TYPES:
            emails.append(value)
        elif identifier_type in _PHONE_IDENTIFIER_TYPES:
            phones.append(value)
        elif identifier_type in _WHATSAPP_JID_TYPES:
            if _WHATSAPP_PHONE_JID.fullmatch(value):
                phones.append(value)
            else:
                accounts.append((_WHATSAPP_ACCOUNT_NAMESPACE, value))
        elif identifier_type == "imessage_id":
            (emails if "@" in value else phones).append(value)
        elif identifier_type == "org":
            orgs.append(value)
        elif identifier_type in _ACCOUNT_IDENTIFIER_TYPES:
            accounts.append((identifier_type, value))
    by_local_part: dict[str, list[str]] = {}
    for email in sorted(emails):
        by_local_part.setdefault(matching.letters_only(email.split("@", 1)[0]), []).append(email)
    sources = dict(variants)
    sources.setdefault(preferred_name, "preferred_name")
    names: list[matching.NameObservation] = []
    for name, source in sorted(sources.items()):
        if not name.strip():
            continue
        origins = tuple(by_local_part.get(matching.letters_only(name), ()))
        derived = source in DERIVED_NAME_SOURCES or (" " not in name.strip() and bool(origins))
        names.append(
            matching.NameObservation(
                value=name,
                source=source,
                derived_from="mailbox" if derived else "",
                origins=origins if derived else (),
            )
        )
    return matching.PersonEvidence(
        names=tuple(names),
        emails=tuple(sorted(emails)),
        phones=tuple(sorted(phones)),
        orgs=tuple(sorted(orgs)),
        accounts=tuple(sorted(accounts)),
    )


def _signal_evidence(
    signal: IdentitySignal,
    normalized_pairs: list[tuple[RawIdentifier, str]],
    person_name: str,
) -> matching.PersonEvidence:
    """Evidence carried by an incoming signal itself, before any of it is stored.

    A soft key held by someone else cannot be stored on the new person (one open holder per
    value), so the comparison has to see the signal's own identifiers.
    """
    source = signal.display_name.source if signal.display_name is not None else signal.source
    return _evidence_from_rows(
        person_name,
        [(person_name, source)],
        [(ident.identifier_type.value, normalized) for ident, normalized in normalized_pairs],
    )


@dataclass
class MatchContext:
    """One consistent snapshot for a scoring pass: every live person's evidence, the local
    frequency tables computed from it, and the confirmed owner."""

    evidence: dict[str, matching.PersonEvidence]
    tables: matching.FrequencyTables
    owner_id: str | None


def match_context(conn: sqlite3.Connection) -> MatchContext:
    """Load evidence for every live person and compute the frequency tables from it."""
    names = {str(p["id"]): str(p["preferred_name"] or "") for p in storage.get_all_persons(conn)}
    identifiers: dict[str, list[tuple[str, str]]] = {}
    for canonical_id, identifier_type, normalized in conn.execute(
        "SELECT canonical_id, identifier_type, normalized_value FROM identifiers "
        "WHERE valid_until IS NULL"
    ).fetchall():
        identifiers.setdefault(str(canonical_id), []).append(
            (str(identifier_type), str(normalized))
        )
    variants: dict[str, list[tuple[str, str]]] = {}
    for canonical_id, variant, source in conn.execute(
        "SELECT canonical_id, variant, source FROM name_variants"
    ).fetchall():
        variants.setdefault(str(canonical_id), []).append((str(variant), str(source)))
    evidence = {
        canonical_id: _evidence_from_rows(
            name, variants.get(canonical_id, ()), identifiers.get(canonical_id, ())
        )
        for canonical_id, name in names.items()
    }
    return MatchContext(
        evidence=evidence,
        tables=matching.FrequencyTables.from_evidence(evidence.values(), public_mail_domains()),
        owner_id=storage.get_confirmed_owner_id(conn),
    )


@dataclass
class DeferredSoftPairs:
    """Soft-key pairs met while one batch of signals is ingested, scored after the batch.

    Scoring each pair as its signal arrives would judge early pairs against a store the rest
    of the batch then changes (a mail domain that looked like a two-person company and ends
    the batch with sixty people), and the answer would depend on arrival order. The batch
    collects ``(new person, soft-key holder, the signal's own evidence)`` here and
    ``generate_name_collision_merge_candidates`` scores them, with every blocked pair,
    against ONE snapshot taken once the batch is in.
    """

    pairs: list[tuple[str, str, matching.PersonEvidence]] = field(default_factory=list)


def _evidence_of(
    conn: sqlite3.Connection, context: MatchContext, canonical_id: str
) -> matching.PersonEvidence:
    """A person's evidence — from the snapshot, or read now for a record outside it."""
    found = context.evidence.get(canonical_id)
    if found is None:
        person = storage.get_person(conn, canonical_id) or {}
        found = context.evidence[canonical_id] = _evidence_from_rows(
            str(person.get("preferred_name") or ""),
            [
                (str(v["variant"]), str(v["source"]))
                for v in storage.get_name_variants(conn, canonical_id)
            ],
            [
                (str(i["identifier_type"]), str(i["normalized_value"]))
                for i in storage.get_identifiers_for_canonical(conn, canonical_id)
            ],
        )
    return found


def _score_candidate(
    conn: sqlite3.Connection,
    context: MatchContext,
    a_canonical_id: str,
    b_canonical_id: str,
    override: matching.PersonEvidence | None = None,
) -> tuple[matching.MatchResult, bool]:
    """Score one pair. Also says whether it is the owner's own name at the owner's own domain."""
    evidence_a = override if override is not None else _evidence_of(conn, context, a_canonical_id)
    evidence_b = _evidence_of(conn, context, b_canonical_id)
    result = matching.score_pair(evidence_a, evidence_b, context.tables)
    like_owner = False
    if context.owner_id == a_canonical_id:
        like_owner = matching.looks_like_owner(evidence_a, evidence_b, context.tables)
    elif context.owner_id == b_canonical_id:
        like_owner = matching.looks_like_owner(evidence_b, evidence_a, context.tables)
    return result, like_owner


def _candidate_reasons(
    conn: sqlite3.Connection,
    result: matching.MatchResult,
    a_canonical_id: str,
    b_canonical_id: str,
    producer: str,
    like_owner: bool,
    extra: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """The stored explanation: the scorer's own account plus review context (no raw values)."""
    a_identifiers = _identifier_review_context(conn, a_canonical_id)
    b_identifiers = _identifier_review_context(conn, b_canonical_id)
    a_sources = _sources_for_review_context(a_identifiers)
    b_sources = _sources_for_review_context(b_identifiers)
    person = storage.get_person(conn, a_canonical_id) or {}
    reasons = result.as_reasons()
    reasons.update(
        {
            "producer": producer,
            "match_type": result.evidence[0].level,
            "normalized_name": normalize_name_for_scoring(
                str(person.get("preferred_name") or "")
            ).lower(),
            "score": round(result.posterior, 6),
            "looks_like_owner": like_owner,
            "a_identifier_context": a_identifiers[:8],
            "b_identifier_context": b_identifiers[:8],
            "a_sources": a_sources,
            "b_sources": b_sources,
            "cross_provider": bool(a_sources and b_sources and set(a_sources) != set(b_sources)),
            "review_action": "confirm_or_reject_merge",
        }
    )
    reasons.update(extra or {})
    return reasons


def queue_scored_pair(
    conn: sqlite3.Connection,
    context: MatchContext,
    a_canonical_id: str,
    b_canonical_id: str,
    now: str,
    *,
    producer: str,
    force: bool = False,
    skip_shared_identifier: bool = False,
    extra: Mapping[str, Any] | None = None,
    override: matching.PersonEvidence | None = None,
) -> str:
    """Score a pair and queue it for review when the evidence earns it. Never merges.

    Returns ``queued`` | ``below_review`` | ``vetoed`` | ``shared_identifier`` | ``existing``.
    Every candidate producer goes through here, so one scorer and one veto check decide what
    reaches the owner. ``force`` is for policy exceptions (an ambiguous hard link) that are
    queued whatever their score; an owner veto still wins.
    """
    result, like_owner = _score_candidate(conn, context, a_canonical_id, b_canonical_id, override)
    if not (force or like_owner or matching.reaches_review(result)):
        return "below_review"
    if storage.person_pair_blocked(conn, a_canonical_id, b_canonical_id):
        return "vetoed"
    if skip_shared_identifier and (
        _identifier_key_set(conn, a_canonical_id) & _identifier_key_set(conn, b_canonical_id)
    ):
        return "shared_identifier"
    reasons = _candidate_reasons(
        conn, result, a_canonical_id, b_canonical_id, producer, like_owner, extra
    )
    inserted = merge_ops.queue_merge_candidate(
        conn, a_canonical_id, b_canonical_id, round(result.posterior, 6), reasons, now
    )
    return "queued" if inserted else "existing"


def _block_keys(
    record: matching.PersonEvidence, tables: matching.FrequencyTables
) -> dict[tuple[str, str], bool]:
    """Blocking keys — cheap groupings that contain every pair the scorer could queue.

    Maps each key to whether this record files a FULL name (given + family) under it.

    - ``name``: the whole name with spaces removed — exact full names, and a full name
      against the same name written without a space. Two single words under one ``name`` key
      are a shared given name at most, which only counts inside a shared context, so that
      pair is left to ``given@domain``.
    - ``alias``: surname plus each form the given name can take (itself, its nicknames, its
      sound) — nicknames and spelling variants. Relatives share a surname but no alias, so
      they are never paired and cannot crowd a block.
    - ``given+initial``: same given name, surnames starting alike — surname typos.
    - ``given@domain``: same given name at one small non-public mail domain — the only place
      a given name alone carries weight.
    """
    model = matching.DEFAULT_MODEL
    contexts = sorted(
        domain
        for domain in matching.work_domains(record, tables, model)
        if tables.people_at(domain) <= model.small_context_max
    )
    keys: dict[tuple[str, str], bool] = {}
    for observation in record.names:
        parsed = matching.parse_name(observation.value)
        if parsed is None:
            continue
        full = bool(parsed.surname)
        name_key = ("name", parsed.given + parsed.surname)
        keys[name_key] = keys.get(name_key, False) or full
        for domain in contexts:
            keys[("given@domain", f"{parsed.given}@{domain}")] = True
        if full:
            keys[("given+initial", f"{parsed.given} {parsed.surname[0]}")] = True
            for alias in matching.given_name_block_keys(parsed.given):
                keys[("alias", f"{parsed.surname}:{alias}")] = True
    return keys


def _corroborator_keys(
    record: matching.PersonEvidence, tables: matching.FrequencyTables
) -> set[tuple[str, str]]:
    """What, besides a name, two records can have in common without sharing an identifier."""
    keys = {("domain", d) for d in matching.work_domains(record, tables, matching.DEFAULT_MODEL)}
    keys.update(("org", " ".join(org.lower().split())) for org in record.orgs)
    keys.update(("city", " ".join(city.value.lower().split())) for city in record.cities)
    return keys


def _kept_members(
    members: list[str],
    evidence: Mapping[str, matching.PersonEvidence],
    tables: matching.FrequencyTables,
    anchor: str | None,
) -> list[str]:
    """The members of an oversized block worth keeping, at most ``MAX_BLOCK_MEMBERS``.

    Deterministic: the anchor (activation's one person) first, then members that share a
    corroborator — with the anchor when there is one, otherwise with any other member — then
    everyone else, each group in id order. A corroborated pair is therefore never cut off
    just because its ids sort late.
    """
    holders: dict[tuple[str, str], list[str]] = {}
    for member in members:
        for key in _corroborator_keys(evidence[member], tables):
            holders.setdefault(key, []).append(member)
    if anchor is None:
        corroborated = {m for group in holders.values() if len(group) > 1 for m in group}
    else:
        corroborated = {
            m for key in _corroborator_keys(evidence[anchor], tables) for m in holders[key]
        }
    ordered = sorted(members, key=lambda m: (m != anchor, m not in corroborated, m))
    return ordered[:MAX_BLOCK_MEMBERS]


def _blocked_pairs(
    evidence: Mapping[str, matching.PersonEvidence],
    tables: matching.FrequencyTables,
    only_id: str | None = None,
) -> tuple[list[tuple[str, str]], int]:
    """Candidate pairs sharing a blocking key, in stable order, plus truncated-block count.

    Bounded: no block contributes more than ``MAX_BLOCK_MEMBERS`` members' worth of pairs.
    """
    blocks: dict[tuple[str, str], dict[str, bool]] = {}
    for canonical_id in sorted(evidence):
        for key, full in _block_keys(evidence[canonical_id], tables).items():
            blocks.setdefault(key, {})[canonical_id] = full
    pairs: set[tuple[str, str]] = set()
    truncated = 0
    for key in sorted(blocks):
        full_name = blocks[key]
        members = list(full_name)
        if only_id is not None and only_id not in full_name:
            continue
        if len(members) > MAX_BLOCK_MEMBERS:
            truncated += 1
            members = _kept_members(members, evidence, tables, only_id)
        candidates = (
            ((only_id, other) for other in members if other != only_id)
            if only_id is not None
            else combinations(members, 2)
        )
        pairs.update((min(a, b), max(a, b)) for a, b in candidates if full_name[a] or full_name[b])
    return sorted(pairs), truncated


_OUTCOME_COUNTER = {
    "queued": "inserted",
    "below_review": "skipped_below_review",
    "vetoed": "skipped_vetoed",
    "shared_identifier": "skipped_shared_identifier",
    "existing": "skipped_existing",
}


def _queue_soft_pairs(
    conn: sqlite3.Connection,
    context: MatchContext,
    pairs: Iterable[tuple[str, str, matching.PersonEvidence]],
    now: str,
) -> int:
    """Score soft-key pairs against one snapshot; returns how many were queued.

    The new person is scored on the SIGNAL's own evidence: the shared soft key stays with its
    holder, so the stored record does not carry it. A pair whose either side is no longer a
    live person (merged or retired since the signal arrived) is dropped.
    """
    queued = 0
    for new_person_id, existing_id, signal_evidence in pairs:
        if new_person_id not in context.evidence or existing_id not in context.evidence:
            continue
        outcome = queue_scored_pair(
            conn,
            context,
            new_person_id,
            existing_id,
            now,
            producer="soft_key",
            override=signal_evidence,
        )
        queued += outcome == "queued"
    return queued


def generate_name_collision_merge_candidates(
    conn: sqlite3.Connection,
    now: str,
    *,
    only_id: str | None = None,
    deferred: DeferredSoftPairs | None = None,
) -> dict[str, int]:
    """Score every blocked pair of live people and queue the ones worth the owner's review.

    The ONE deterministic candidate producer: ingest, activation (``only_id``) and the bulk
    pass all end here, with frequency tables computed once from the store as it stands — and
    a batch's ``deferred`` soft-key pairs are scored here too, against that same snapshot.
    It never merges. A pair that already has a candidate row — pending, decided or retired —
    is not proposed again, and neither is a vetoed pair or one that shares an identifier.
    """
    context = match_context(conn)
    soft_key_inserted = 0
    if deferred is not None:
        soft_key_inserted = _queue_soft_pairs(conn, context, deferred.pairs, now)
        deferred.pairs.clear()
    pairs, truncated = _blocked_pairs(context.evidence, context.tables, only_id)
    summary = {
        "pairs_evaluated": len(pairs),
        "inserted": 0,
        "skipped_existing": 0,
        "skipped_vetoed": 0,
        "skipped_shared_identifier": 0,
        "skipped_below_review": 0,
        "blocks_truncated": truncated,
        "soft_key_inserted": soft_key_inserted,
    }
    for a_id, b_id in pairs:
        if storage.candidate_pair_exists(conn, a_id, b_id):
            vetoed = storage.is_pair_vetoed(conn, a_id, b_id)
            summary["skipped_vetoed" if vetoed else "skipped_existing"] += 1
            continue
        outcome = queue_scored_pair(
            conn,
            context,
            a_id,
            b_id,
            now,
            producer="name_block",
            skip_shared_identifier=True,
            extra={"no_shared_identifier": True},
        )
        summary[_OUTCOME_COUNTER[outcome]] += 1
    return summary


def _still_holds_record(
    conn: sqlite3.Connection,
    existing_id: str,
    normalized_pairs: list[tuple[RawIdentifier, str]],
) -> bool:
    """True when ``existing_id`` still holds every identifier of a record it was projected from.

    Guards the replay of a soft-only observation: its earlier projection answers again only
    while that person still carries all of the record's values. Agreement on soft values is
    never, by itself, record identity — the caller must already know this is a replay.
    """
    held = _identifier_key_set(conn, existing_id)
    incoming = {
        _identifier_review_key(
            {"identifier_type": ident.identifier_type.value, "normalized_value": normalized}
        )
        for ident, normalized in normalized_pairs
    }
    return incoming <= held


def resolve_soft_matches(
    conn: sqlite3.Connection,
    unique_soft: list[str],
    signal: IdentitySignal,
    normalized_pairs: list[tuple[RawIdentifier, str]],
    person_name: str,
    now: str,
    fts_available: bool = True,
    deferred: DeferredSoftPairs | None = None,
    replay_of: str | None = None,
) -> str:
    """A signal that shares only SOFT keys with existing people. Never attaches, never merges.

    A soft key (an organisation, a URL, an iMessage handle) is shared by many people, so it
    cannot say who a signal belongs to — not even together with a matching name, which two
    providers' different records can share. The signal becomes a NEW person, and each holder
    is scored against it by the probabilistic matcher — using the signal's own identifiers,
    since the shared key stays with its holder. Pairs at or above the review threshold are
    queued for the owner; vetoed pairs are never queued. No model call happens here.

    Inside a batch the pairs are only collected (``deferred``) and scored once the batch is
    in; called on its own, the signal is scored at once against the store as it stands.

    The one exception is an exact replay: ``replay_of`` is the person this very observation
    was projected to before (the caller's projection log says so). It answers again while
    that person still holds the record's values, so re-resolving a stale cache row does not
    mint a duplicate.
    """
    if replay_of in unique_soft and _still_holds_record(conn, replay_of, normalized_pairs):
        return replay_of

    new_person_id = _create_person(conn, signal, normalized_pairs, person_name, now, fts_available)
    signal_evidence = _signal_evidence(signal, normalized_pairs, person_name)
    pairs = [
        (new_person_id, existing_id, signal_evidence)
        for existing_id in unique_soft[:MAX_SOFT_MATCHES_SCORED]
    ]
    if deferred is None:
        _queue_soft_pairs(conn, match_context(conn), pairs, now)
    else:
        deferred.pairs.extend(pairs)
    return new_person_id


def _names_card_ambiguous(name_a: str, name_b: str) -> bool:
    """True when two CARD-ASSERTED person names are positive evidence of two people.

    The shared hard identifier is what authorises the merge; names can only VETO it. Only a
    comparable contradiction blocks: conflicting given names under one surname (the household
    address), incompatible full names (the reassigned address), or a kinship / generational
    title on one side. An opaque, derived, partial or missing name is not a contradiction —
    the identity-healing path (a Contacts card absorbing a raw calendar/chat identity) must
    keep working. Similar-sounding names clear nothing: there is no phonetic lift here.
    """
    return matching.names_contradict(name_a, name_b)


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
    source: str,
) -> str | None:
    """Move a multi-claimed identifier to a neutral cardless holder (the address entity).

    A value claimed by two incompatible Contacts cards (a household address, a reassigned
    corporate address, a shared line) is proof of NEITHER person. Its CURRENT tenure (the
    open rows) is repointed to a neutral stub person named by the value, and canonical-level
    veto pairs pin the stub against each claimant so a later bare re-observation can never
    fold it back into an arbitrary claimant. Returns the stub id, or ``None`` when the signal
    shares nothing with the claimants.

    History is never rewritten: a closed tenure is someone's recorded past ownership and
    stays exactly as it is. Each open row moves on its own (rowcount-verified) and leaves an
    ``identifier_quarantine`` audit row naming who held it and where it went.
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
        open_rows = conn.execute(
            "SELECT seq, canonical_id, identifier_type FROM identifiers "
            f"WHERE normalized_value = ? AND identifier_type IN ({placeholders}) "
            "AND valid_until IS NULL ORDER BY seq",
            (norm, *types),
        ).fetchall()
        for seq, holder, identifier_type in open_rows:
            storage.move_identifier_row(
                conn, int(seq), str(holder), stub_id, now, step="quarantine_disputed_identifier"
            )
            storage.write_correction(
                conn,
                correction_type="identifier_quarantine",
                entity_canonical_id=str(holder),
                entity_b_canonical_id=stub_id,
                reason="disputed shared identifier",
                source=source,
                now=now,
                field=str(identifier_type),
                old_value=norm,
                corrected_by="system",
            )
            touched.add(str(holder))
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
    contested_key: bool = False,
) -> str | None:
    """Resolve a hard-key match set that contains a vetoed, card-ambiguous or contested link.

    Returns ``None`` when nothing is blocked (caller proceeds with the normal hard-key
    absorb/merge). Otherwise — an owner veto, two incompatible Contacts cards, or ONE key
    answering for several people (``contested_key``) — NO merge happens at all and no
    existing membership moves. Every pair involved is queued as a reviewable
    ``merge_candidates`` row (never silent; a vetoed pair is never re-proposed); a
    card-ambiguous SHARED identifier is quarantined onto a neutral address-entity stub (so
    relationship attribution never picks an arbitrary claimant — ID-011/ID-016); and the
    signal attaches to:
      1. the canonical sharing the signal's own ``apple_contact_id`` (its own card), else
      2. a NEW stand-alone person — never an arbitrary claimant.
    Either way only the values nobody else holds are attached: a contested key stays with
    its holders (``insert_identifier`` records nothing for a value that is already held).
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

    if not blocked_pairs and not signal_blocked and not contested_key:
        return None

    # A card-ambiguous shared identifier is proof of neither claimant — quarantine it to a
    # neutral holder BEFORE creating/attaching, so no claimant (old or new) keeps it.
    ambiguous_claimants = [c for c, r in signal_blocked.items() if r == "card_ambiguous"]
    quarantine_stub: str | None = None
    if ambiguous_claimants and new_contact_ids:
        quarantine_stub = _quarantine_disputed_identifiers(
            conn, normalized_pairs, ambiguous_claimants, now, fts_available, signal.source
        )

    exact = next(
        (cid for cid in unique_hard if set(new_contact_ids) & set(infos[cid]["cards"])), None
    )
    if exact is not None:
        target = exact
        merge_ops.add_identifiers_from_signal(
            conn, target, signal, normalized_pairs, now, fts_available
        )
    else:
        target = _create_person(conn, signal, normalized_pairs, person_name, now, fts_available)

    if quarantine_stub is not None and quarantine_stub != target:
        # Pin the neutral holder against the NEW claimant too — a later re-observation of the
        # disputed value must never fold the address entity into either claimant.
        storage.veto_pair(conn, quarantine_stub, target, "disputed shared identifier", now)

    context = match_context(conn)

    def _queue(id_a: str, id_b: str, reason: str, shared: list[str]) -> None:
        queue_scored_pair(
            conn,
            context,
            id_a,
            id_b,
            now,
            producer="ambiguous_hard_link",
            force=True,
            extra={
                "source": "ambiguous_hard_link",
                "match_type": reason,
                "shared_identifier_types": shared,
            },
        )

    pair_reasons = {frozenset((id_a, id_b)): reason for id_a, id_b, reason in blocked_pairs}
    if contested_key:
        # One key, several holders: every pair of claimants is a question, blocked or not.
        for id_a, id_b in combinations(unique_hard, 2):
            pair_reasons.setdefault(frozenset((id_a, id_b)), "contested_key")
    for id_a, id_b in combinations(unique_hard, 2):
        reason = pair_reasons.get(frozenset((id_a, id_b)), "veto")
        if reason == "veto":
            continue  # unblocked, or explicitly rejected — never re-propose a rejection
        _queue(
            id_a,
            id_b,
            reason,
            sorted(set(infos[id_a]["shared_types"]) | set(infos[id_b]["shared_types"])),
        )
    for cid in unique_hard:
        reason = signal_blocked.get(cid, "contested_key" if contested_key else "veto")
        if reason == "veto" or target in unique_hard:
            continue
        _queue(cid, target, reason, infos[cid]["shared_types"])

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
    now: str,
    fts_available: bool = False,
    relationship_context_reader: Any | None = None,
    deferred: DeferredSoftPairs | None = None,
    replay_of: str | None = None,
) -> str:
    """Resolve one signal to its canonical, then raise any name-stub review question.

    Must be called inside a transaction, and NEVER makes a model or network call
    (first-run-critical-path D3). No score, however high, attaches or merges.
    ``relationship_context_reader`` is accepted for call compatibility and ignored.
    ``replay_of`` is the person this exact observation was projected to earlier, when the
    caller's projection log knows one — see :func:`resolve_soft_matches`.
    """
    canonical_id_str = _resolve_signal(
        conn, signal, now, fts_available, deferred=deferred, replay_of=replay_of
    )
    _queue_name_stub_candidates(conn, signal, canonical_id_str, now)
    return canonical_id_str


def _queue_name_stub_candidates(
    conn: sqlite3.Connection,
    signal: IdentitySignal,
    canonical_id_str: str,
    now: str,
) -> None:
    """Ask the owner about people NAMED by a raw handle this signal carries as an identifier.

    A person whose only name is a raw handle (a Slack ``U0…`` minted while the provider's auth
    was incomplete) may be the identity that handle belongs to — but a display name stores no
    provider namespace or account key, so equality with it proves nothing and never joins the
    hard-match set. The pair goes to review instead; an owner veto still wins. A value whose
    ownership is time-sliced is skipped: someone named by a transferred address is its prior
    holder, already known to be a different person.
    """
    stubs: list[str] = []
    for ident in signal.identifiers:
        if MERGE_TIER[ident.identifier_type] != "hard" or not is_opaque_identity_name(ident.value):
            continue
        if storage.value_has_sliced_ownership(
            conn, ident.identifier_type.value, normalize_identifier(ident)
        ):
            continue
        stubs.extend(storage.lookup_opaque_name_stubs(conn, ident.value))
    stubs = [
        stub
        for stub in dict.fromkeys(stubs)
        if stub != canonical_id_str and not storage.is_person_forgotten(conn, stub)
    ]
    if not stubs:
        return
    context = match_context(conn)
    for stub in stubs:
        queue_scored_pair(
            conn,
            context,
            canonical_id_str,
            stub,
            now,
            producer="opaque_name_stub",
            force=True,
            extra={"source": "opaque_name_stub", "match_type": "name_equals_identifier"},
        )


def _resolve_signal(
    conn: sqlite3.Connection,
    signal: IdentitySignal,
    now: str,
    fts_available: bool,
    *,
    deferred: DeferredSoftPairs | None,
    replay_of: str | None,
) -> str:
    """Main per-signal dispatch. Returns canonical_id string.

    Soft matches are PARKED as pending merge candidates — the resolve path holds no model
    handle. ``replay_of`` is consulted only on the soft-key path.

    Routing:
    1. Normalize all identifiers.
    2. Hard-key path: any match → add identifiers / merge (the ONLY automatic attach/merge).
    3. Soft-key-only path: a new person plus scored review candidates — never an attach.
    4. No matches: a new person. Name evidence is scored by the post-projection candidate
       producer and can only ever reach the review queue.
    5. After resolving canonical, extract and record name variant.
    """
    observed_pairs = [(ident, normalize_identifier(ident)) for ident in signal.identifiers]
    # The shared ingest boundary: a malformed value (an "email" that is not an address, a
    # filler account id) is neither looked up nor attached. The observation stays, as
    # evidence, in the append-only candidate log this signal was just written to.
    normalized_pairs: list[tuple[RawIdentifier, str]] = [
        (ident, norm_val)
        for ident, norm_val in observed_pairs
        if is_usable_key(ident.identifier_type.value, norm_val)
    ]
    if len(normalized_pairs) != len(observed_pairs):
        held = [i.identifier_type.value for i, v in observed_pairs if (i, v) not in normalized_pairs]
        logger.info(
            "malformed_identifiers_held",
            extra={"count": len(held), "identifier_types": sorted(set(held)), "source": signal.source},
        )

    hard_pairs = [(i, v) for i, v in normalized_pairs if MERGE_TIER[i.identifier_type] == "hard"]
    soft_pairs = [(i, v) for i, v in normalized_pairs if MERGE_TIER[i.identifier_type] == "soft"]

    # ── Hard-key path ──────────────────────────────────
    hard_matched: list[str] = []
    attribution_matched: list[str] = []
    contested_key = False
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
            # across two canonical IDs (split-record case). One key answering for several
            # people identifies none of them: the holders are claimants, never merged.
            holders = storage.lookup_email_any_type(
                conn, norm_val, as_of=iso_utc(ident.observed_at)
            )
            contested_key = contested_key or len(holders) > 1
            hard_matched.extend(holders)
        else:
            cid = storage.lookup_identifier(
                conn, ident.identifier_type.value, norm_val, as_of=iso_utc(ident.observed_at)
            )
            if cid:
                hard_matched.append(cid)

    unique_hard = list(dict.fromkeys(hard_matched))
    forgotten = [cid for cid in unique_hard if storage.is_person_forgotten(conn, cid)]
    if forgotten:
        # A tombstoned key authorizes no merge. With a live holder present the record is
        # theirs and the forgotten person's value stays where it is (a held value is never
        # attached to someone else). A record of forgotten people only stays on one
        # tombstone, so the suppression binding survives and nobody is revived or merged.
        unique_hard = [cid for cid in unique_hard if cid not in forgotten] or forgotten[:1]
        contested_key = contested_key and len(unique_hard) > 1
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
            contested_key=contested_key,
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
        # A review candidate is closed as ``merged`` only by ``execute_merge``, for the exact
        # pair, inside the merge transaction — never by a value two live people share.
        _record_name_variant(conn, canonical_id_str, signal, now, fts_available=fts_available)
        return canonical_id_str

    # ── Soft-key lookups ───────────────────────────────
    soft_matched: list[str] = []
    for ident, norm_val in soft_pairs:
        cid = storage.lookup_identifier(
            conn, ident.identifier_type.value, norm_val, as_of=iso_utc(ident.observed_at)
        )
        if cid:
            soft_matched.append(cid)

    unique_soft = [
        cid
        for cid in dict.fromkeys(soft_matched)
        if not storage.is_person_forgotten(conn, cid)
    ]

    if not unique_soft:
        # ── Create new person ──────────────────────────
        # No identifier matched. A name, however rare, never attaches a signal to an existing
        # person: the post-projection candidate producer scores the new person against the
        # store and queues what is worth the owner's review.
        canonical_id_str = _create_person(
            conn,
            signal,
            normalized_pairs,
            person_name,
            now,
            fts_available,
        )
        _record_name_variant(conn, canonical_id_str, signal, now, fts_available=fts_available)
        return canonical_id_str

    # ── Soft-key path ──────────────────────────────────
    canonical_id_str = resolve_soft_matches(
        conn,
        unique_soft,
        signal,
        normalized_pairs,
        person_name,
        now,
        fts_available,
        deferred,
        replay_of=replay_of,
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
    # The correction may have been made on a person since merged into this one: it is read
    # through the merge lineage, and a disagreement inside the lineage blocks promotion too.
    owner_name, _inherited, held = storage.effective_owner_preferred_name(conn, canonical_id)
    if owner_name is not None or held:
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
    _person_name: str,
    now: str,
) -> bool:
    """Post-activation near-duplicate review (first-run-critical-path D2).

    A card activated onto an existing canonical resolves on its own hard key, so nothing else
    would compare its name with the rest of the store. This runs the one candidate producer
    for that person alone — candidates only, never a merge, vetoes honored.
    """
    summary = generate_name_collision_merge_candidates(conn, now, only_id=canonical_id)
    return summary["inserted"] > 0


def rescore_pending_candidates(
    conn: sqlite3.Connection, now: str, *, apply: bool = False
) -> dict[str, Any]:
    """Re-score pending candidates the current model did not produce; retire the weak ones.

    A legacy candidate (no ``model_version`` in its reasons, or an older one) is scored by the
    current model. One that would not be queued today is retired as ``superseded`` — its row,
    reasons and score stay, with an ``fs_rescore`` evidence entry saying why. One that still
    earns review keeps its place: its score becomes the posterior and its reasons the new
    explanation, with the old score and reasons preserved inside. Policy candidates (an
    ambiguous hard link, a blocked owner stamp) are left alone. Dry-run unless ``apply``.
    """
    if apply:
        storage.supersede_dead_candidates(conn)
    context = match_context(conn)
    retired_by_level: dict[str, int] = {}
    summary: dict[str, Any] = {
        "applied": apply,
        "pending": 0,
        "skipped_current": 0,
        "skipped_policy": 0,
        "legacy": 0,
        "kept": 0,
        "retired": 0,
        "retired_by_name_level": retired_by_level,
        "model_version": matching.MODEL_VERSION,
        "review_threshold": matching.REVIEW_THRESHOLD,
    }
    for candidate in storage.get_pending_candidates(conn):
        summary["pending"] += 1
        legacy_reasons = candidate["reasons"]
        if legacy_reasons.get("model_version") == matching.MODEL_VERSION:
            summary["skipped_current"] += 1
            continue
        if (
            legacy_reasons.get("source") in _POLICY_CANDIDATE_SOURCES
            or "owner_stamp_blocked" in legacy_reasons
        ):
            summary["skipped_policy"] += 1
            continue
        summary["legacy"] += 1
        a_id, b_id = str(candidate["a_canonical_id"]), str(candidate["b_canonical_id"])
        result, like_owner = _score_candidate(conn, context, a_id, b_id)
        if like_owner or matching.reaches_review(result):
            summary["kept"] += 1
            if apply:
                reasons = _candidate_reasons(
                    conn,
                    result,
                    a_id,
                    b_id,
                    "rescore",
                    like_owner,
                    {"legacy_score": candidate["score"], "legacy_reasons": legacy_reasons},
                )
                conn.execute(
                    "UPDATE merge_candidates SET score = ?, reasons = ?, updated_at = ? "
                    "WHERE id = ?",
                    (round(result.posterior, 6), json.dumps(reasons), now, candidate["id"]),
                )
            continue
        summary["retired"] += 1
        name_level = result.evidence[0].level
        retired_by_level[name_level] = retired_by_level.get(name_level, 0) + 1
        if apply:
            storage.append_candidate_evidence(
                conn,
                candidate["id"],
                {
                    "ts": now,
                    "kind": "fs_rescore",
                    "model_version": matching.MODEL_VERSION,
                    "posterior": round(result.posterior, 6),
                    "review_threshold": matching.REVIEW_THRESHOLD,
                    "name_level": name_level,
                    "outcome": "superseded_below_review_threshold",
                },
                candidate["score"],
            )
            storage.update_candidate_status(conn, candidate["id"], "superseded")
    return summary
