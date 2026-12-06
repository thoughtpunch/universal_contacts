"""What the owner sees when reviewing a suggested match, shared by the CLI and the MCP server.

Presentation only. The scorer (``matching.py``) decides; this module turns its structured
evidence lines (``family``, ``level``, ``weight``, ``suppressed``) into owner language, puts a
word on a confidence, groups chained pairs into one decision, and words error next-steps for
the surface they appear on. :func:`accept_candidate` is the one writer, and it goes through the
same preview token and merge machinery as every other confirmed merge.
"""

from __future__ import annotations

import hmac
import re
from typing import Any

from universal_contacts import matching
from universal_contacts.engine import PeopleEngine
from universal_contacts.errors import InvalidCandidateStateError, MergeConfirmationError
from universal_contacts.same_person import preview_merge
from universal_contacts.schemas.errors import UniversalContactsError
from universal_contacts.schemas.identity import PersonSummary

OPEN_STATUSES = ("pending", "asked")
_PREVIEW_AGAIN = "Preview the match again (explain_match) and use the new token."

# ── Owner-language explanations ───────────────────────────────────────────────

_SENTENCES = {
    "name.exact_full_name": "Same full name",
    "name.nickname_exact_surname": "Same surname, and one first name is a nickname of the other",
    "name.typo_one_component": "Same name apart from a small spelling difference",
    "name.given_only_small_context": "Same first name at the same small company",
    "name.surname_agree_given_conflict": (
        "Different first names with the same surname — likely relatives"
    ),
    "name.incompatible": "The names do not match",
    "title.kinship_or_generation_mismatch": (
        "A family title such as Uncle or Jr. is on one record only — likely relatives"
    ),
    "title.honorific_one_side": "A title such as Dr. is on one record only",
    "email.exact_mailbox": "Same email address",
    "email.same_small_domain": "Both at the same small company domain",
    "email.same_large_domain": "Both at the same company domain, which many people share",
    "email.same_employer": "Same employer",
    "email.conflict": "Different companies",
    "phone.same_number": "Same phone number",
    "phone.conflict": "Different phone numbers",
    "account.same_handle": "Same account on the same service",
    "account.conflict": "Different accounts on the same service",
    "city.same_city": "Same city",
    "city.conflict": "Different cities",
}
#: Wording used instead when the scorer's line says how many people share the context.
_COUNTED = {
    "email.same_small_domain": "Both at a {n}-person company domain",
    "email.same_large_domain": "Both at a company domain shared by {n} people",
    "name.given_only_small_context": "Same first name at a {n}-person company",
}
#: Agreeing name levels whose weight moves with how common the name is in the owner's store.
_FREQUENCY_ADJUSTED = ("name.exact_full_name", "name.nickname_exact_surname",
                       "name.typo_one_component")
_COUNTED_ONCE = "Some of this evidence repeats other evidence, so it is counted once."
_NO_EVIDENCE = "No detailed evidence was recorded for this suggestion."
_LOOKS_LIKE_OWNER = "This looks like you: your own name at a mail domain you already use"


def confidence(score: float) -> dict[str, Any]:
    """A percentage and a word: very likely (85%+), likely (60%+), unsure."""
    label = "very likely" if score >= 0.85 else "likely" if score >= 0.60 else "unsure"
    return {"percent": round(score * 100), "label": label}


def _sentence(line: dict[str, Any]) -> str:
    key = f"{line.get('family')}.{line.get('level')}"
    why = str(line.get("why") or "")
    counted = re.search(r"(\d+) people", why) if key in _COUNTED else None
    if counted:
        return _COUNTED[key].format(n=counted.group(1))
    # A level this module has no sentence for keeps the scorer's own words.
    text = _SENTENCES.get(key) or (why[:1].upper() + why[1:]) or key
    if key in _FREQUENCY_ADJUSTED and not line.get("suppressed"):
        shift = float(line.get("weight") or 0.0) - matching.DEFAULT_MODEL.levels[key].weight
        if shift >= 1.0:
            text += ", and it's a rare one"
        elif shift <= -1.0:
            text += ", but it's a common one"
    return text


def owner_explanation(reasons: dict[str, Any], score: float) -> dict[str, Any]:
    """Explain one scored pair in the owner's words. Pure and deterministic.

    Evidence that adds to the match goes in ``reasons_for``, evidence against it in
    ``reasons_against`` (strongest first); a field missing on one side says nothing and is
    left out. The structured evidence stays available next to this, not replaced by it.
    """
    lines = [line for line in reasons.get("evidence") or [] if isinstance(line, dict)]
    lines.sort(key=lambda line: -abs(float(line.get("weight") or 0.0)))
    supports = [_sentence(line) for line in lines if float(line.get("weight") or 0.0) > 0]
    against = [_sentence(line) for line in lines if float(line.get("weight") or 0.0) < 0]
    notes = [_COUNTED_ONCE] if any(line.get("suppressed") for line in lines) else []
    like_owner = bool(reasons.get("looks_like_owner"))
    if like_owner:
        supports.insert(0, _LOOKS_LIKE_OWNER)
    if not supports and not against:
        notes.append(_NO_EVIDENCE)
    level = confidence(score)
    return {
        "confidence_percent": level["percent"],
        "confidence_label": level["label"],
        "looks_like_owner": like_owner,
        "headline": "; ".join((supports or against or notes)[:2]).rstrip(".") + ".",
        "reasons_for": supports,
        "reasons_against": against,
        "notes": notes,
    }


# ── Candidates as the owner reviews them ──────────────────────────────────────


def person_card(
    person: PersonSummary | None, canonical_id: str, *, is_owner: bool
) -> dict[str, Any]:
    """Name, identifiers and sources of one record in a suggested pair."""
    identifiers = person.identifiers if person else []
    emails = [i.value for i in identifiers if "email" in i.identifier_type.value]
    phones = [i.value for i in identifiers if i.identifier_type.value == "phone_e164"]
    return {
        "canonical_id": canonical_id,
        "preferred_name": person.preferred_name if person else "(record no longer available)",
        "is_owner": is_owner,
        "emails": list(dict.fromkeys(emails)),
        "phones": list(dict.fromkeys(phones)),
        "identifiers": [
            {"type": i.identifier_type.value, "value": i.value, "source": i.source}
            for i in identifiers
        ],
        "sources": sorted({i.source for i in identifiers}),
    }


def candidate_view(engine: PeopleEngine, row: dict[str, Any]) -> dict[str, Any]:
    """One candidate with both records and the owner explanation beside the stored evidence."""
    owner = engine.get_owner_id()
    owner_id = str(owner) if owner else None
    explanation = owner_explanation(row.get("reasons") or {}, float(row["score"]))
    a_id, b_id = str(row["a_canonical_id"]), str(row["b_canonical_id"])
    return {
        "candidate_id": row["id"],
        "id": row["id"],
        "status": row["status"],
        "score": row["score"],
        "confidence_percent": explanation["confidence_percent"],
        "confidence_label": explanation["confidence_label"],
        "looks_like_owner": explanation["looks_like_owner"],
        "headline": explanation["headline"],
        "owner_explanation": explanation,
        "a_canonical_id": a_id,
        "b_canonical_id": b_id,
        "person_a": person_card(engine.find_person(a_id), a_id, is_owner=a_id == owner_id),
        "person_b": person_card(engine.find_person(b_id), b_id, is_owner=b_id == owner_id),
        "reasons": row.get("reasons") or {},
    }


def open_candidates(
    engine: PeopleEngine,
    *,
    min_score: float = 0.0,
    owner_only: bool = False,
) -> list[dict[str, Any]]:
    """Open suggestions in review order: "looks like you" first, then by confidence.

    Suggestions the owner skipped earlier (status ``asked``) come after everything not yet seen.
    """
    rows = engine.get_pending_candidates() + engine.get_deferred_candidates()
    return [
        row
        for row in rows
        if row["score"] >= min_score
        and (not owner_only or (row.get("reasons") or {}).get("looks_like_owner"))
    ]


def resolve_candidate_id(engine: PeopleEngine, reference: str) -> str:
    """A full candidate ID, or a prefix of 8+ characters that names exactly one open one."""
    matches = [row["id"] for row in open_candidates(engine) if row["id"].startswith(reference)]
    return matches[0] if len(matches) == 1 and len(reference) >= 8 else reference


def cluster_candidates(rows: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """Group pairs that chain together (A–B, B–C) so N records of one person are one decision.

    Groups keep queue order: a group sits where its first pair sat.
    """
    parent: dict[str, str] = {}

    def root(node: str) -> str:
        while parent.setdefault(node, node) != node:
            node = parent[node]
        return node

    for row in rows:
        parent[root(str(row["a_canonical_id"]))] = root(str(row["b_canonical_id"]))
    groups: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        groups.setdefault(root(str(row["a_canonical_id"])), []).append(row)
    return list(groups.values())


def open_candidate(engine: PeopleEngine, candidate_id: str) -> dict[str, Any]:
    """The stored candidate, if it is still an open question."""
    candidate = engine.explain_match(candidate_id)
    if candidate["status"] not in OPEN_STATUSES:
        raise InvalidCandidateStateError(
            f"This suggestion was already decided (status: {candidate['status']}).",
            details={"step": "review", "user_action": "List the open suggestions."},
        )
    return candidate


def accept_candidate(
    engine: PeopleEngine,
    candidate_id: str,
    confirmation_token: str,
    *,
    source: str,
    preferred_name: str | None = None,
) -> dict[str, Any]:
    """Merge an open candidate the owner confirmed; return a receipt an undo can use.

    The token is the one from the merge preview the owner saw. If either record changed since,
    nothing is merged. ``preferred_name`` renames the surviving person afterwards.
    """
    candidate = open_candidate(engine, candidate_id)
    a_id, b_id = str(candidate["a_canonical_id"]), str(candidate["b_canonical_id"])
    expected = preview_merge(engine, a_id, b_id)["confirmation_token"]
    if expected is None or not hmac.compare_digest(confirmation_token, expected):
        raise MergeConfirmationError(
            "This candidate changed since the preview, or the token is wrong. Nothing was merged.",
            details={"step": "accept_candidate", "user_action": _PREVIEW_AGAIN},
        )
    winner = str(engine.accept_merge(candidate_id, source=source, confirmation_token=expected))
    if preferred_name:
        engine.correct_person(
            winner, "preferred_name", preferred_name, "Owner chose this name at merge", source
        )
    return {
        "canonical_id": winner,
        "merged_canonical_id": b_id if winner == a_id else a_id,
        "merge_event_id": engine.list_merges(winner, limit=1)[0]["event_id"],
        "candidate_id": candidate_id,
    }


# ── Errors worded for the surface they appear on ──────────────────────────────

_GENERIC_ACTION = "Check the arguments and try again."
#: Domain errors sometimes name one front end's commands. Each surface swaps in its own.
_WORDING: dict[str, tuple[tuple[str, str], ...]] = {
    "mcp": (
        (
            "`universal-contacts split <person> <row ids> --identifier-rows`",
            "split(reference, identifier_row_ids) with row IDs from list_identifiers",
        ),
        ("(`universal-contacts merges`, or `history <person>`)", "(list_merges)"),
        ("Run `universal-contacts health`", "Call get_status"),
        ("`universal-contacts merges`", "list_merges"),
        ("`universal-contacts set-owner <id> --confirm`", "set_owner(reference)"),
        ("`universal-contacts whoami`", "get_status"),
        ("; on the command line, --phone-region)", ")"),
    ),
    "cli": (
        (_PREVIEW_AGAIN, "Try again."),
        ("merge them (propose_merge, then merge_people)", "merge them with `{prog} same-person`"),
        ("set-owner <id> --confirm", "set-owner <id> --yes"),
        ("universal-contacts ", "{prog} "),
    ),
}


def reword(value: Any, surface: str, prog: str = "ucontacts") -> Any:
    """Rewrite every ``user_action`` inside a result or error detail for one surface."""
    if isinstance(value, list):
        return [reword(item, surface, prog) for item in value]
    if not isinstance(value, dict):
        return value
    worded = {key: reword(item, surface, prog) for key, item in value.items()}
    action = worded.get("user_action")
    if isinstance(action, str):
        for old, new in _WORDING[surface]:
            action = action.replace(old, new.format(prog=prog))
        worded["user_action"] = action
    return worded


def error_payload(
    exc: UniversalContactsError, surface: str, prog: str = "ucontacts"
) -> dict[str, Any]:
    """A domain error as data: type, stable code, message, and details with a next step."""
    details = reword({"user_action": _GENERIC_ACTION, **exc.details}, surface, prog)
    if surface == "mcp":
        details.pop("fix_commands", None)  # shell commands; an MCP client has no shell
    return {"error": type(exc).__name__, "code": exc.code, "message": str(exc), "details": details}
