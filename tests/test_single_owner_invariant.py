"""Single-owner invariant: exactly one is_owner=1, never zero, never two.

A provider self-stamp is a claim, not proof. Once the owner is established, a self-stamp that
carries none of the owner's hard identifiers (WhatsApp's soft owner_self marker, or a record
with its own keys) is never merged in automatically: it is held on ONE record beside the owner
as a review question, however often the source repeats it.
"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta

import pytest

from universal_contacts.engine import PeopleEngine
from universal_contacts.schemas.evidence import IdentitySignal
from universal_contacts.schemas.health import IssueType
from universal_contacts.schemas.identity import IdentifierType, RawIdentifier
from universal_contacts.testing.mocks import RecordingHealthSink

NOW = datetime(2026, 6, 25, 12, 0, 0, tzinfo=UTC)


def _engine() -> tuple[PeopleEngine, RecordingHealthSink]:
    steward = RecordingHealthSink()
    eng = PeopleEngine(db_path=":memory:", now=NOW, health_sink=steward)
    eng.initialize()
    return eng, steward


def _sig(
    idents: list[tuple[IdentifierType, str]],
    source: str,
    *,
    is_self: bool = False,
) -> IdentitySignal:
    return IdentitySignal(
        identifiers=[
            RawIdentifier(identifier_type=t, value=v, source=source, observed_at=NOW)
            for t, v in idents
        ],
        co_occurrence_context=f"{source} signal",
        source=source,
        observed_at=NOW,
        is_self=is_self,
    )


def _active_persons(eng: PeopleEngine) -> list[tuple[str, int]]:
    conn: sqlite3.Connection = eng._conn_or_raise()
    rows = conn.execute("SELECT id, is_owner FROM persons WHERE is_active = 1").fetchall()
    return [(str(r[0]), int(r[1])) for r in rows]


def _owner_blocked_issues(steward: RecordingHealthSink) -> int:
    return sum(
        1
        for i in steward.get_open_issues(limit=50)
        if str(i.issue_type) == IssueType.owner_stamp_blocked
    )


_WA_SELF = [(IdentifierType.owner_self, "self")]
_OWNER_CONTACT = [
    (IdentifierType.phone_e164, "+14155550199"),
    (IdentifierType.email, "owner@example.com"),
]


@pytest.mark.unit
def test_whatsapp_self_after_owner_is_held_for_review_not_folded() -> None:
    """Soft-only WhatsApp self after the owner is set is one held record and one question."""
    eng, steward = _engine()
    [owner] = eng.assert_identities([_sig(_OWNER_CONTACT, "apple_contacts", is_self=True)])
    owner = str(owner)

    eng.assert_identities([_sig(_WA_SELF, "whatsapp", is_self=True)])

    active = _active_persons(eng)
    owners = [cid for cid, is_owner in active if is_owner == 1]
    assert owners == [owner], "exactly one owner, unchanged"
    assert len(active) == 2, f"the unproven self record is held, not merged; got {active}"
    assert _owner_blocked_issues(steward) == 1
    assert len(eng.list_pending_merge_candidates()) == 1


@pytest.mark.unit
def test_whatsapp_self_before_owner_then_contacts_one_owner() -> None:
    """Soft-only self seeds the owner; a later real-identifier self never makes a second owner."""
    eng, _ = _engine()
    [seed] = eng.assert_identities([_sig(_WA_SELF, "whatsapp", is_self=True)])
    seed = str(seed)
    assert str(eng.get_owner_id()) == seed

    eng.assert_identities([_sig(_OWNER_CONTACT, "apple_contacts", is_self=True)])

    active = _active_persons(eng)
    owners = [cid for cid, is_owner in active if is_owner == 1]
    assert owners == [seed], "exactly one owner, unchanged"
    assert len(active) == 2, f"the contact card is held for the owner to link; got {active}"
    assert len(eng.list_pending_merge_candidates()) == 1


@pytest.mark.unit
def test_repeated_whatsapp_self_is_idempotent() -> None:
    """Repeated WhatsApp self-stamps land on the one held record: no pile of stray records."""
    eng, steward = _engine()
    [owner] = eng.assert_identities([_sig(_OWNER_CONTACT, "apple_contacts", is_self=True)])
    owner = str(owner)
    held = set()
    for day in range(4):
        later = NOW + timedelta(days=day)
        stamp = IdentitySignal(
            identifiers=[
                RawIdentifier(identifier_type=t, value=v, source="whatsapp", observed_at=later)
                for t, v in _WA_SELF
            ],
            co_occurrence_context="whatsapp signal",
            source="whatsapp",
            observed_at=later,
            is_self=True,
        )
        held.update(str(c) for c in eng.assert_identities([stamp]))

    active = _active_persons(eng)
    assert [cid for cid, o in active if o == 1] == [owner]
    assert len(held) == 1 and owner not in held
    assert len(active) == 2, f"one owner and one held record after repeats; got {active}"
    assert len(eng.list_pending_merge_candidates()) == 1
    assert _owner_blocked_issues(steward) == 1


@pytest.mark.unit
def test_hard_key_conflict_is_surfaced_not_merged() -> None:
    """A low-trust is_self whose candidate is an established hard-key person blocks, not merges."""
    eng, steward = _engine()
    [owner] = eng.assert_identities([_sig(_OWNER_CONTACT, "apple_contacts", is_self=True)])
    owner = str(owner)
    # An established distinct person (hard key email), NOT the owner.
    [bob] = eng.assert_identities([_sig([(IdentifierType.email, "bob@example.org")], "gmail")])
    bob = str(bob)
    assert bob != owner

    # A low-trust source wrongly claims Bob is the owner (hard-key candidate).
    eng.assert_identities(
        [_sig([(IdentifierType.email, "bob@example.org")], "apple_calendar", is_self=True)]
    )

    active = _active_persons(eng)
    owners = [cid for cid, o in active if o == 1]
    assert owners == [owner], "owner unchanged — Bob NOT merged in"
    assert bob in [c for c, _ in active], "Bob remains a normal non-owner person"
    assert _owner_blocked_issues(steward) == 1, "genuine conflict surfaced for review"


@pytest.mark.unit
def test_owner_projection_is_deterministic() -> None:
    """Same signal sequence twice → identical owner + active-person state."""

    def run() -> tuple[str | None, set[tuple[str, int]]]:
        eng, _ = _engine()
        eng.assert_identities([_sig(_OWNER_CONTACT, "apple_contacts", is_self=True)])
        eng.assert_identities([_sig(_WA_SELF, "whatsapp", is_self=True)])
        owner = eng.get_owner_id()
        return (str(owner) if owner else None, {(c, o) for c, o in _active_persons(eng)})

    a_owner, a_state = run()
    b_owner, b_state = run()
    # Owner is one canonical in both; the person-set shape is identical run to run.
    assert (a_owner is not None) and (b_owner is not None)
    assert len(a_state) == len(b_state) == 2
    assert sorted(o for _, o in a_state) == sorted(o for _, o in b_state) == [0, 1]


@pytest.mark.unit
def test_blocked_owner_stamp_parks_an_owner_paired_candidate_for_the_affirm_queue() -> None:
    """Catch-it-early (owner-crm-mutations, Decision 1b): the held conflict ALSO parks as an
    owner-paired merge candidate — riding the existing affirm/deny queue at first-run, before
    briefs and durable perception accumulate. Idempotent on the pair (re-encounter never
    duplicates); the LLM adjudication drain must skip owner pairs (owner-only decision)."""
    eng, _steward = _engine()
    [owner] = eng.assert_identities([_sig(_OWNER_CONTACT, "apple_contacts", is_self=True)])
    owner = str(owner)
    [bob] = eng.assert_identities([_sig([(IdentifierType.email, "bob@example.org")], "gmail")])
    bob = str(bob)

    eng.assert_identities(
        [_sig([(IdentifierType.email, "bob@example.org")], "apple_calendar", is_self=True)]
    )
    pending = eng.list_pending_merge_candidates()
    owner_pairs = [
        row
        for row in pending
        if {str(row["a_canonical_id"]), str(row["b_canonical_id"])} == {owner, bob}
    ]
    assert len(owner_pairs) == 1, pending

    # Re-encountering the same conflict never duplicates the parked pair.
    eng.assert_identities(
        [_sig([(IdentifierType.email, "bob@example.org")], "apple_calendar", is_self=True)]
    )
    pending = eng.list_pending_merge_candidates()
    assert (
        len(
            [
                row
                for row in pending
                if {str(row["a_canonical_id"]), str(row["b_canonical_id"])} == {owner, bob}
            ]
        )
        == 1
    )
