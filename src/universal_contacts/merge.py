"""Merge operations for PeopleEngine.

Contains merge_persons, split_person, veto helpers, and merge candidate
queue/accept/reject. All functions accept a sqlite3.Connection as their
first parameter. Callers own the transaction.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping
from uuid import uuid4

from universal_contacts import storage
from universal_contacts.errors import (
    CandidateNotFoundError,
    InvalidCandidateStateError,
    InvalidSplitError,
    PersonNotFoundError,
)
from universal_contacts.schemas.evidence import IdentitySignal
from universal_contacts.schemas.identity import RawIdentifier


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
    snapshot: list[str] | None = None,
    fts_available: bool = True,
) -> str:
    """Merge multiple canonicals into the oldest. Returns the winning ID.

    Finds the winner by earliest created_at (ties broken by rowid). Repoints
    all loser identifiers to the winner, writes merge_log rows, deletes losers.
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

    for loser_id in losers:
        storage.carry_person_vetoes(conn, winner_id, loser_id, now)
        storage.carry_name_variants(conn, winner_id, loser_id)
        storage.delete_fts_for_person(conn, loser_id, fts_available)
        storage.repoint_identifiers(conn, loser_id, winner_id)
        # Keep the projection replay cache truthful through the merge: stored outcomes for the
        # absorbed canonical now answer with the winner (identity-projection-replay-contract).
        storage.repoint_identity_projections(conn, loser_id, winner_id)
        storage.insert_merge_log_row(
            conn,
            loser_id,
            winner_id,
            f"identifier co-occurrence via {signal.source}",
            now,
            merge_type,
            confidence,
            snapshot,
        )
        storage.delete_person(conn, loser_id)
        storage.supersede_candidates_for(conn, loser_id, survivor=winner_id)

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
) -> str:
    """Accept a pending merge candidate, execute the merge, and return the winning canonical_id.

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

    rows = conn.execute(
        "SELECT id, created_at FROM persons WHERE id IN (?, ?) ORDER BY created_at ASC, rowid ASC",
        (a_canonical_id, b_canonical_id),
    ).fetchall()
    winner_id, loser_id = str(rows[0][0]), str(rows[1][0])
    if storage.get_owner_id(conn) == loser_id:
        winner_id, loser_id = loser_id, winner_id
    storage.carry_person_vetoes(conn, winner_id, loser_id, now)
    storage.carry_name_variants(conn, winner_id, loser_id)

    winner_contacts = storage.get_apple_contact_ids(conn, winner_id)
    loser_contacts = storage.get_apple_contact_ids(conn, loser_id)
    snapshot = winner_contacts + loser_contacts

    storage.repoint_identifiers(conn, loser_id, winner_id)
    # Keep the projection replay cache truthful through the accepted merge
    # (identity-projection-replay-contract).
    storage.repoint_identity_projections(conn, loser_id, winner_id)
    storage.insert_merge_log_row(
        conn,
        loser_id,
        winner_id,
        f"accepted merge candidate {candidate_id}",
        now,
        "soft",
        score,
        snapshot,
    )
    storage.delete_fts_for_person(conn, loser_id, fts_available)
    storage.delete_person(conn, loser_id)
    storage.refresh_fts_for_person(conn, winner_id, fts_available)
    storage.update_candidate_status(conn, candidate_id, "accepted")
    storage.supersede_candidates_for(conn, loser_id)
    storage.touch_person(conn, winner_id, now)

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
