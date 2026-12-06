"""Hard-key veto/ambiguity gate regressions (behavioral ID-004 / ID-011 / ID-016).

Before this gate, the hard-key path in ``resolution.process_signal`` merged unconditionally:
- a shared verified phone silently re-merged a pair the owner had EXPLICITLY rejected
  (the veto ledger written by ``reject_merge``/``split_person`` was consulted only by the
  soft/name paths — RZI-023 violation);
- a shared household address (family@example.com on two family members' cards) silently
  collapsed two people into one;
- a bare ambiguous address resolved to an arbitrary family member.

The gate: a vetoed or card-ambiguous hard link NEVER auto-merges — it is queued as a
reviewable merge candidate, and a bare multi-claimed address resolves to an address stub,
never an arbitrary claimant. Identity healing (a card absorbing a cardless raw identity)
and duplicate-card dedup (compatible names) are unchanged.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from universal_contacts.engine import PeopleEngine
from universal_contacts.schemas.evidence import IdentitySignal
from universal_contacts.schemas.identity import IdentifierType, IdentityName, RawIdentifier
from universal_contacts.testing.factories import make_identifier, make_identity_signal

pytestmark = pytest.mark.unit

NOW = datetime(2026, 8, 26, 12, 0, tzinfo=UTC)


def make_engine() -> PeopleEngine:
    engine = PeopleEngine(db_path=":memory:", now=NOW)
    engine.initialize()
    return engine


def _sig(
    source: str,
    idents: list[tuple[IdentifierType, str]],
    name: str | None = None,
    contact_id: str | None = None,
) -> IdentitySignal:
    identifiers: list[RawIdentifier] = []
    if contact_id is not None:
        identifiers.append(
            make_identifier(
                contact_id,
                identifier_type=IdentifierType.apple_contact_id,
                source=source,
                observed_at=NOW,
            )
        )
    identifiers.extend(
        make_identifier(value, identifier_type=itype, source=source, observed_at=NOW)
        for itype, value in idents
    )
    return make_identity_signal(
        identifiers,
        display_name=(
            IdentityName(value=name, source=source, confidence=0.9) if name is not None else None
        ),
        source=source,
        co_occurrence_context="hard-link gate test",
    )


E = IdentifierType.email
P = IdentifierType.phone_e164
CE = IdentifierType.calendar_email


def _candidates(engine: PeopleEngine) -> list[tuple[str, str, str]]:
    conn = engine._conn_or_raise()
    return [
        (str(r[0]), str(r[1]), str(r[2]))
        for r in conn.execute(
            "SELECT a_canonical_id, b_canonical_id, status FROM merge_candidates"
        ).fetchall()
    ]


def _active_person_count(engine: PeopleEngine) -> int:
    conn = engine._conn_or_raise()
    return int(conn.execute("SELECT COUNT(*) FROM persons WHERE is_active = 1").fetchone()[0])


def test_shared_phone_across_dissimilar_cards_is_proposed_not_merged() -> None:
    engine = make_engine()
    [kim] = engine.assert_identities(
        [_sig("apple_contacts", [(E, "kim@example.com"), (P, "+15550104001")], "Kim Doe", "cn-kim")]
    )
    [lee] = engine.assert_identities(
        [_sig("apple_contacts", [(E, "lee@example.org"), (P, "+15550104001")], "Lee Poe", "cn-lee")]
    )
    assert str(kim) != str(lee), "shared phone across dissimilar cards silently merged"
    # kim + lee + the neutral quarantined holder of the disputed phone.
    assert _active_person_count(engine) == 3
    cands = _candidates(engine)
    assert len(cands) == 1 and cands[0][2] == "pending", cands
    assert {cands[0][0], cands[0][1]} == {str(kim.value), str(lee.value)}
    # The proposal cites the shared phone as its evidence.
    conn = engine._conn_or_raise()
    reasons = str(
        conn.execute("SELECT reasons FROM merge_candidates WHERE status='pending'").fetchone()[0]
    )
    assert "phone_e164" in reasons and "ambiguous_hard_link" in reasons
    # The disputed phone is proof of NEITHER claimant: it resolves to the neutral holder.
    resolved = engine.resolve(
        make_identifier("+15550104001", identifier_type=P, source="test", observed_at=NOW)
    )
    assert resolved is not None and str(resolved) not in {str(kim), str(lee)}


def test_phone_hard_key_does_not_override_explicit_rejection() -> None:
    engine = make_engine()
    [kim] = engine.assert_identities(
        [_sig("apple_contacts", [(E, "kim@example.com"), (P, "+15550104002")], "Kim Doe", "cn-kim")]
    )
    [lee] = engine.assert_identities(
        [_sig("apple_contacts", [(E, "lee@example.org"), (P, "+15550104002")], "Lee Poe", "cn-lee")]
    )
    conn = engine._conn_or_raise()
    cand_id = str(conn.execute("SELECT id FROM merge_candidates").fetchone()[0])
    engine.reject_merge(cand_id)
    # The exact re-sync that used to silently re-merge the rejected pair on the phone key.
    [kim2] = engine.assert_identities(
        [_sig("apple_contacts", [(E, "kim@example.com"), (P, "+15550104002")], "Kim Doe", "cn-kim")]
    )
    [lee2] = engine.assert_identities(
        [_sig("apple_contacts", [(E, "lee@example.org"), (P, "+15550104002")], "Lee Poe", "cn-lee")]
    )
    assert str(kim2) == str(kim) and str(lee2) == str(lee)
    assert _active_person_count(engine) == 3, "phone match silently overrode an explicit rejection"
    statuses = {c[2] for c in _candidates(engine)}
    assert "pending" not in statuses and "accepted" not in statuses, statuses


def test_shared_household_email_does_not_merge_family_members() -> None:
    engine = make_engine()
    [anna] = engine.assert_identities(
        [
            _sig(
                "apple_contacts",
                [(E, "anna@example.com"), (E, "family@example.com")],
                "Anna Field",
                "cn-anna",
            )
        ]
    )
    [ben] = engine.assert_identities(
        [
            _sig(
                "apple_contacts",
                [(E, "ben@example.com"), (E, "family@example.com")],
                "Ben Field",
                "cn-ben",
            )
        ]
    )
    assert str(anna) != str(ben), "household address silently merged two family members"
    # anna + ben + the neutral quarantined holder of the shared address.
    assert _active_person_count(engine) == 3
    pending = [c for c in _candidates(engine) if c[2] == "pending"]
    assert len(pending) == 1 and {pending[0][0], pending[0][1]} == {str(anna.value), str(ben.value)}
    # The multi-claimed address never resolves to an arbitrary family member.
    resolved = engine.resolve(
        make_identifier("family@example.com", identifier_type=E, source="test", observed_at=NOW)
    )
    assert resolved is not None and str(resolved) not in {str(anna), str(ben)}, (
        "ambiguous shared address resolved to an arbitrary family member"
    )


def test_bare_ambiguous_address_resolves_to_address_stub_not_a_member() -> None:
    engine = make_engine()
    [anna] = engine.assert_identities(
        [
            _sig(
                "apple_contacts",
                [(E, "anna@example.com"), (E, "family@example.com")],
                "Anna Field",
                "cn-anna",
            )
        ]
    )
    [ben] = engine.assert_identities(
        [
            _sig(
                "apple_contacts",
                [(E, "ben@example.com"), (E, "family@example.com")],
                "Ben Field",
                "cn-ben",
            )
        ]
    )
    [stub] = engine.assert_identities([_sig("apple_calendar", [(CE, "family@example.com")])])
    assert str(stub) not in {str(anna), str(ben)}, (
        "a bare ambiguous address was attributed to one family member"
    )
    # Idempotent: the same bare-address signal keeps resolving to the same stub, no new people.
    count_after_stub = _active_person_count(engine)
    [stub2] = engine.assert_identities([_sig("apple_calendar", [(CE, "family@example.com")])])
    assert str(stub2) == str(stub)
    assert _active_person_count(engine) == count_after_stub


def test_contact_card_still_absorbs_cardless_raw_identity() -> None:
    """Identity healing is untouched: a card absorbs the raw calendar person (no card side)."""
    engine = make_engine()
    [raw] = engine.assert_identities(
        [_sig("apple_calendar", [(CE, "alice.jones@workmail.example.org")])]
    )
    [carded] = engine.assert_identities(
        [
            _sig(
                "apple_contacts",
                [(E, "alice@personalmail.example.com"), (E, "alice.jones@workmail.example.org")],
                "Alice Jones",
                "cn-alice",
            )
        ]
    )
    assert str(carded) == str(raw), "the healing absorb path regressed"
    assert _active_person_count(engine) == 1
    assert _candidates(engine) == []


def test_same_name_duplicate_cards_still_merge_on_shared_hard_key() -> None:
    engine = make_engine()
    [a] = engine.assert_identities(
        [
            _sig(
                "apple_contacts",
                [(E, "pat@example.com"), (P, "+15550104003")],
                "Pat Quill",
                "cn-p1",
            )
        ]
    )
    [b] = engine.assert_identities(
        [
            _sig(
                "apple_contacts",
                [(E, "pquill@example.org"), (P, "+15550104003")],
                "Pat Quill",
                "cn-p2",
            )
        ]
    )
    assert str(a) == str(b), "compatible duplicate cards no longer dedup"
    assert _active_person_count(engine) == 1
