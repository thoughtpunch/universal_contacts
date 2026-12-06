"""One normalizer for the whole email family, at storage and at lookup (review finding 19).

A calendar, chat or meeting address and a plain email of the same mailbox are one key. Rows
written under the older lowercase-only key are re-keyed in place when the engine starts; raw
values and identifier types are kept, and a collision between two people is queued for review.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from universal_contacts import storage
from universal_contacts.engine import PeopleEngine
from universal_contacts.normalization import normalize
from universal_contacts.schemas.identity import IdentifierType, IdentityName
from universal_contacts.schemas.owner_profile import OwnerCandidate
from universal_contacts.testing.factories import make_identifier, make_identity_signal

pytestmark = pytest.mark.unit

NOW = datetime(2026, 6, 2, 8, tzinfo=UTC)
NOW_S = NOW.isoformat()
E = IdentifierType.email
CE = IdentifierType.calendar_email
ALIAS = "Tereli.Quorvane+Sync@GoogleMail.com"
KEY = "tereliquorvane@gmail.com"
A = "00000000-0000-4000-8000-00000000000a"
B = "00000000-0000-4000-8000-00000000000b"


def _engine(db_path: str = ":memory:") -> PeopleEngine:
    engine = PeopleEngine(db_path=db_path, now=NOW)
    engine.initialize()
    return engine


def _signal(kind: IdentifierType, value: str, name: str = "Tereli Quorvane", source: str = "test"):
    return make_identity_signal(
        [make_identifier(value, identifier_type=kind, source=source, observed_at=NOW)],
        display_name=IdentityName(value=name, source=source, confidence=0.9),
        source=source,
        observed_at=NOW,
    )


def _legacy_row(conn, person_id: str, kind: str, value: str, key: str | None = None) -> None:
    """A row as the lowercase-only normalizer wrote it."""
    if storage.get_person(conn, person_id) is None:
        storage.create_person(conn, person_id, "Tereli Quorvane", NOW_S)
    storage.insert_identifier(
        conn, person_id, kind, value, key or value.strip().lower(), "legacy", NOW_S
    )


@pytest.mark.parametrize(
    "kind", [E, CE, IdentifierType.slack_email, IdentifierType.zoom_email]
)
def test_every_email_family_type_normalizes_to_one_key(kind: IdentifierType) -> None:
    assert normalize(make_identifier(ALIAS, identifier_type=kind)) == KEY


def test_a_calendar_alias_and_the_plain_mailbox_are_one_person() -> None:
    engine = _engine()
    (first,) = engine.assert_identities([_signal(CE, ALIAS, source="apple_calendar")])
    (second,) = engine.assert_identities([_signal(E, KEY, source="mail")])
    assert first == second
    assert storage.count_persons(engine._conn_or_raise()) == 1
    for kind in (E, CE, IdentifierType.slack_email):
        assert engine.get_canonical_id_for_identifier(kind, "tereli.quorvane@gmail.com") == first


def test_owner_confirmation_stores_and_finds_the_family_key() -> None:
    engine = _engine()
    (existing,) = engine.assert_identities([_signal(E, KEY, source="mail")])
    assert engine.confirm_owner(OwnerCandidate(email=ALIAS, source="test", confidence=0.9)) == (
        existing
    )

    fresh = _engine()
    owner = fresh.confirm_owner(OwnerCandidate(email=ALIAS, source="test", confidence=0.9))
    row = fresh._conn_or_raise().execute(
        "SELECT value, normalized_value FROM identifiers WHERE canonical_id = ?", (str(owner),)
    ).fetchone()
    assert tuple(row) == (ALIAS, KEY)
    assert fresh.get_canonical_id_for_identifier(CE, KEY) == owner


def test_existing_rows_are_rekeyed_once_and_keep_resolving(tmp_path: Path) -> None:
    db = str(tmp_path / "people.db")
    engine = _engine(db)
    conn = engine._conn_or_raise()
    with conn:
        _legacy_row(conn, A, "calendar_email", ALIAS)
        _legacy_row(conn, A, "email", " Owner.Confirmed@Gmail.com", "owner.confirmed@gmail.com")
        _legacy_row(conn, A, "slack_email", "tereli@quorvane.example")
    assert engine.get_canonical_id_for_identifier(E, KEY) is None  # the stale key is unreachable

    restarted = _engine(db)
    conn = restarted._conn_or_raise()
    rows = conn.execute(
        "SELECT identifier_type, value, normalized_value FROM identifiers ORDER BY seq"
    ).fetchall()
    assert [tuple(r) for r in rows] == [
        ("calendar_email", ALIAS, KEY),
        ("email", " Owner.Confirmed@Gmail.com", "ownerconfirmed@gmail.com"),
        ("slack_email", "tereli@quorvane.example", "tereli@quorvane.example"),
    ]
    assert str(restarted.get_canonical_id_for_identifier(E, KEY)) == A
    assert str(restarted.get_canonical_id_for_identifier(CE, "ownerconfirmed@gmail.com")) == A

    before = [tuple(r) for r in conn.execute("SELECT * FROM identifiers ORDER BY seq")]
    with conn:
        assert storage.rekey_email_family_identifiers(conn, NOW_S) == {
            "rekeyed": 0,
            "redundant": 0,
            "collisions": [],
        }
    assert [tuple(r) for r in conn.execute("SELECT * FROM identifiers ORDER BY seq")] == before


def test_a_rekey_that_lands_on_the_same_person_keeps_both_rows() -> None:
    engine = _engine()
    conn = engine._conn_or_raise()
    with conn:
        _legacy_row(conn, A, "calendar_email", KEY)
        _legacy_row(conn, A, "calendar_email", ALIAS)
        summary = storage.rekey_email_family_identifiers(conn, NOW_S)
    assert summary == {"rekeyed": 0, "redundant": 1, "collisions": []}
    assert conn.execute("SELECT COUNT(*) FROM identifiers").fetchone()[0] == 2
    assert str(engine.get_canonical_id_for_identifier(E, ALIAS)) == A


def test_a_rekey_collision_between_two_people_is_queued_for_review(tmp_path: Path) -> None:
    db = str(tmp_path / "people.db")
    engine = _engine(db)
    conn = engine._conn_or_raise()
    with conn:
        _legacy_row(conn, A, "calendar_email", KEY)  # A already holds the family key
        _legacy_row(conn, B, "calendar_email", ALIAS)  # B's stale row would land on it
        _legacy_row(conn, B, "slack_email", "Other.Alias@gmail.com")
        _legacy_row(conn, A, "email", "otheralias@gmail.com")  # cross-type, same key

    restarted = _engine(db)
    conn = restarted._conn_or_raise()
    assert storage.count_persons(conn) == 2  # nobody was merged
    assert conn.execute("SELECT COUNT(*) FROM merge_log").fetchone()[0] == 0
    stale = conn.execute(
        "SELECT normalized_value FROM identifiers WHERE value = ?", (ALIAS,)
    ).fetchone()[0]
    assert stale == ALIAS.lower()  # the contested row is left exactly as it was
    candidates = conn.execute(
        "SELECT a_canonical_id, b_canonical_id, status, reasons FROM merge_candidates"
    ).fetchall()
    assert len(candidates) == 1
    assert {candidates[0][0], candidates[0][1]} == {A, B}
    assert candidates[0][2] == "pending"
    assert '"email_family_rekey"' in candidates[0][3]
    assert KEY not in candidates[0][3] and "otheralias" not in candidates[0][3]
    # The cross-type collision makes the address ambiguous: it resolves to nobody.
    assert restarted.get_canonical_id_for_identifier(E, "otheralias@gmail.com") is None

    again = _engine(db)
    assert again._conn_or_raise().execute(
        "SELECT COUNT(*) FROM merge_candidates"
    ).fetchone()[0] == 1


def test_a_vetoed_collision_is_not_proposed_again(tmp_path: Path) -> None:
    db = str(tmp_path / "people.db")
    engine = _engine(db)
    conn = engine._conn_or_raise()
    with conn:
        _legacy_row(conn, A, "calendar_email", KEY)
        _legacy_row(conn, B, "calendar_email", ALIAS)
        storage.veto_pair(conn, A, B, "different people", NOW_S)
    restarted = _engine(db)
    assert restarted._conn_or_raise().execute(
        "SELECT COUNT(*) FROM merge_candidates"
    ).fetchone()[0] == 0


def test_a_removal_recorded_under_the_old_key_still_blocks_reattachment() -> None:
    engine = _engine()
    (person,) = engine.assert_identities(
        [
            make_identity_signal(
                [
                    make_identifier("tereli@quorvane.example", observed_at=NOW),
                    make_identifier(ALIAS, identifier_type=CE, observed_at=NOW),
                ],
                observed_at=NOW,
            )
        ]
    )
    conn = engine._conn_or_raise()
    seq = conn.execute("SELECT seq FROM identifiers WHERE value = ?", (ALIAS,)).fetchone()[0]
    engine.remove_identifier(str(person), str(seq), "not theirs", "owner")
    # Rewrite the audit row's key to what the lowercase-only normalizer recorded.
    with conn:
        conn.execute(
            "UPDATE corrections SET old_value = ? WHERE correction_type = 'identifier_remove'",
            (ALIAS.lower(),),
        )
    removed_emails, removed_typed = storage.standing_identifier_removals(conn, str(person))
    assert removed_emails == {KEY} and removed_typed == set()


def test_a_release_recorded_under_the_old_key_is_read_under_the_family_key() -> None:
    engine = _engine()
    conn = engine._conn_or_raise()
    with conn:
        _legacy_row(conn, A, "email", "tereli@quorvane.example")
        storage.write_correction(
            conn,
            correction_type="identifier_release",
            entity_canonical_id=A,
            reason="left",
            source="owner",
            now=NOW_S,
            field="calendar_email",
            old_value=ALIAS.lower(),
            new_value="2026-05-01T00:00:00+00:00",
        )
        _legacy_row(conn, A, "calendar_email", ALIAS, KEY)
        assert storage.reapply_identifier_transfers(conn, NOW_S) == 1
    assert storage.standing_identifier_releases(conn, A) == {KEY: "2026-05-01T00:00:00+00:00"}
    closed = conn.execute(
        "SELECT valid_until FROM identifiers WHERE normalized_value = ?", (KEY,)
    ).fetchone()[0]
    assert closed == "2026-05-01T00:00:00+00:00"
