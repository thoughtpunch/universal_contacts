"""Person-vs-service classification does not fire on incidental text (review finding 24).

A service mailbox is recognised by whole role tokens in its local part, the email family is
judged together, and a human account on the record defeats a merely lexical match.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from universal_contacts import storage
from universal_contacts.classification import classify_entity_kind
from universal_contacts.engine import PeopleEngine
from universal_contacts.schemas.identity import EntityKind, IdentifierType, RawIdentifier

pytestmark = pytest.mark.unit

NOW = datetime(2026, 5, 4, 10, tzinfo=UTC)
E = IdentifierType.email
CE = IdentifierType.calendar_email


def _ident(kind: IdentifierType, value: str) -> RawIdentifier:
    return RawIdentifier(identifier_type=kind, value=value, source="test", observed_at=NOW)


@pytest.mark.parametrize(
    "address",
    [
        "tereli.notificationson@example.com",  # a surname that merely contains a marker
        "bouncelle.quorvane@example.com",
        "malerts@example.com",
        "statementsworth@example.com",
        "v.noreplyson@example.com",
    ],
)
def test_a_marker_inside_a_longer_word_is_not_a_service(address: str) -> None:
    assert classify_entity_kind("Tereli Quorvane", [_ident(E, address)]) is EntityKind.person


@pytest.mark.parametrize(
    "address",
    [
        "noreply@example.com",
        "noreply+tag@example.com",
        "no-reply@example.com",
        "do_not_reply@example.com",
        "orders-notification@example.org",
        "Brokerage.Alerts@example.com",
        "mailer-daemon@example.com",
        "bounces+abc123@example.com",
        "e-receipt@example.com",
        "auto.confirm@example.com",
    ],
)
def test_a_whole_role_token_still_marks_a_service(address: str) -> None:
    assert classify_entity_kind("Some Sender", [_ident(E, address)]) is EntityKind.service


def test_the_email_family_is_judged_together() -> None:
    human_calendar_and_role_mailbox = [
        _ident(E, "info@quorvane.example"),
        _ident(CE, "tereli@quorvane.example"),
    ]
    assert classify_entity_kind("Tereli Quorvane", human_calendar_and_role_mailbox) is (
        EntityKind.person
    )
    every_address_automated = [
        _ident(E, "no-reply@quorvane.example"),
        _ident(CE, "calendar-notification@quorvane.example"),
    ]
    assert classify_entity_kind("Quorvane", every_address_automated) is EntityKind.service
    assert (
        classify_entity_kind("Quorvane", [_ident(CE, "noreply@quorvane.example")])
        is EntityKind.service
    )


def test_a_human_account_defeats_a_lexical_match_but_not_an_exact_role_address() -> None:
    slack = _ident(IdentifierType.slack_uid, "U0SYNTH0001")
    lexical = _ident(E, "tereli.alerts@quorvane.example")
    assert classify_entity_kind("Tereli Alerts", [lexical]) is EntityKind.service
    assert classify_entity_kind("Tereli Alerts", [lexical, slack]) is EntityKind.person
    exact = _ident(E, "no-reply@quorvane.example")
    assert classify_entity_kind("Quorvane", [exact, slack]) is EntityKind.service


def test_reclassification_releases_a_person_the_old_rule_marked_service() -> None:
    engine = PeopleEngine(db_path=":memory:", now=NOW)
    engine.initialize()
    conn = engine._conn_or_raise()
    person_id = "00000000-0000-4000-8000-0000000000c1"
    address = "tereli.notificationson@example.com"
    with conn:
        storage.create_person(conn, person_id, "Tereli Quorvane", NOW.isoformat())
        storage.insert_identifier(conn, person_id, "email", address, address, "mail", NOW.isoformat())
        # What the substring rule stamped before this fix.
        storage.set_person_entity_kind(conn, person_id, "service", "classifier", NOW.isoformat())
    engine.reclassify_entity_kinds(NOW)
    row = conn.execute(
        "SELECT entity_kind, entity_kind_source FROM persons WHERE id = ?", (person_id,)
    ).fetchone()
    assert tuple(row) == ("person", "classifier")

    engine.assert_entity_kind(person_id, "service", "owner said so", "owner")
    engine.reclassify_entity_kinds(NOW)
    row = conn.execute(
        "SELECT entity_kind, entity_kind_source FROM persons WHERE id = ?", (person_id,)
    ).fetchone()
    assert tuple(row) == ("service", "owner")
