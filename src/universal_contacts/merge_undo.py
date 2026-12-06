"""Merge provenance and exact undo of one recorded merge.

Every merge appends a ``merge_log`` event carrying a pre-merge snapshot
(:class:`universal_contacts.merge.MergeSnapshot`). This module reads those events back
(:func:`list_merges`, :func:`person_merge_provenance`) and reverses one of them
(:func:`preview_undo` then :func:`undo_merge`).

Undo is exact or it does not happen. If the merged record has drifted in a way that makes an
exact reversal impossible (a moved identifier was removed, reassigned or had its tenure
changed; the survivor was itself merged away later) the preview reports the conflicts and
:func:`undo_merge` raises :class:`UndoConflictError`. It never cascades through a chain of
merges and never undoes part of one.

All functions take a ``sqlite3.Connection``; the caller owns the transaction.
:func:`undo_merge` must run inside a write lock (``BEGIN IMMEDIATE``) so the conflict check, the
token comparison and the writes see one state.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import sqlite3
from dataclasses import dataclass
from typing import Any

from universal_contacts import storage
from universal_contacts.errors import (
    MergeConfirmationError,
    MergeEventNotFoundError,
    UndoConflictError,
)
from universal_contacts.merge import MergeSnapshot, SnapshotCandidateTransition

_DEFAULT_REASON = "Owner undid merge"
_OPEN_STATUSES = ("pending", "asked")
_SPLIT_ACTION = (
    "This merge cannot be undone automatically. To separate specific identifiers, use "
    "`universal-contacts split <person> <row ids> --identifier-rows`."
)


def _conflict(code: str, message: str, user_action: str, **extra: Any) -> dict[str, Any]:
    return {"code": code, "message": message, "user_action": user_action, **extra}


@dataclass(frozen=True)
class _Plan:
    """A merge that can be undone right now, and exactly what the undo will do."""

    snapshot: MergeSnapshot
    survivor: dict[str, Any]
    #: Carried vetoes still standing unchanged on the survivor: ``other_canonical_id`` values.
    vetoes_to_remove: list[str]
    #: ``(candidate_id, status to restore)`` for review questions the merge closed or relabelled.
    reopening: list[tuple[str, str]]
    #: The survivor's name once the undo is done (the pre-merge name when the import that
    #: merged them renamed the survivor and nothing changed the name since).
    survivor_name: str


@dataclass(frozen=True)
class _Evaluation:
    event: dict[str, Any]
    conflicts: list[dict[str, Any]]
    plan: _Plan | None


def _load_event(conn: sqlite3.Connection, event_id: str) -> dict[str, Any]:
    event = storage.get_merge_event(conn, event_id)
    if event is None:
        raise MergeEventNotFoundError(
            "No merge event has this ID.",
            details={
                "step": "undo_merge",
                "event_id": event_id,
                "user_action": "List merges (`universal-contacts merges`, or `history <person>`) "
                "and use an event ID from that list.",
            },
        )
    return event


def _person_conflicts(
    conn: sqlite3.Connection,
    event: dict[str, Any],
    survivor: dict[str, Any] | None,
    absorbed: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    survivor_id = str(event["merged_into_canonical_id"])
    if survivor is not None and not survivor["is_active"] and survivor["merged_into_canonical_id"]:
        later = storage.latest_active_merge_from(conn, survivor_id)
        blocking = later["event_id"] if later else None
        return [
            _conflict(
                "survivor_merged_later",
                "The person this merge produced was merged into someone else afterwards.",
                f"Undo the later merge first (event {blocking}), then undo this one."
                if blocking
                else "Separate the later merge first, then undo this one.",
                blocking_event_id=blocking,
            )
        ]
    if survivor is None or not survivor["is_active"] or survivor["forgotten_at"] is not None:
        return [
            _conflict(
                "survivor_not_live",
                "The person this merge produced is no longer an active record.",
                "Restore that person (unforget or re-activate them) before undoing this merge.",
            )
        ]
    if absorbed is None:
        return [
            _conflict(
                "absorbed_missing",
                "The merged-away record no longer exists (the store was rebuilt since).",
                _SPLIT_ACTION,
            )
        ]
    if absorbed["merged_into_canonical_id"] != survivor_id:
        return [
            _conflict(
                "absorbed_already_live",
                "The merged-away record is not currently merged into this person.",
                "Nothing to undo here. Run `universal-contacts health` to check the store.",
            )
        ]
    return []


def _identifier_conflicts(
    conn: sqlite3.Connection, snapshot: MergeSnapshot, survivor_id: str
) -> list[dict[str, Any]]:
    current = storage.identifier_rows_by_seq(conn, [i.seq for i in snapshot.moved_identifiers])
    conflicts: list[dict[str, Any]] = []
    for ident in snapshot.moved_identifiers:
        label = {"identifier_seq": ident.seq, "identifier_type": ident.identifier_type}
        row = current.get(ident.seq)
        if row is None:
            conflicts.append(
                _conflict(
                    "identifier_removed",
                    f"A {ident.identifier_type} that came from the merged-away record was "
                    "removed afterwards.",
                    _SPLIT_ACTION,
                    **label,
                )
            )
        elif row["canonical_id"] != survivor_id:
            conflicts.append(
                _conflict(
                    "identifier_reassigned",
                    f"A {ident.identifier_type} that came from the merged-away record now "
                    "belongs to a different person.",
                    _SPLIT_ACTION,
                    current_holder=row["canonical_id"],
                    **label,
                )
            )
        elif (row["identifier_type"], row["value"]) != (ident.identifier_type, ident.value):
            # Same row, different content: this is not the identifier the merge moved. (A
            # changed normalized key with the same value is a re-keying and is fine.)
            conflicts.append(
                _conflict(
                    "identifier_changed",
                    f"A {ident.identifier_type} that came from the merged-away record holds "
                    "a different value now.",
                    _SPLIT_ACTION,
                    **label,
                )
            )
        elif (row["valid_from"], row["valid_until"]) != (ident.valid_from, ident.valid_until):
            conflicts.append(
                _conflict(
                    "identifier_tenure_changed",
                    f"A {ident.identifier_type} that came from the merged-away record was "
                    "released or transferred afterwards.",
                    _SPLIT_ACTION,
                    valid_from=[ident.valid_from, row["valid_from"]],
                    valid_until=[ident.valid_until, row["valid_until"]],
                    **label,
                )
            )
    return conflicts


def _veto_support(snapshot: MergeSnapshot) -> set[str]:
    """Everyone the survivor is vetoed against on account of this merge."""
    return {veto.other_canonical_id for veto in snapshot.carried_vetoes} | set(
        snapshot.inherited_vetoes
    )


def _returning_card_ids(snapshot: MergeSnapshot) -> list[str]:
    return [
        ident.normalized_value
        for ident in snapshot.moved_identifiers
        if ident.identifier_type == "apple_contact_id" and ident.valid_until is None
    ]


def _reopens(
    conn: sqlite3.Connection,
    transition: SnapshotCandidateTransition,
    snapshot: MergeSnapshot,
    vetoes_to_remove: list[str],
) -> bool:
    """Does this review question go back to the status it had before the merge?"""
    candidate = storage.get_merge_candidate(conn, transition.candidate_id)
    if candidate is None or candidate["status"] != transition.new_status:
        return False  # deleted, or decided again since: leave the later decision alone
    survivor_id = snapshot.survivor_pre_merge.canonical_id
    absorbed_id = snapshot.absorbed_person.canonical_id
    pair = {str(candidate["a_canonical_id"]), str(candidate["b_canonical_id"])}
    if pair == {survivor_id, absorbed_id}:
        return False  # the undone pair itself: it becomes a veto, not a question
    if transition.previous_status not in _OPEN_STATUSES:
        # Already decided before the merge (the merge only relabelled it): the old decision
        # returns as it was, provided the carried veto that relabelled it is going away.
        return bool((pair - {survivor_id, absorbed_id}) & set(vetoes_to_remove))
    returning_cards = _returning_card_ids(snapshot)
    if absorbed_id in pair:
        # Retired because the absorbed person stopped being a record of their own.
        (other,) = pair - {absorbed_id}
        return (
            storage.is_live_person(conn, other)
            and not storage.is_pair_vetoed(conn, absorbed_id, other)
            and not storage.check_veto(
                conn, returning_cards, storage.get_apple_contact_ids(conn, other)
            )
        )
    # Otherwise it names the survivor and was closed by a veto the merge carried over.
    (other,) = pair - {survivor_id}
    staying_cards = [
        card
        for card in storage.get_apple_contact_ids(conn, survivor_id)
        if card not in returning_cards
    ]
    return (
        other in vetoes_to_remove
        and storage.is_live_person(conn, other)
        and not storage.check_veto(conn, staying_cards, storage.get_apple_contact_ids(conn, other))
    )


def _evaluate(
    conn: sqlite3.Connection, event_id: str, rebuild_seq: int | None = None
) -> _Evaluation:
    """Read the event and decide whether it can be undone exactly, right now.

    ``rebuild_seq`` is :func:`storage.latest_rebuild_seq`, for a caller evaluating many events.
    """
    event = _load_event(conn, event_id)
    if rebuild_seq is None:
        rebuild_seq = storage.latest_rebuild_seq(conn)

    def blocked(*conflicts: dict[str, Any]) -> _Evaluation:
        return _Evaluation(event, list(conflicts), None)

    if (event["merge_type"] or "") in ("split", "undo", "rebuild"):
        return blocked(
            _conflict(
                "not_a_merge",
                f"This event is a {event['merge_type']}, not a merge.",
                "Only merge events can be undone. List them with `universal-contacts merges`.",
            )
        )
    undone_by = storage.get_undo_event_for(conn, int(event["seq"]))
    if undone_by is not None:
        return blocked(
            _conflict(
                "already_undone",
                "This merge was already undone.",
                "Nothing to do. To merge the two again, preview the merge with the veto override.",
                undone_by_event_id=undone_by["event_id"],
            )
        )
    if int(event["seq"]) < rebuild_seq:
        return blocked(
            _conflict(
                "superseded_by_rebuild",
                "This merge was recorded before the store was rebuilt; the records it names "
                "were re-created since.",
                "It is kept as history. List current merges with `universal-contacts merges`; "
                + _SPLIT_ACTION,
            )
        )
    if event["pre_merge_snapshot_json"] is None or event["snapshot_version"] != 1:
        return blocked(
            _conflict(
                "no_snapshot",
                "This merge was recorded without a snapshot this version can restore from.",
                _SPLIT_ACTION,
            )
        )
    snapshot = MergeSnapshot.model_validate_json(event["pre_merge_snapshot_json"])
    survivor_id = str(event["merged_into_canonical_id"])
    absorbed_id = str(event["merged_from_canonical_id"])
    survivor = storage.get_person_state(conn, survivor_id)
    absorbed = storage.get_person_state(conn, absorbed_id)
    person_conflicts = _person_conflicts(conn, event, survivor, absorbed)
    if person_conflicts or survivor is None:
        return blocked(*person_conflicts)
    identifier_conflicts = _identifier_conflicts(conn, snapshot, survivor_id)
    if identifier_conflicts:
        return blocked(*identifier_conflicts)

    # A veto leaves the survivor only when it stands there purely because merges carried it
    # (the owner never asserted it on the survivor) and no other standing merge into the
    # survivor brought the same veto: this undo withdraws its own support, nothing more.
    supported_elsewhere: set[str] = set()
    for other_json in storage.standing_merge_snapshots_into(
        conn, survivor_id, except_seq=int(event["seq"])
    ):
        supported_elsewhere |= _veto_support(MergeSnapshot.model_validate_json(other_json))
    vetoes_to_remove = [
        other
        for other in sorted(_veto_support(snapshot))
        if other not in supported_elsewhere and storage.veto_is_carried(conn, survivor_id, other)
    ]
    reopening = [
        (transition.candidate_id, transition.previous_status)
        for transition in snapshot.affected_candidates
        if _reopens(conn, transition, snapshot, vetoes_to_remove)
    ]
    return _Evaluation(
        event,
        [],
        _Plan(
            snapshot,
            survivor,
            vetoes_to_remove,
            reopening,
            _survivor_name_after_undo(conn, snapshot, survivor),
        ),
    )


def _survivor_name_after_undo(
    conn: sqlite3.Connection, snapshot: MergeSnapshot, survivor: dict[str, Any]
) -> str:
    """The survivor's pre-merge name if the merging import renamed it, else its current name.

    The import that triggered the merge can promote its own display name onto the survivor
    after the snapshot was taken. That rename is part of the merge being undone, so it is
    reversed, but only while it is still attributable: the survivor carries exactly the
    import's name, and the owner has not asserted that name themselves. Any other name was
    chosen later and is left alone.
    """
    current = str(survivor["preferred_name"])
    effects = snapshot.import_effects
    before = snapshot.survivor_pre_merge.preferred_name
    if (
        effects is None
        or current == before
        or current != effects.display_name
        or storage.owner_asserted_preferred_name(conn, snapshot.survivor_pre_merge.canonical_id)
        == current
    ):
        return current
    return before


def _row_state(row: dict[str, Any]) -> list[Any]:
    """One identifier row as the token sees it: who holds it, what it says, and for how long."""
    return [
        row["seq"], row["canonical_id"], row["identifier_type"], row["value"],
        row["normalized_value"], row["valid_from"], row["valid_until"],
    ]  # fmt: skip


def _token(
    conn: sqlite3.Connection, event: dict[str, Any], plan: _Plan, shown: dict[str, Any]
) -> str:
    """Bind the confirmation to the plan as previewed and to everything the undo reads or rewrites.

    ``shown`` is the preview exactly as the caller saw it. The rest is state the undo depends
    on that the preview does not spell out: each moved row and each row the survivor holds
    (value, key and tenure, not only row IDs), the carried name counts, the vetoes it removes
    and the one it writes over, and the review questions it reopens or closes.
    """
    snapshot = plan.snapshot
    survivor_id = snapshot.survivor_pre_merge.canonical_id
    absorbed_id = snapshot.absorbed_person.canonical_id
    moved = storage.identifier_rows_by_seq(conn, [i.seq for i in snapshot.moved_identifiers])
    payload = {
        "shown": shown,
        "event_id": event["event_id"],
        "survivor_id": survivor_id,
        "absorbed_id": absorbed_id,
        "survivor": [plan.survivor["preferred_name"], plan.survivor["updated_at"]],
        "moved": [_row_state(row) for _seq, row in sorted(moved.items())],
        "survivor_identifiers": [
            _row_state(row) for row in storage.identifier_rows_for_person(conn, survivor_id)
        ],
        "carried_names": storage.name_variant_counts(
            conn, survivor_id, [d.variant for d in snapshot.carried_name_variant_deltas]
        ),
        "vetoes_to_remove": plan.vetoes_to_remove,
        "pair_veto": storage.get_veto_pair(conn, survivor_id, absorbed_id),
        "reopening": plan.reopening,
        "candidates": storage.candidate_statuses_naming(conn, (survivor_id, absorbed_id)),
    }
    text = json.dumps(payload, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def _label(identifier_type: str, value: str) -> str:
    return f"{identifier_type}:{value}"


def _describe(conn: sqlite3.Connection, evaluation: _Evaluation) -> dict[str, Any]:
    """The preview without its token: exactly what the caller is shown and asked to confirm."""
    event, plan = evaluation.event, evaluation.plan
    event_id = str(event["event_id"])
    survivor_id = str(event["merged_into_canonical_id"])
    absorbed_id = str(event["merged_from_canonical_id"])
    names = storage.person_names(conn, [survivor_id, absorbed_id])
    survivor_view = {"canonical_id": survivor_id, "preferred_name": names.get(survivor_id)}
    merge_view = {key: event[key] for key in ("merge_type", "source", "reason", "merged_at")}
    if plan is None:
        return {
            "blocked": " ".join(conflict["message"] for conflict in evaluation.conflicts),
            "conflicts": evaluation.conflicts,
            "event_id": event_id,
            "merge": merge_view,
            "survivor": survivor_view,
            "restore_person": None,
            "identifiers_returning": [],
            "survivor_identifiers_remaining": [],
            "survivor_name_after_undo": survivor_view["preferred_name"],
            "import_added_identifiers_staying": [],
            "identifiers_rekeyed": 0,
            "candidates_reopening": [],
            "veto_will_be_recorded": False,
            "summary": "This merge cannot be undone as recorded. Nothing would change.",
        }
    snapshot = plan.snapshot
    person = snapshot.absorbed_person
    moved_seqs = {ident.seq for ident in snapshot.moved_identifiers}
    returning = sorted(
        _label(ident.identifier_type, ident.value)
        for ident in snapshot.moved_identifiers
        if ident.valid_until is None
    )
    survivor_rows = storage.identifier_rows_for_person(conn, survivor_id)
    remaining = sorted(
        _label(row["identifier_type"], row["value"])
        for row in survivor_rows
        if row["seq"] not in moved_seqs and row["valid_until"] is None
    )
    effects = snapshot.import_effects
    import_keys = {
        (added.identifier_type, added.normalized_value)
        for added in (effects.added_identifiers if effects else [])
    }
    import_added = sorted(
        _label(row["identifier_type"], row["value"])
        for row in survivor_rows
        if row["seq"] not in moved_seqs
        and (row["identifier_type"], row["normalized_value"]) in import_keys
    )
    snapshot_keys = {ident.seq: ident.normalized_value for ident in snapshot.moved_identifiers}
    rekeyed = sum(
        row["seq"] in moved_seqs and row["normalized_value"] != snapshot_keys[row["seq"]]
        for row in survivor_rows
    )
    renamed = plan.survivor_name != survivor_view["preferred_name"]
    return {
        "blocked": None,
        "conflicts": [],
        "event_id": event_id,
        "merge": merge_view,
        "survivor": survivor_view,
        "restore_person": {
            "canonical_id": person.canonical_id,
            "preferred_name": person.preferred_name,
            "entity_kind": person.entity_kind,
            "name_variants": [variant.variant for variant in snapshot.absorbed_name_variants],
        },
        "identifiers_returning": returning,
        "identifier_rows_returning": len(snapshot.moved_identifiers),
        "survivor_identifiers_remaining": remaining,
        "survivor_name_after_undo": plan.survivor_name,
        #: Identifiers the import that merged them brought itself: they stay with the survivor.
        "import_added_identifiers_staying": import_added,
        "identifiers_rekeyed": rekeyed,
        "candidates_reopening": [
            candidate_id for candidate_id, status in plan.reopening if status in _OPEN_STATUSES
        ],
        "veto_will_be_recorded": True,
        "summary": (
            f"Undo the merge of {person.preferred_name!r} into {survivor_view['preferred_name']!r}: "
            f"{len(returning)} identifier(s) return to {person.preferred_name!r}, the two become "
            "separate people again and are marked as different people."
            + (
                f" {survivor_view['preferred_name']!r} is named {plan.survivor_name!r} again."
                if renamed
                else ""
            )
            + (
                f" {len(import_added)} identifier(s) the import added stay with "
                f"{plan.survivor_name!r}."
                if import_added
                else ""
            )
        ),
    }


def preview_undo(conn: sqlite3.Connection, event_id: str) -> dict[str, Any]:
    """Describe undoing one merge. Writes nothing; a blocked undo gets no confirmation token.

    The caller should hold one read transaction around this call so every read sees the same
    state (:meth:`PeopleEngine.preview_undo` does).
    """
    evaluation = _evaluate(conn, event_id)
    shown = _describe(conn, evaluation)
    plan = evaluation.plan
    token = None if plan is None else _token(conn, evaluation.event, plan, shown)
    return {**shown, "confirmation_token": token}


def undo_merge(
    conn: sqlite3.Connection,
    event_id: str,
    confirmation_token: str,
    *,
    source: str,
    reason: str,
    now: str,
    fts_available: bool,
) -> dict[str, Any]:
    """Reverse one merge exactly. The caller holds the write lock and owns commit/rollback."""
    evaluation = _evaluate(conn, event_id)
    event, plan = evaluation.event, evaluation.plan
    if plan is None:
        conflicts = evaluation.conflicts
        first = conflicts[0]
        raise UndoConflictError(
            " ".join(conflict["message"] for conflict in conflicts) + " Nothing was changed.",
            details={
                "step": "undo_merge",
                "event_id": event_id,
                "codes": [conflict["code"] for conflict in conflicts],
                "conflicts": conflicts,
                "blocking_event_id": first.get("blocking_event_id"),
                "undone_by_event_id": first.get("undone_by_event_id"),
                "user_action": first["user_action"],
            },
        )
    # Under the caller's write lock: the plan is described again from the state the writes
    # will act on, and the token must match that description, not an earlier one.
    expected = _token(conn, event, plan, _describe(conn, evaluation))
    if not hmac.compare_digest(str(confirmation_token), expected):
        raise MergeConfirmationError(
            "These records changed since the preview, or the token is wrong. Nothing was changed.",
            details={
                "step": "undo_merge",
                "event_id": event_id,
                "user_action": "Preview the undo again and confirm the new preview.",
            },
        )
    reason = reason.strip() or _DEFAULT_REASON
    snapshot = plan.snapshot
    person = snapshot.absorbed_person
    survivor_id = snapshot.survivor_pre_merge.canonical_id
    absorbed_id = person.canonical_id

    storage.restore_merged_person(
        conn,
        absorbed_id,
        preferred_name=person.preferred_name,
        entity_kind=person.entity_kind,
        entity_kind_source=person.entity_kind_source,
        birth_year=person.birth_year,
        is_active=person.is_active,
        now=now,
    )
    if person.entity_kind_assertion is not None:
        storage.restore_entity_kind_assertion(
            conn,
            absorbed_id,
            person.entity_kind_assertion.entity_kind,
            person.entity_kind_assertion.asserted_at,
            now,
        )
    # Exactly the rows that came from the absorbed person go back, by row ID. Anything the
    # survivor gained afterwards has a different row ID and stays where it is.
    for ident in snapshot.moved_identifiers:
        storage.move_identifier_row(
            conn, ident.seq, survivor_id, absorbed_id, now, step="undo_merge"
        )
    storage.restore_name_variants(
        conn, absorbed_id, [variant.model_dump() for variant in snapshot.absorbed_name_variants]
    )
    for delta in snapshot.carried_name_variant_deltas:
        storage.subtract_name_variant(conn, survivor_id, delta.variant, delta.delta)
    for other in plan.vetoes_to_remove:
        storage.delete_veto_pair(conn, survivor_id, other)
    # The undo is itself an owner decision that these are different people: without the veto
    # the next import of the same source would merge them straight back.
    veto_reason = f"Undo of merge {event_id}: {reason}"
    storage.veto_pair(conn, survivor_id, absorbed_id, veto_reason, now)
    storage.record_person_veto(conn, survivor_id, absorbed_id, veto_reason, now)
    for candidate_id, status in plan.reopening:
        storage.reopen_candidate(conn, candidate_id, status)
    storage.return_directory_cards(conn, survivor_id, absorbed_id)
    if plan.survivor_name != plan.survivor["preferred_name"]:
        storage.update_preferred_name(conn, survivor_id, plan.survivor_name)
    storage.touch_person(conn, survivor_id, now)
    storage.refresh_fts_for_person(conn, survivor_id, fts_available)
    storage.refresh_fts_for_person(conn, absorbed_id, fts_available)

    _seq, undo_event_id = storage.insert_merge_log_row(
        conn,
        survivor_id,
        absorbed_id,
        reason,
        now,
        "undo",
        None,
        None,
        source=source,
        confirmation_token=str(confirmation_token),
        undoes_seq=int(event["seq"]),
    )
    storage.write_correction(
        conn,
        correction_type="undo_merge",
        entity_canonical_id=survivor_id,
        reason=reason,
        source=source,
        now=now,
        old_value=event_id,
        new_value=undo_event_id,
        entity_b_canonical_id=absorbed_id,
    )
    return {
        "undo_event_id": undo_event_id,
        "undone_event_id": event_id,
        "restored_canonical_id": absorbed_id,
        "survivor_canonical_id": survivor_id,
        "identifiers_restored": len(snapshot.moved_identifiers),
        "candidates_reopened": sum(status in _OPEN_STATUSES for _id, status in plan.reopening),
        "veto_recorded": True,
    }


def history_rows(conn: sqlite3.Connection, canonical_id: str) -> list[dict[str, Any]]:
    """One person's raw ``merge_log`` history (merges, splits, undos) plus undo status."""
    rows = storage.get_merge_history_for_canonical(conn, canonical_id)
    rebuild_seq = storage.latest_rebuild_seq(conn)
    for row in rows:
        row["can_undo"] = _evaluate(conn, str(row["event_id"]), rebuild_seq).plan is not None
    return rows


def _moved_count(event: dict[str, Any]) -> int | None:
    raw = event["pre_merge_snapshot_json"]
    return len(json.loads(raw)["moved_identifiers"]) if raw else None


def list_merges(
    conn: sqlite3.Connection, canonical_id: str | None, limit: int
) -> list[dict[str, Any]]:
    """Merge events, newest first, with who merged into whom and whether each can be undone."""
    events = storage.list_merge_events(conn, canonical_id, limit)
    names = storage.person_names(
        conn,
        [
            str(e[key])
            for e in events
            for key in ("merged_into_canonical_id", "merged_from_canonical_id")
        ],
    )
    rebuild_seq = storage.latest_rebuild_seq(conn)
    merges: list[dict[str, Any]] = []
    for event in events:
        survivor_id = str(event["merged_into_canonical_id"])
        absorbed_id = str(event["merged_from_canonical_id"])
        undone_by = storage.get_undo_event_for(conn, int(event["seq"]))
        merges.append(
            {
                "event_id": event["event_id"],
                "seq": int(event["seq"]),
                "merge_type": event["merge_type"],
                "source": event["source"],
                "reason": event["reason"],
                "merged_at": event["merged_at"],
                "survivor": {
                    "canonical_id": survivor_id,
                    "preferred_name": names.get(survivor_id),
                },
                "absorbed": {
                    "canonical_id": absorbed_id,
                    "preferred_name": names.get(absorbed_id),
                },
                "identifiers_moved_count": _moved_count(event),
                "undone_by_event_id": undone_by["event_id"] if undone_by else None,
                "superseded_by_rebuild": int(event["seq"]) < rebuild_seq,
                "can_undo": _evaluate(conn, str(event["event_id"]), rebuild_seq).plan is not None,
            }
        )
    return merges


def person_merge_provenance(conn: sqlite3.Connection, canonical_id: str) -> list[dict[str, Any]]:
    """The merges one person was directly party to, newest first, each with a plain summary."""
    provenance: list[dict[str, Any]] = []
    for merge in list_merges(conn, canonical_id, 500):
        if canonical_id == merge["survivor"]["canonical_id"]:
            direction, other, verb = "absorbed", merge["absorbed"], "Merged from"
        elif canonical_id == merge["absorbed"]["canonical_id"]:
            direction, other, verb = "merged_into", merge["survivor"], "Merged into"
        else:
            continue  # a merge further down the lineage: listed by `list_merges`, not here
        undone = merge["undone_by_event_id"] is not None
        via = f" via {merge['source']}" if merge["source"] else ""
        provenance.append(
            {
                "event_id": merge["event_id"],
                "direction": direction,
                "other_canonical_id": other["canonical_id"],
                "other_name": other["preferred_name"],
                "merged_at": merge["merged_at"],
                "source": merge["source"],
                "merge_type": merge["merge_type"],
                "reason": merge["reason"],
                "undone": undone,
                "can_undo": merge["can_undo"],
                "summary": (
                    f"{verb} {other['preferred_name'] or other['canonical_id']!r} on "
                    f"{str(merge['merged_at'])[:10]}{via} ({merge['reason']})"
                    + (" — undone" if undone else "")
                ),
            }
        )
    return provenance
