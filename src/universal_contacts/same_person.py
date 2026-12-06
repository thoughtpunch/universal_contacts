"""Owner-confirmed "these two are the same person" merges.

Two steps, so any caller (CLI, MCP client, agent) can put a human in the loop without special
client support:

1. :func:`preview_merge` resolves both references (ID, email, phone, exact name or alias), picks
   the survivor with the same rule as automatic merges (the owner, else the oldest record), and
   returns what would happen plus a confirmation token bound to the current state of both records.
2. :func:`confirm_merge` recomputes the preview and merges only if the token still matches. If
   either record changed in between (an identifier added, a rename, an intervening merge), the
   token no longer matches and nothing is written.

A pair the owner previously declared distinct (a veto) is reported as blocked and gets no token:
this module never overrides an earlier owner decision.
"""

from __future__ import annotations

import hashlib
import hmac
import json
from typing import Any

from universal_contacts import storage
from universal_contacts.engine import PeopleEngine
from universal_contacts.errors import MergeConfirmationError, MergeError
from universal_contacts.schemas.identity import PersonSummary

_BLOCKED_VETO = "You previously marked these as different people."
_BLOCKED_SAME = "Both references resolve to the same person."


def _person_view(person: PersonSummary) -> dict[str, Any]:
    return {
        "canonical_id": str(person.canonical_id),
        "preferred_name": person.preferred_name,
        "identifiers": sorted(
            f"{identifier.identifier_type.value}:{identifier.value}"
            for identifier in person.identifiers
        ),
    }


def _survivor_first(
    engine: PeopleEngine, a: PersonSummary, b: PersonSummary
) -> tuple[PersonSummary, PersonSummary]:
    conn = engine._conn_or_raise()
    owner = storage.get_owner_id(conn)
    a_id, b_id = str(a.canonical_id), str(b.canonical_id)
    if owner in (a_id, b_id):
        return (a, b) if owner == a_id else (b, a)
    rows = conn.execute(
        "SELECT id FROM persons WHERE id IN (?, ?) ORDER BY created_at ASC, rowid ASC",
        (a_id, b_id),
    ).fetchall()
    return (a, b) if str(rows[0][0]) == a_id else (b, a)


def _token(keep: dict[str, Any], merge: dict[str, Any]) -> str:
    payload = json.dumps({"keep": keep, "merge": merge}, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(payload.encode()).hexdigest()[:16]


def preview_merge(engine: PeopleEngine, reference_a: str, reference_b: str) -> dict[str, Any]:
    """Describe the merge of two people without writing anything."""
    a = engine.resolve_reference(reference_a)
    b = engine.resolve_reference(reference_b)
    if a.canonical_id == b.canonical_id:
        view = _person_view(a)
        return {"blocked": _BLOCKED_SAME, "keep": view, "merge": view, "confirmation_token": None}
    keep, merge = _survivor_first(engine, a, b)
    keep_view, merge_view = _person_view(keep), _person_view(merge)
    conn = engine._conn_or_raise()
    blocked = (
        _BLOCKED_VETO
        if storage.person_pair_blocked(conn, keep_view["canonical_id"], merge_view["canonical_id"])
        else None
    )
    moving = [i for i in merge_view["identifiers"] if i not in keep_view["identifiers"]]
    return {
        "blocked": blocked,
        "keep": keep_view,
        "merge": merge_view,
        "result_name": keep_view["preferred_name"],
        "identifiers_moving": moving,
        "summary": (
            f"Merge {merge_view['preferred_name']!r} into {keep_view['preferred_name']!r}: "
            f"{len(moving)} identifier(s) move and one person remains."
        ),
        "confirmation_token": None if blocked else _token(keep_view, merge_view),
    }


def confirm_merge(
    engine: PeopleEngine,
    reference_a: str,
    reference_b: str,
    confirmation_token: str,
    *,
    source: str,
) -> dict[str, Any]:
    """Merge the pair previewed with ``confirmation_token``; refuse if anything changed."""
    preview = preview_merge(engine, reference_a, reference_b)
    if preview["blocked"]:
        raise MergeError(
            preview["blocked"],
            details={"step": "confirm_merge", "user_action": "Nothing was merged."},
        )
    expected = preview["confirmation_token"]
    if not hmac.compare_digest(str(confirmation_token), str(expected)):
        raise MergeConfirmationError(
            "These records changed since the preview, or the token is wrong. Nothing was merged.",
            details={
                "step": "confirm_merge",
                "user_action": "Preview the merge again and confirm the new preview.",
            },
        )
    keep_id = preview["keep"]["canonical_id"]
    merge_id = preview["merge"]["canonical_id"]
    correction_id = engine.merge_persons(
        keep_id, merge_id, "Owner confirmed these are the same person", source
    )
    return {
        "canonical_id": keep_id,
        "merged_canonical_id": merge_id,
        "correction_id": correction_id,
    }
