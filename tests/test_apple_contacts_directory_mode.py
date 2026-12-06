"""Directory-mode Contacts sync (first-run-critical-path D1/D5) — full provider flow.

Real PeopleEngine as identity/directory/retractor sink; the CNContactStore boundary is mocked
with duck-typed cards (the provider's designed test seam). Certifies the causal chain: Me-card
closure first, cards as index data (never People), interaction-match activation, relation-web
seed, and deletion truth — with the bulk path never taken.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest

from universal_contacts.engine import PeopleEngine
from universal_contacts.providers.apple_contacts import AppleContactsProvider
from universal_contacts.schemas.identity import IdentityName
from universal_contacts.schemas.providers import ProviderStatus
from universal_contacts.testing.factories import make_identifier, make_identity_signal

pytestmark = pytest.mark.unit

NOW = datetime(2026, 9, 5, 12, 0, 0, tzinfo=UTC)


def _labeled(value: Any, label: str = "") -> Any:
    return SimpleNamespace(value=value, label=label)


def _contact(
    identifier: str,
    given: str,
    family: str,
    emails: tuple[str, ...] = (),
    relations: tuple[tuple[str, str], ...] = (),
) -> Any:
    return SimpleNamespace(
        identifier=identifier,
        givenName=given,
        familyName=family,
        nickname="",
        organizationName="",
        emailAddresses=[_labeled(e) for e in emails],
        phoneNumbers=[],
        urlAddresses=[],
        socialProfiles=[],
        instantMessageAddresses=[],
        contactRelations=[_labeled(SimpleNamespace(name=name), label) for label, name in relations],
    )


def _run_sync(engine: PeopleEngine, contacts: list[Any], me_id: str | None) -> Any:
    provider = AppleContactsProvider(
        identity_sink=engine,
        now=NOW,
        source_record_retractor=engine,
        directory_sink=engine,
    )
    with (
        patch.object(provider, "_check_permission"),
        patch.object(provider, "_fetch_raw_contacts", return_value=contacts),
        patch.object(provider, "_fetch_me_identifier", return_value=me_id),
    ):
        return provider.sync()


def _people_count(engine: PeopleEngine) -> int:
    conn = engine._conn_or_raise()
    return int(conn.execute("SELECT COUNT(*) FROM persons").fetchone()[0])


def test_directory_sync_causal_chain() -> None:
    engine = PeopleEngine(db_path=":memory:", now=NOW)
    engine.initialize()

    # A calendar attendee already exists (interaction-first world, the adversarial order).
    engine.assert_identities(
        [
            make_identity_signal(
                [make_identifier("alice@example.com", observed_at=NOW)],
                co_occurrence_context="calendar attendee",
                display_name=IdentityName(
                    value="alice@example.com", source="calendar", confidence=0.3
                ),
                observed_at=NOW,
            )
        ]
    )
    before = _people_count(engine)

    contacts = [
        _contact(
            "me-1",
            "Alex",
            "Morgan",
            ("alex@north.example",),
            relations=(("spouse", "Sally Morgan"),),
        ),
        _contact("c-sally", "Sally", "Morgan", ("sally@home.example",)),
        _contact("c-alice", "Alice", "Example", ("alice@example.com",)),
        *[
            _contact(f"c-dorm{i}", f"Dormant{i}", "Person", (f"dorm{i}@example.com",))
            for i in range(30)
        ],
    ]
    health = _run_sync(engine, contacts, me_id="me-1")
    assert health.status == ProviderStatus.ready
    assert health.records_available == 33  # every card indexed

    status = engine.directory_status()
    assert status["cards"] == 33
    # Activated: Me + Alice (interaction match) + Sally (relation seed) — nobody else.
    assert status["activated"] == 3
    # People: owner + Alice(temp, healed) + Sally — the 30 dormant cards minted NOTHING.
    assert _people_count(engine) == before + 2

    # The owner's Me card closed the alias set (owner anchor stamped).
    owner_id = engine.get_owner_id()
    assert owner_id is not None


def test_directory_sync_deletion_truth() -> None:
    engine = PeopleEngine(db_path=":memory:", now=NOW)
    engine.initialize()
    contacts = [
        _contact("c-a", "Al", "Example", ("al@example.com",)),
        _contact("c-b", "Bo", "Example", ("bo@example.com",)),
    ]
    _run_sync(engine, contacts, me_id=None)
    assert engine.directory_status()["cards"] == 2

    # The next complete read no longer contains c-b → its index rows are gone.
    _run_sync(engine, contacts[:1], me_id=None)
    assert engine.directory_status()["cards"] == 1


def test_directory_resync_is_digest_stable() -> None:
    engine = PeopleEngine(db_path=":memory:", now=NOW)
    engine.initialize()
    contacts = [_contact(f"c{i}", f"P{i}", "Example", (f"p{i}@example.com",)) for i in range(10)]
    _run_sync(engine, contacts, me_id=None)
    people_after_first = _people_count(engine)
    _run_sync(engine, contacts, me_id=None)
    assert _people_count(engine) == people_after_first  # idempotent, no churn


# ── first-run-integrity-hardening (audit findings 3): typed relation pairs ──────────────────


def _card_row(engine: PeopleEngine, card_id: str) -> tuple[list[str], list[str]]:
    conn = engine._conn_or_raise()
    row = conn.execute(
        "SELECT relation_labels, relation_names FROM directory_cards WHERE card_id = ?",
        (card_id,),
    ).fetchone()
    assert row is not None, f"card {card_id} not stored"
    return json.loads(row[0]), json.loads(row[1])


def test_relation_label_change_updates_digest_and_stored_relation() -> None:
    """ "Alex — spouse" → "Alex — sibling" MUST land: labels are digest content."""
    engine = PeopleEngine(db_path=":memory:", now=NOW)
    engine.initialize()

    _run_sync(
        engine,
        [_contact("cn-1", "Rel", "Holder", relations=(("spouse", "Alex Rel"),))],
        me_id=None,
    )
    labels, names = _card_row(engine, "cn-1")
    assert labels == ["spouse"] and names == ["Alex Rel"]

    _run_sync(
        engine,
        [_contact("cn-1", "Rel", "Holder", relations=(("sibling", "Alex Rel"),))],
        me_id=None,
    )
    labels, names = _card_row(engine, "cn-1")
    assert labels == ["sibling"], "a relation LABEL change must update the stored card"


def test_duplicate_card_coalesce_preserves_relation_pairing() -> None:
    """Coalescing merges (label, name) PAIRS — independent dedup destroys the pairing."""
    engine = PeopleEngine(db_path=":memory:", now=NOW)
    engine.initialize()

    # Two raw reads of the SAME card id: one names Ann as spouse, the other Ann as child
    # (a unified-contact duplicate). Independent dedup collapses names to one "Ann" while
    # keeping two labels — provably unpaired.
    _run_sync(
        engine,
        [
            _contact("cn-dup", "Pair", "Holder", relations=(("spouse", "Ann Pair"),)),
            _contact("cn-dup", "Pair", "Holder", relations=(("child", "Ann Pair"),)),
        ],
        me_id=None,
    )
    labels, names = _card_row(engine, "cn-dup")
    assert len(labels) == len(names), f"pairing destroyed: {labels} vs {names}"
    assert set(zip(labels, names, strict=True)) == {("spouse", "Ann Pair"), ("child", "Ann Pair")}


# ── first-run-integrity-hardening (finding 4): unique-match-only relation seeding ───────────


def test_ambiguous_relation_names_become_suggestions_not_bulk_activation() -> None:
    """Three dormant "John Smith" cards + a Me-card relation "John Smith": ZERO auto-activate;
    each becomes a confirmable family suggestion instead (a display name is not an identity)."""
    engine = PeopleEngine(db_path=":memory:", now=NOW)
    engine.initialize()

    contacts = [
        _contact(
            "cn-me",
            "Alex",
            "Morgan",
            emails=("owner@example.com",),
            relations=(("child", "John Smith"),),
        ),
        _contact("cn-js1", "John", "Smith", emails=("john1@example.com",)),
        _contact("cn-js2", "John", "Smith", emails=("john2@example.org",)),
        _contact("cn-js3", "John", "Smith", emails=("john3@example.net",)),
    ]
    _run_sync(engine, contacts, me_id="cn-me")

    conn = engine._conn_or_raise()
    activated = conn.execute(
        "SELECT COUNT(*) FROM directory_cards "
        "WHERE activated_canonical_id IS NOT NULL AND is_me = 0"
    ).fetchone()[0]
    assert activated == 0, "ambiguous relation names must never bulk-activate"
    pending = conn.execute(
        "SELECT card_id, suggested_relation FROM family_candidate_suggestions "
        "WHERE status = 'pending'"
    ).fetchall()
    assert len(pending) == 3, pending
    assert {r[1] for r in pending} == {"child"}

    # Idempotent: a re-run parks nothing new.
    _run_sync(engine, contacts, me_id="cn-me")
    again = conn.execute(
        "SELECT COUNT(*) FROM family_candidate_suggestions WHERE status = 'pending'"
    ).fetchone()[0]
    assert again == 3


def test_unique_relation_name_still_auto_activates() -> None:
    """Exactly one matching dormant card keeps the fast path: activate as relation_seed."""
    engine = PeopleEngine(db_path=":memory:", now=NOW)
    engine.initialize()
    contacts = [
        _contact(
            "cn-me",
            "Alex",
            "Morgan",
            emails=("owner@example.com",),
            relations=(("spouse", "Sally Unique"),),
        ),
        _contact("cn-sally", "Sally", "Unique", emails=("sally@example.com",)),
    ]
    _run_sync(engine, contacts, me_id="cn-me")
    conn = engine._conn_or_raise()
    row = conn.execute(
        "SELECT activation_provenance FROM directory_cards WHERE card_id = 'cn-sally'"
    ).fetchone()
    assert row is not None and row[0] == "relation_seed"
