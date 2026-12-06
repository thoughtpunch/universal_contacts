"""Owner-confirmed "these two are the same person" merges.

Two steps, so any caller (CLI, MCP client, agent) can put a human in the loop without special
client support:

1. :func:`preview_merge` resolves both references (ID, email, phone, exact name or alias), picks
   the survivor with the same rule as automatic merges (the owner, else the oldest record), and
   returns what would happen plus a confirmation token bound to the current state of both records.
2. :func:`confirm_merge` recomputes the preview and merges only if the token still matches. If
   either record changed in between (an identifier added, a rename, an intervening merge), the
   token no longer matches and nothing is written.

A pair the owner previously declared distinct (a veto, including the veto an undone merge leaves
behind) is reported as blocked and gets no token. Only an explicit ``override_veto=True`` from
the owner lifts that: the preview then shows the earlier reason, the override is bound into the
token, and the merge records a ``veto_override`` correction.
"""

from __future__ import annotations

import hashlib
import hmac
import json
from typing import Any

from universal_contacts import merge as merge_ops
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


def _merge_state(
    engine: PeopleEngine, keep_id: str, merge_id: str, *, overriding: bool
) -> dict[str, Any]:
    """Everything else the merge reads or rewrites, so a change to any of it voids the token."""
    conn = engine._conn_or_raise()
    ids = (keep_id, merge_id)
    return {
        "override_veto": overriding,
        "owner": storage.get_owner_id(conn),
        "names": sorted(
            (str(r[0]), str(r[1]))
            for r in conn.execute(
                "SELECT canonical_id, variant FROM name_variants WHERE canonical_id IN (?, ?)", ids
            )
        ),
        "vetoes": sorted(
            (str(r[0]), str(r[1]))
            for r in conn.execute(
                "SELECT a_canonical_id, b_canonical_id FROM veto_pairs "
                "WHERE a_canonical_id IN (?, ?) OR b_canonical_id IN (?, ?)",
                (*ids, *ids),
            )
        ),
    }


def _survivor_first(
    engine: PeopleEngine, a: PersonSummary, b: PersonSummary
) -> tuple[PersonSummary, PersonSummary]:
    # The same rule the merge itself applies (owner, else the older record).
    a_id, b_id = str(a.canonical_id), str(b.canonical_id)
    survivor_id, _absorbed_id = merge_ops.pick_survivor(engine._conn_or_raise(), a_id, b_id)
    return (a, b) if survivor_id == a_id else (b, a)


def _token(keep: dict[str, Any], merge: dict[str, Any], state: dict[str, Any]) -> str:
    payload = json.dumps(
        {"keep": keep, "merge": merge, "state": state}, sort_keys=True, ensure_ascii=False
    )
    return hashlib.sha256(payload.encode()).hexdigest()[:16]


def _discard(fn: Any) -> Any:
    def run() -> None:
        fn()

    return run


def preview_merge(
    engine: PeopleEngine, reference_a: str, reference_b: str, *, override_veto: bool = False
) -> dict[str, Any]:
    """Describe the merge of two people without writing anything.

    ``override_veto`` is the owner saying "I know I marked these as different (or undid this
    merge); merge them anyway". It only has an effect on a vetoed pair.
    """
    a = engine.resolve_reference(reference_a)
    b = engine.resolve_reference(reference_b)
    if a.canonical_id == b.canonical_id:
        view = _person_view(a)
        return {"blocked": _BLOCKED_SAME, "keep": view, "merge": view, "confirmation_token": None}
    keep, merge = _survivor_first(engine, a, b)
    keep_view, merge_view = _person_view(keep), _person_view(merge)
    conn = engine._conn_or_raise()
    keep_id, merge_id = keep_view["canonical_id"], merge_view["canonical_id"]
    vetoed = storage.person_pair_blocked(conn, keep_id, merge_id)
    overriding = vetoed and override_veto
    blocked = _BLOCKED_VETO if vetoed and not overriding else None
    moving = [i for i in merge_view["identifiers"] if i not in keep_view["identifiers"]]
    summary = (
        f"Merge {merge_view['preferred_name']!r} into {keep_view['preferred_name']!r}: "
        f"{len(moving)} identifier(s) move and one person remains."
    )
    veto_override = None
    if overriding:
        reasons = storage.pair_veto_reasons(conn, keep_id, merge_id)
        veto_override = {"reasons": reasons}
        summary += " This overrides your earlier decision that they are different people: " + (
            "; ".join(reasons) + "."
        )
    return {
        "blocked": blocked,
        "keep": keep_view,
        "merge": merge_view,
        "result_name": keep_view["preferred_name"],
        "identifiers_moving": moving,
        "veto_override": veto_override,
        "summary": summary,
        "confirmation_token": None
        if blocked
        else _token(
            keep_view,
            merge_view,
            _merge_state(engine, keep_id, merge_id, overriding=overriding),
        ),
    }


def confirm_merge(
    engine: PeopleEngine,
    reference_a: str,
    reference_b: str,
    confirmation_token: str,
    *,
    source: str,
    override_veto: bool = False,
) -> dict[str, Any]:
    """Merge the pair previewed with ``confirmation_token``; refuse if anything changed.

    The token is checked twice: once up front (a cheap early refusal) and again under the
    merge's write lock, so no write can land between the check and the merge. Pass the same
    ``override_veto`` the preview was made with.
    """

    def check() -> dict[str, Any]:
        preview = preview_merge(engine, reference_a, reference_b, override_veto=override_veto)
        if preview["blocked"]:
            raise MergeError(
                preview["blocked"],
                details={"step": "confirm_merge", "user_action": "Nothing was merged."},
            )
        if not hmac.compare_digest(str(confirmation_token), str(preview["confirmation_token"])):
            raise MergeConfirmationError(
                "These records changed since the preview, or the token is wrong. "
                "Nothing was merged.",
                details={
                    "step": "confirm_merge",
                    "user_action": "Preview the merge again and confirm the new preview.",
                },
            )
        return preview

    preview = check()
    keep_id = preview["keep"]["canonical_id"]
    merge_id = preview["merge"]["canonical_id"]
    correction_id = engine.merge_persons(
        keep_id,
        merge_id,
        "Owner confirmed these are the same person",
        source,
        precondition=_discard(check),
        confirmation_token=str(confirmation_token),
        override_veto=preview["veto_override"] is not None,
    )
    # The merge correction points at the merge event it recorded (what an undo takes).
    merge_event_id = engine._conn_or_raise().execute(
        "SELECT new_value FROM corrections WHERE correction_id = ?", (correction_id,)
    ).fetchone()[0]
    return {
        "canonical_id": keep_id,
        "merged_canonical_id": merge_id,
        "correction_id": correction_id,
        "merge_event_id": merge_event_id,
    }


def confirm_candidate_merge(
    engine: PeopleEngine, candidate_id: str, confirmation_token: str, *, source: str
) -> str:
    """Accept a review candidate previewed with ``confirmation_token``; return the survivor.

    The token is the one :func:`preview_merge` gave for the candidate's two people. It is
    checked up front and again under the merge's write lock, against a preview recomputed
    there, so a change that lands between the check and the lock (a rename, a new identifier
    from another connection) refuses the merge instead of slipping through.
    """

    def check() -> None:
        candidate = engine.explain_match(candidate_id)
        preview = preview_merge(engine, candidate["a_canonical_id"], candidate["b_canonical_id"])
        expected = preview["confirmation_token"]
        if expected is None or not hmac.compare_digest(str(confirmation_token), expected):
            raise MergeConfirmationError(
                "This candidate changed since the preview, or the token is wrong. "
                "Nothing was merged.",
                details={"step": "merge", "user_action": "Call explain_match again."},
            )

    check()
    winner = engine.accept_merge(
        candidate_id,
        source=source,
        confirmation_token=str(confirmation_token),
        precondition=check,
    )
    return str(winner)
