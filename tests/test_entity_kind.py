"""Entity-kind classification + durable owner reclassification (pre-launch-daily-report-trust).

Organizations and automated services are never person-relationship counterparties. The
classifier stamps the facet; an owner assertion always wins and survives a reset-reproject.
"""

from __future__ import annotations

import uuid as _uuid
from datetime import UTC, datetime

import pytest

from universal_contacts import storage
from universal_contacts.classification import classify_entity_kind
from universal_contacts.engine import PeopleEngine
from universal_contacts.errors import PersonNotFoundError
from universal_contacts.schemas.identity import EntityKind, IdentifierType, RawIdentifier

NOW = datetime(2024, 1, 15, 12, 0, 0, tzinfo=UTC)


def _ident(kind: IdentifierType, value: str) -> RawIdentifier:
    return RawIdentifier(identifier_type=kind, value=value, source="test", observed_at=NOW)


def make_engine() -> PeopleEngine:
    engine = PeopleEngine(db_path=":memory:", now=NOW)
    engine.initialize()
    return engine


def seed_person(engine: PeopleEngine, name: str, email: str | None = None) -> str:
    person_id = str(_uuid.uuid4())
    conn = engine._conn_or_raise()
    now_str = NOW.isoformat()
    with conn:
        storage.create_person(conn, person_id, name, now_str)
        if email is not None:
            storage.insert_identifier(
                conn, person_id, "email", email, email.lower(), "test", now_str
            )
    return person_id


# ── Classifier ────────────────────────────────────────────────────────────────


@pytest.mark.unit
def test_person_email_is_a_person() -> None:
    kind = classify_entity_kind(
        "Alice Example", [_ident(IdentifierType.email, "alice@example.com")]
    )
    assert kind is EntityKind.person


@pytest.mark.unit
def test_noreply_email_is_a_service() -> None:
    kind = classify_entity_kind(
        "Some Product", [_ident(IdentifierType.email, "no-reply@example.com")]
    )
    assert kind is EntityKind.service


@pytest.mark.unit
def test_notification_substring_email_is_a_service() -> None:
    kind = classify_entity_kind(
        "Payments", [_ident(IdentifierType.email, "orders-notification@example.org")]
    )
    assert kind is EntityKind.service


@pytest.mark.unit
def test_shortcode_only_is_a_service() -> None:
    kind = classify_entity_kind("729725", [_ident(IdentifierType.imessage_handle, "729725")])
    assert kind is EntityKind.service


@pytest.mark.unit
def test_service_shortcode_identifier_is_a_service() -> None:
    kind = classify_entity_kind("Verify", [_ident(IdentifierType.service_shortcode, "729725")])
    assert kind is EntityKind.service


@pytest.mark.unit
def test_shortcode_with_real_person_identifier_is_not_service() -> None:
    kind = classify_entity_kind(
        "Real Person",
        [
            _ident(IdentifierType.imessage_handle, "729725"),
            _ident(IdentifierType.email, "real@example.com"),
        ],
    )
    assert kind is EntityKind.person


@pytest.mark.unit
def test_org_suffix_name_is_organization() -> None:
    kind = classify_entity_kind(
        "Acme Widgets Inc", [_ident(IdentifierType.email, "team@example.com")]
    )
    # team@ is a role address → service takes precedence over org name.
    assert kind is EntityKind.service
    kind2 = classify_entity_kind(
        "Acme Widgets Inc", [_ident(IdentifierType.phone_e164, "+15550001234")]
    )
    assert kind2 is EntityKind.organization  # via the unambiguous "inc" suffix


@pytest.mark.unit
def test_surname_that_contains_org_substring_is_not_org() -> None:
    # "Bankston" must not match any org token (whole-word match only).
    kind = classify_entity_kind("Sam Bankston", [_ident(IdentifierType.phone_e164, "+15550009876")])
    assert kind is EntityKind.person


@pytest.mark.unit
def test_whole_word_common_noun_name_is_not_org() -> None:
    # H2: a common noun as a whole-word name ("Bank"/"Company"/"University") must NOT classify
    # organization — a nickname/surname would otherwise be silently hidden from the warmth surface.
    for name in ("Grandma Bank", "Dave University", "Company Softball"):
        kind = classify_entity_kind(name, [_ident(IdentifierType.phone_e164, "+15550001111")])
        assert kind is EntityKind.person, f"{name!r} wrongly classified {kind}"


@pytest.mark.unit
def test_alerts_mailbox_is_a_service() -> None:
    # An automated "…alerts@" sender (e.g. a brokerage alerts address like the witnessed
    # Fidelity.Alerts@) is near-certain service — caught by the mailbox, not a name token.
    kind = classify_entity_kind(
        "Some Brokerage", [_ident(IdentifierType.email, "Brokerage.Alerts@example.com")]
    )
    assert kind is EntityKind.service


# ── Reclassify pass stamps the facet ──────────────────────────────────────────


@pytest.mark.unit
def test_reclassify_stamps_service_facet() -> None:
    engine = make_engine()
    pid = seed_person(engine, "Payments", "no-reply@example.com")
    engine.reclassify_entity_kinds(NOW)
    from universal_contacts.schemas.ids import CanonicalID

    summary = engine.get_person(CanonicalID(value=_uuid.UUID(pid)))
    assert summary is not None
    assert summary.entity_kind is EntityKind.service


# ── Owner assertion is durable through a reset reproject ──────────────────────


@pytest.mark.unit
def test_owner_assertion_survives_reset_reproject() -> None:
    engine = make_engine()
    pid = seed_person(engine, "Payments", "no-reply@example.com")
    engine.reclassify_entity_kinds(NOW)
    # Owner says "that's a person, not a service".
    engine.assert_entity_kind(pid, "person", reason="owner correction", source="test")
    from universal_contacts.schemas.ids import CanonicalID

    cid = CanonicalID(value=_uuid.UUID(pid))
    assert engine.get_person(cid).entity_kind is EntityKind.person

    # A reset reproject would normally re-run the classifier (→ service). The ledger must win.
    engine.reclassify_entity_kinds(NOW)
    assert engine.get_person(cid).entity_kind is EntityKind.person

    # And the assertion row survives a projection reset directly.
    conn = engine._conn_or_raise()
    assert storage.get_entity_kind_assertions(conn).get(pid) == "person"


@pytest.mark.unit
def test_assert_entity_kind_rejects_invalid_value() -> None:
    from universal_contacts.errors import PeopleError

    engine = make_engine()
    pid = seed_person(engine, "Alice", "alice@example.com")
    with pytest.raises(PeopleError):
        engine.assert_entity_kind(pid, "robot", reason="bad", source="test")


@pytest.mark.unit
def test_assert_entity_kind_missing_person_raises() -> None:
    engine = make_engine()
    with pytest.raises(PersonNotFoundError):
        engine.assert_entity_kind(
            "00000000-0000-0000-0000-000000000000",
            "service",
            reason="x",
            source="test",
        )


@pytest.mark.unit
def test_get_active_person_none_for_merged_away() -> None:
    from universal_contacts.schemas.ids import CanonicalID

    engine = make_engine()
    pid = seed_person(engine, "Alice", "alice@example.com")
    survivor = seed_person(engine, "Alice B", "aliceb@example.com")
    conn = engine._conn_or_raise()
    with conn:
        storage.soft_delete_person(conn, pid, survivor, NOW.isoformat())
    cid = CanonicalID(value=_uuid.UUID(pid))
    # get_person still returns the merged row; get_active_person must not.
    assert engine.get_person(cid) is not None
    assert engine.get_active_person(cid) is None


@pytest.mark.unit
def test_classification_watermark_changes_on_assertion() -> None:
    engine = make_engine()
    pid = seed_person(engine, "Alice", "alice@example.com")
    engine.reclassify_entity_kinds(NOW)
    before = engine.classification_watermark()
    engine.assert_entity_kind(pid, "service", reason="owner", source="test")
    after = engine.classification_watermark()
    assert before != after


@pytest.mark.unit
def test_entity_kind_migration_idempotent() -> None:
    import sqlite3

    conn = sqlite3.connect(":memory:")
    storage.create_tables(conn)
    storage.create_tables(conn)
    cols = {row[1] for row in conn.execute("PRAGMA table_info(persons)").fetchall()}
    assert "entity_kind" in cols
    row = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='entity_kind_assertions'"
    ).fetchone()
    assert row is not None
