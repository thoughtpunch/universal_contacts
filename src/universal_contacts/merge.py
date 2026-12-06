"""Merge operations for PeopleEngine.

Contains the one merge primitive (:func:`execute_merge`) that every merge path uses, the
multi-way automatic merge, split_person, veto helpers, and merge candidate queue/accept/reject.
All functions accept a sqlite3.Connection as their first parameter. Callers own the
transaction.
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict

from universal_contacts import storage
from universal_contacts.errors import (
    CandidateNotFoundError,
    InvalidCandidateStateError,
    InvalidSplitError,
    MergeError,
    PersonNotFoundError,
)
from universal_contacts.schemas.evidence import IdentitySignal
from universal_contacts.schemas.identity import RawIdentifier

logger = logging.getLogger("universal_contacts.merge")

_MERGE_GONE_ACTION = (
    "One of these people was already merged or removed. Reopen their profile and pick again."
)


# ── Pre-merge snapshot (version 1) ───────────────────────────────────────────────


class _SnapshotModel(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")


class SnapshotEntityKindAssertion(_SnapshotModel):
    entity_kind: str
    asserted_at: str


class SnapshotAbsorbedPerson(_SnapshotModel):
    canonical_id: str
    preferred_name: str
    entity_kind: str
    entity_kind_source: str | None
    birth_year: int | None
    created_at: str
    updated_at: str
    is_active: bool
    entity_kind_assertion: SnapshotEntityKindAssertion | None


class SnapshotNameVariant(_SnapshotModel):
    variant: str
    source: str
    observed_count: int
    created_at: str
    updated_at: str


class SnapshotNameVariantDelta(_SnapshotModel):
    variant: str
    delta: int


class SnapshotIdentifier(_SnapshotModel):
    seq: int
    identifier_type: str
    value: str
    normalized_value: str
    source: str
    observed_at: str
    created_at: str
    updated_at: str
    ingested_at: str
    valid_from: str
    valid_until: str | None


class SnapshotVeto(_SnapshotModel):
    other_canonical_id: str
    reason: str
    vetoed_at: str


class SnapshotCandidateTransition(_SnapshotModel):
    candidate_id: str
    previous_status: str
    new_status: str


class SnapshotSurvivor(_SnapshotModel):
    canonical_id: str
    preferred_name: str
    updated_at: str


class SnapshotImportIdentifier(_SnapshotModel):
    identifier_type: str
    normalized_value: str


class SnapshotImportEffects(_SnapshotModel):
    """What the import that triggered an automatic merge changes besides the merge itself.

    The merge is one step of that import; the same signal then attaches its own identifiers
    to the survivor and may promote its display name there. Neither came from the absorbed
    person, so the merge's own before/after does not cover them. They are recorded here so an
    undo can put the survivor's name back and tell the owner which identifiers stay.
    """

    #: The display name the signal carried: the only name this import can promote.
    display_name: str | None
    #: Identifiers the signal carried that neither merged record held: the import adds them.
    added_identifiers: list[SnapshotImportIdentifier]


class MergeSnapshot(_SnapshotModel):
    """Everything a merge changed, captured before it changed — enough to reverse it exactly."""

    snapshot_version: Literal[1] = 1
    absorbed_person: SnapshotAbsorbedPerson
    absorbed_name_variants: list[SnapshotNameVariant]
    carried_name_variant_deltas: list[SnapshotNameVariantDelta]
    moved_identifiers: list[SnapshotIdentifier]
    #: Vetoes the merge had to write on the survivor (they did not stand there before).
    carried_vetoes: list[SnapshotVeto]
    #: Every person the absorbed record was vetoed against. The survivor's veto against each
    #: is supported by this merge while it stands; an undo withdraws only that support.
    inherited_vetoes: list[str] = []
    absorbed_owner_fact_ids: list[str]
    affected_candidates: list[SnapshotCandidateTransition]
    survivor_pre_merge: SnapshotSurvivor
    #: Set on a merge an import triggered; ``None`` on an owner merge and on older events.
    import_effects: SnapshotImportEffects | None = None


@dataclass(frozen=True)
class MergeEvent:
    """What :func:`execute_merge` recorded."""

    event_id: str
    seq: int
    survivor_id: str
    absorbed_id: str
    identifiers_moved: int


def _require_person(conn: sqlite3.Connection, canonical_id: str, *, live: bool) -> dict[str, Any]:
    person = storage.get_person_state(conn, canonical_id)
    if person is None or (live and not storage.is_live_person(conn, canonical_id)):
        raise PersonNotFoundError(
            "Both people must be active to merge.",
            details={
                "step": "execute_merge",
                "canonical_id": canonical_id,
                "user_action": _MERGE_GONE_ACTION,
            },
        )
    return person


def _instant(value: object) -> datetime:
    stamp = datetime.fromisoformat(str(value))
    return stamp if stamp.tzinfo else stamp.replace(tzinfo=UTC)


def pick_survivor(conn: sqlite3.Connection, a_id: str, b_id: str) -> tuple[str, str]:
    """``(survivor, absorbed)`` for a merge a person confirms: the owner, else the older record.

    The one rule for both the preview a person is shown and the merge that follows it, so the
    record the preview names as kept is the record that is kept. Creation times are compared
    as instants, not as text; a tie goes to the row stored first.
    """
    owner = storage.get_owner_id(conn)
    if owner in (a_id, b_id):
        return (a_id, b_id) if owner == a_id else (b_id, a_id)
    rows = conn.execute(
        "SELECT id, created_at, rowid FROM persons WHERE id IN (?, ?)", (a_id, b_id)
    ).fetchall()
    oldest = min(rows, key=lambda row: (_instant(row[1]), row[2]))
    return (a_id, b_id) if str(oldest[0]) == a_id else (b_id, a_id)


def execute_merge(
    conn: sqlite3.Connection,
    *,
    survivor_id: str,
    absorbed_id: str,
    reason: str,
    now: str,
    merge_type: str,
    source: str,
    confidence: float | None = None,
    confirmation_token: str | None = None,
    override_veto: bool = False,
    require_live: bool = True,
    pair_candidate_status: str | None = None,
    fts_available: bool = True,
    import_effects: SnapshotImportEffects | None = None,
) -> MergeEvent:
    """Merge ``absorbed_id`` into ``survivor_id``: the one primitive every merge path uses.

    Runs inside the caller's write transaction (an owner-facing caller takes ``BEGIN
    IMMEDIATE`` first). It checks the pair, snapshots everything it is about to change, moves
    identifier rows by their exact ``seq``, soft-deletes the absorbed person (never a hard
    delete), and appends exactly one ``merge_log`` event carrying that snapshot.

    ``require_live=False`` is for the automatic paths, which may legitimately resolve a signal
    onto a demoted record; the snapshot records that state so an undo restores it.
    ``pair_candidate_status`` is the status given to the pair's own review candidate
    (``None`` leaves it for the caller). ``override_veto`` lets the owner re-merge a pair an
    earlier veto blocks; no automatic path may pass it.
    """
    if survivor_id == absorbed_id:
        raise MergeError(
            "Cannot merge a person into themselves.",
            details={
                "step": "execute_merge",
                "canonical_id": survivor_id,
                "user_action": "Pick a different person to merge with.",
            },
        )
    survivor = _require_person(conn, survivor_id, live=require_live)
    absorbed = _require_person(conn, absorbed_id, live=require_live)
    if storage.get_owner_id(conn) == absorbed_id:
        raise MergeError(
            "The owner must be the surviving person.",
            details={
                "step": "execute_merge",
                "user_action": "Merge the other record into the owner instead.",
            },
        )
    if not override_veto and storage.person_pair_blocked(conn, survivor_id, absorbed_id):
        raise MergeError(
            "An owner veto prohibits this merge.",
            details={
                "step": "execute_merge",
                "user_action": "These were marked as different people. Preview the merge with "
                "the veto override if they really are the same person.",
            },
        )

    # ── Capture, before anything moves ──
    pair = (survivor_id, absorbed_id)
    assertion = storage.get_entity_kind_assertion(conn, absorbed_id)
    absorbed_variants = storage.name_variant_rows(conn, absorbed_id)
    moved = storage.identifier_rows_for_person(conn, absorbed_id)
    owner_fact_ids = storage.owner_fact_ids_naming(conn, absorbed_id)
    candidates_before = storage.candidate_statuses_naming(conn, pair)
    contact_ids = storage.get_apple_contact_ids(conn, survivor_id) + storage.get_apple_contact_ids(
        conn, absorbed_id
    )

    # ── Mutate ──
    carried_vetoes, inherited_vetoes = storage.carry_person_vetoes(
        conn, survivor_id, absorbed_id, now
    )
    variant_deltas = storage.carry_name_variants(conn, survivor_id, absorbed_id, now)
    for row in moved:
        storage.move_identifier_row(
            conn, int(row["seq"]), absorbed_id, survivor_id, now, step="execute_merge"
        )
    # Keep the projection replay cache truthful through the merge: stored outcomes for the
    # absorbed canonical now answer with the survivor (identity-projection-replay-contract).
    storage.repoint_identity_projections(conn, absorbed_id, survivor_id, now)
    storage.repoint_directory_cards(conn, absorbed_id, survivor_id)
    if pair_candidate_status is not None:
        conn.execute(
            "UPDATE merge_candidates SET status = ? WHERE canonical_pair_key = ? "
            "AND status IN ('pending', 'asked')",
            (pair_candidate_status, storage.canonical_pair_key(survivor_id, absorbed_id)),
        )
    conn.execute(
        "UPDATE persons SET is_active = 0, merged_into_canonical_id = ?, merged_at = ? "
        "WHERE id = ?",
        (survivor_id, now, absorbed_id),
    )
    # Every other open question naming the absorbed person is no longer askable.
    storage.supersede_candidates_for(conn, absorbed_id, survivor=survivor_id)
    storage.touch_person(conn, survivor_id, now)
    # The search index follows the durable identifiers: the survivor answers for every
    # address it absorbed, the merged-away person answers for none.
    storage.delete_fts_for_person(conn, absorbed_id, fts_available)
    storage.refresh_fts_for_person(conn, survivor_id, fts_available)

    candidates_after = storage.candidate_statuses_naming(conn, pair)
    snapshot = MergeSnapshot(
        absorbed_person=SnapshotAbsorbedPerson(
            canonical_id=absorbed_id,
            preferred_name=str(absorbed["preferred_name"]),
            entity_kind=str(absorbed["entity_kind"]),
            entity_kind_source=absorbed["entity_kind_source"],
            birth_year=absorbed["birth_year"],
            created_at=str(absorbed["created_at"]),
            updated_at=str(absorbed["updated_at"]),
            is_active=bool(absorbed["is_active"]),
            entity_kind_assertion=SnapshotEntityKindAssertion(**assertion) if assertion else None,
        ),
        absorbed_name_variants=[SnapshotNameVariant(**row) for row in absorbed_variants],
        carried_name_variant_deltas=[
            SnapshotNameVariantDelta(variant=variant, delta=delta)
            for variant, delta in variant_deltas
        ],
        moved_identifiers=[
            SnapshotIdentifier(**{k: v for k, v in row.items() if k != "canonical_id"})
            for row in moved
        ],
        carried_vetoes=[
            SnapshotVeto(other_canonical_id=other, reason=veto_reason, vetoed_at=now)
            for other, veto_reason in carried_vetoes
        ],
        inherited_vetoes=inherited_vetoes,
        import_effects=import_effects,
        absorbed_owner_fact_ids=owner_fact_ids,
        affected_candidates=[
            SnapshotCandidateTransition(
                candidate_id=candidate_id,
                previous_status=previous,
                new_status=candidates_after[candidate_id],
            )
            for candidate_id, previous in candidates_before.items()
            if candidates_after[candidate_id] != previous
        ],
        survivor_pre_merge=SnapshotSurvivor(
            canonical_id=survivor_id,
            preferred_name=str(survivor["preferred_name"]),
            updated_at=str(survivor["updated_at"]),
        ),
    )
    seq, event_id = storage.insert_merge_log_row(
        conn,
        absorbed_id,
        survivor_id,
        reason,
        now,
        merge_type,
        confidence,
        contact_ids,
        source=source,
        confirmation_token=confirmation_token,
        pre_merge_snapshot_json=snapshot.model_dump_json(),
    )
    logger.info(
        "merge_executed",
        extra={
            "merge_type": merge_type,
            "source": source,
            "identifiers_moved": len(moved),
            "candidates_changed": len(snapshot.affected_candidates),
            "vetoes_carried": len(carried_vetoes),
        },
    )
    return MergeEvent(event_id, seq, survivor_id, absorbed_id, len(moved))


def add_identifiers_from_signal(
    conn: sqlite3.Connection,
    canonical_id: str,
    signal: IdentitySignal,
    normalized_pairs: list[tuple[RawIdentifier, str]],
    now: str,
    fts_available: bool = True,
) -> None:
    """Insert new identifiers for a canonical (INSERT OR IGNORE).

    Updates person updated_at and FTS. Pairs whose value the owner explicitly removed from
    this person (a standing ``identifier_remove`` correction, not superseded by a later
    explicit ``identifier_add``) are skipped: provider signals and identity-projection
    replay must never silently undo an owner correction (RZI-023 — owner-authored state is
    never silently overwritten by inference; the correction survives rebuild).
    """
    removed_emails, removed_typed = storage.standing_identifier_removals(conn, canonical_id)
    if removed_emails or removed_typed:
        kept_pairs: list[tuple[RawIdentifier, str]] = []
        guarded_pairs: list[tuple[RawIdentifier, str]] = []
        for ident, norm_val in normalized_pairs:
            removed = (
                norm_val in removed_emails
                if ident.identifier_type.value in storage._EMAIL_IDENTIFIER_TYPES
                else (ident.identifier_type.value, norm_val) in removed_typed
            )
            (guarded_pairs if removed else kept_pairs).append((ident, norm_val))
        # A REMOVED (retracted) value is skipped outright — the correction says the mapping
        # was never real, and replay must not resurrect it in any form (FIX-010).
        normalized_pairs = kept_pairs
        del guarded_pairs
        if not normalized_pairs:
            return
    # Time-sliced ownership (RZI-010 rebuild ≡ incremental): a RELEASE closed a real tenure,
    # so a projection replay reconstructs the closed interval ``[…, boundary)`` — the
    # person's true history — while never re-OPENING the value for them.
    releases = storage.standing_identifier_releases(conn, canonical_id)
    if releases:
        released_pairs = [
            (ident, norm_val) for ident, norm_val in normalized_pairs if norm_val in releases
        ]
        for ident, norm_val in released_pairs:
            storage.restore_closed_tenure(
                conn,
                canonical_id,
                ident.identifier_type.value,
                ident.value,
                norm_val,
                signal.source,
                ident.observed_at.isoformat(),
                valid_until=releases[norm_val],
            )
        normalized_pairs = [
            (ident, norm_val) for ident, norm_val in normalized_pairs if norm_val not in releases
        ]
        if not normalized_pairs:
            return
    for ident, norm_val in normalized_pairs:
        storage.insert_identifier(
            conn,
            canonical_id,
            ident.identifier_type.value,
            ident.value,
            norm_val,
            signal.source,
            ident.observed_at.isoformat(),
        )
    storage.touch_person(conn, canonical_id, now)
    # Index EVERY identifier the person now has (the one composer) — indexing only this signal's
    # values silently dropped the older ones from search on every accretion.
    storage.refresh_fts_for_person(conn, canonical_id, fts_available)


def merge_persons(
    conn: sqlite3.Connection,
    canonical_ids: list[str],
    signal: IdentitySignal,
    normalized_pairs: list[tuple[RawIdentifier, str]],
    now: str,
    merge_type: str = "hard",
    confidence: float | None = None,
    fts_available: bool = True,
) -> str:
    """Merge multiple canonicals into the oldest. Returns the winning ID.

    Finds the winner by earliest created_at (ties broken by rowid) and merges each loser
    into it through :func:`execute_merge`, in that order: one pairwise event per absorbed
    person. A loser the owner vetoed against the winner is left as its own person.
    """
    rows = conn.execute(
        "SELECT id, created_at FROM persons"
        f" WHERE id IN ({','.join('?' * len(canonical_ids))})"
        " ORDER BY created_at ASC, rowid ASC",
        canonical_ids,
    ).fetchall()
    owner_id = storage.get_owner_id(conn)
    ordered = [str(row[0]) for row in rows]
    winner_id = owner_id if owner_id in ordered else ordered[0]
    losers = [cid for cid in ordered if cid != winner_id]
    # What this import does to the survivor after the merge, recorded on each merge event.
    name = signal.display_name.value.strip().strip("'\"") if signal.display_name else None
    import_effects = SnapshotImportEffects(
        display_name=name or None,
        added_identifiers=[
            SnapshotImportIdentifier(
                identifier_type=ident.identifier_type.value, normalized_value=norm_val
            )
            for ident, norm_val in normalized_pairs
            if not storage.identifier_key_is_held(conn, ident.identifier_type.value, norm_val)
        ],
    )

    vetoed = 0
    for loser_id in losers:
        if storage.person_pair_blocked(conn, winner_id, loser_id):
            vetoed += 1  # vetoes survive re-ingest: an automatic path never overrides one
            continue
        execute_merge(
            conn,
            survivor_id=winner_id,
            absorbed_id=loser_id,
            reason=f"identifier co-occurrence via {signal.source}",
            now=now,
            merge_type=merge_type,
            source=f"import:{signal.source}",
            confidence=confidence,
            require_live=False,
            fts_available=fts_available,
            import_effects=import_effects,
        )
    if vetoed:
        logger.info("auto_merge_skipped_veto", extra={"count": vetoed, "source": signal.source})

    add_identifiers_from_signal(conn, winner_id, signal, normalized_pairs, now, fts_available)
    return winner_id


def split_person(
    conn: sqlite3.Connection,
    canonical_id: str,
    contact_ids_to_split_off: list[str],
    now: str,
) -> str:
    """Re-point a subset of contact IDs to a new canonical person.

    Returns the new canonical ID string.

    Raises:
        PersonNotFoundError: canonical_id does not exist.
        InvalidSplitError: contact_ids_to_split_off is empty or would empty the original.

    """
    if not contact_ids_to_split_off:
        raise InvalidSplitError(
            "contact_ids_to_split_off must not be empty",
            details={"canonical_id": canonical_id},
        )

    person = storage.get_person(conn, canonical_id)
    if person is None:
        raise PersonNotFoundError(
            f"Canonical ID not found: {canonical_id}",
            details={"canonical_id": canonical_id},
        )

    if not storage.is_live_person(conn, canonical_id):
        raise PersonNotFoundError("Only an active person can be split.")
    if storage.get_owner_id(conn) == canonical_id:
        raise InvalidSplitError("The owner cannot be split.")

    all_contact_ids = storage.get_apple_contact_ids(conn, canonical_id)
    if not set(contact_ids_to_split_off).issubset(all_contact_ids):
        raise InvalidSplitError("Select contact IDs on this person.")
    remaining = [c for c in all_contact_ids if c not in contact_ids_to_split_off]
    if not remaining:
        raise InvalidSplitError(
            "split_person would leave the original canonical empty;"
            " at least one contact ID must remain",
            details={
                "canonical_id": canonical_id,
                "contact_ids_to_split_off": contact_ids_to_split_off,
            },
        )

    new_id = str(uuid4())
    storage.create_person(conn, new_id, person["preferred_name"], now)

    for split_contact_id in contact_ids_to_split_off:
        conn.execute(
            """UPDATE identifiers SET canonical_id = ?
               WHERE canonical_id = ? AND identifier_type = 'apple_contact_id'
                 AND normalized_value = ?""",
            (new_id, canonical_id, split_contact_id),
        )

    # A split rebinds identifiers, so stored replay outcomes for the original canonical may no
    # longer match what the resolver would decide — invalidate them so the next assertion of the
    # affected content re-resolves (identity-projection-replay-contract).
    storage.invalidate_identity_projections_for_canonicals(conn, [canonical_id])

    snapshot = contact_ids_to_split_off + remaining
    storage.insert_merge_log_row(
        conn,
        canonical_id,
        new_id,
        "user-initiated split",
        now,
        "split",
        1.0,
        snapshot,
    )

    storage.record_person_veto(conn, canonical_id, new_id, "Post-split veto", now)
    return new_id


def queue_merge_candidate(
    conn: sqlite3.Connection,
    a_canonical_id: str,
    b_canonical_id: str,
    score: float,
    reasons: Mapping[str, object],
    now: str,
) -> bool:
    """Insert a pending merge_candidates row if the pair doesn't already exist.

    Returns True if inserted, False if pair already existed.

    Dedup is the ``INSERT OR IGNORE`` on the canonical pair key (idx_merge_candidates_pair) — a
    single UNIQUE-index lookup, order-independent, never a `SCAN merge_candidates` (E080).
    """
    candidate_id = str(uuid4())
    return storage.insert_merge_candidate(
        conn, candidate_id, a_canonical_id, b_canonical_id, score, reasons, now
    )


def accept_merge(
    conn: sqlite3.Connection,
    candidate_id: str,
    signal_source: str,
    now: str,
    fts_available: bool = True,
    *,
    source: str | None = None,
    confirmation_token: str | None = None,
) -> str:
    """Accept a pending merge candidate, execute the merge, and return the winning canonical_id.

    ``source`` names who accepted it (``cli``, ``mcp``, …). Without one, the automatic
    deep-dive drain is recorded as ``auto`` and any other caller as ``owner``.

    Raises:
        CandidateNotFoundError: candidate_id does not exist.
        InvalidCandidateStateError: candidate is not in 'pending' status.

    """
    candidate = storage.get_merge_candidate(conn, candidate_id)
    if candidate is None:
        raise CandidateNotFoundError(
            f"Merge candidate not found: {candidate_id}",
            details={"candidate_id": candidate_id},
        )
    if candidate["status"] not in ("pending", "asked"):
        raise InvalidCandidateStateError(
            f"Merge candidate is not actionable (status={candidate['status']})",
            details={"candidate_id": candidate_id, "status": candidate["status"]},
        )

    dead = [
        cid
        for cid in (candidate["a_canonical_id"], candidate["b_canonical_id"])
        if not storage.is_live_person(conn, cid)
    ]
    if dead:
        raise InvalidCandidateStateError(
            "One of these people was already merged or removed, so this pair is no longer "
            "a question",
            details={
                "candidate_id": candidate_id,
                "step": "merge_candidate_liveness",
                "user_action": "Refresh the list — this suggestion is out of date.",
                "fix_commands": [],
            },
        )

    a_canonical_id = candidate["a_canonical_id"]
    b_canonical_id = candidate["b_canonical_id"]
    score = candidate["score"]

    if storage.person_pair_blocked(conn, a_canonical_id, b_canonical_id):
        raise InvalidCandidateStateError("An owner veto prohibits this merge.")

    winner_id, loser_id = pick_survivor(conn, str(a_canonical_id), str(b_canonical_id))
    execute_merge(
        conn,
        survivor_id=winner_id,
        absorbed_id=loser_id,
        reason=f"accepted merge candidate {candidate_id}",
        now=now,
        merge_type="soft",
        source=source or ("auto" if signal_source == "deep_dive" else "owner"),
        confidence=score,
        confirmation_token=confirmation_token,
        pair_candidate_status="accepted",
        fts_available=fts_available,
    )
    return winner_id


def reject_merge(
    conn: sqlite3.Connection,
    candidate_id: str,
    now: str,
) -> None:
    """Reject a pending merge candidate and insert veto pairs for both canonicals' contact IDs.

    Raises:
        CandidateNotFoundError: candidate_id does not exist.
        InvalidCandidateStateError: candidate is not in 'pending' status.

    """
    candidate = storage.get_merge_candidate(conn, candidate_id)
    if candidate is None:
        raise CandidateNotFoundError(
            f"Merge candidate not found: {candidate_id}",
            details={"candidate_id": candidate_id},
        )
    if candidate["status"] not in ("pending", "asked"):
        raise InvalidCandidateStateError(
            f"Merge candidate is not actionable (status={candidate['status']})",
            details={"candidate_id": candidate_id, "status": candidate["status"]},
        )

    dead = [
        cid
        for cid in (candidate["a_canonical_id"], candidate["b_canonical_id"])
        if not storage.is_live_person(conn, cid)
    ]
    if dead:
        raise InvalidCandidateStateError(
            "One of these people was already merged or removed, so this pair is no longer "
            "a question",
            details={
                "candidate_id": candidate_id,
                "step": "merge_candidate_liveness",
                "user_action": "Refresh the list — this suggestion is out of date.",
                "fix_commands": [],
            },
        )

    contacts_a = storage.get_apple_contact_ids(conn, candidate["a_canonical_id"])
    contacts_b = storage.get_apple_contact_ids(conn, candidate["b_canonical_id"])
    _insert_veto_pairs(
        conn,
        contacts_a,
        contacts_b,
        now,
        f"rejected merge candidate {candidate_id}",
    )
    # Also record canonical-level veto in the new veto_pairs table
    storage.veto_pair(
        conn,
        candidate["a_canonical_id"],
        candidate["b_canonical_id"],
        f"rejected merge candidate {candidate_id}",
        now,
    )
    # Bound to each side's identity keys too, so the rejection outlives a projection rebuild.
    storage.record_key_veto(
        conn,
        candidate["a_canonical_id"],
        candidate["b_canonical_id"],
        f"rejected merge candidate {candidate_id}",
        now,
    )
    storage.update_candidate_status(conn, candidate_id, "rejected")


# ── Internal helpers ──────────────────────────────────────────────────────────


def _insert_veto_pairs(
    conn: sqlite3.Connection,
    contact_ids_a: list[str],
    contact_ids_b: list[str],
    now: str,
    reason: str = "rejected",
) -> None:
    """Insert merge_veto rows for every cross-pair of contact IDs."""
    for cid_a in contact_ids_a:
        for cid_b in contact_ids_b:
            storage.insert_veto_pair(conn, cid_a, cid_b, now, reason)
