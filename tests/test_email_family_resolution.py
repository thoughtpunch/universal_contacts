"""Email-family equivalence at the ONE lookup seam (calendar-contacts-bellwether-closure).

The real-store bug this reproduces: calendar ingest writes attendee identifiers typed
``calendar_email`` while read-side resolvers infer plain ``email``; the exact
``(type, value)`` lookup missed 213/220 calendar identifiers, so every meeting attendee
rendered ``@person[unresolved:…]`` and the day-pass ``resolved_share`` was 0.00.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from universal_contacts import storage
from universal_contacts.engine import PeopleEngine
from universal_contacts.schemas.identity import IdentifierType, RawIdentifier
from universal_contacts.schemas.name_inference import EMAIL_FAMILY_IDENTIFIER_TYPES
from universal_contacts.testing.factories import make_identifier as _make_identifier
from universal_contacts.testing.factories import make_identity_signal as _make_identity_signal

NOW = datetime(2024, 1, 15, 12, 0, 0, tzinfo=UTC)
# Probes ask about the present of this pinned world (as-of contract).
AS_OF = "2026-09-01T00:00:00+00:00"


def make_engine() -> PeopleEngine:
    engine = PeopleEngine(db_path=":memory:", now=NOW)
    engine.initialize()
    return engine


def ident(itype: IdentifierType, value: str) -> RawIdentifier:
    return _make_identifier(value, identifier_type=itype, source="test", observed_at=NOW)


@pytest.mark.unit
def test_calendar_email_resolves_from_plain_email_probe() -> None:
    """The exact real-store miss: a `calendar_email`-stored address found by an `email` probe."""
    engine = make_engine()
    signal = _make_identity_signal(
        [ident(IdentifierType.calendar_email, "colleague@example.com")],
        source="apple_calendar",
        co_occurrence_context="test signal",
    )
    [expected_id] = engine.assert_identities([signal])

    found = engine.resolve(ident(IdentifierType.email, "colleague@example.com"))
    assert found == expected_id


@pytest.mark.unit
def test_plain_email_resolves_from_calendar_email_probe() -> None:
    """Equivalence is symmetric: an `email`-stored address found by a `calendar_email` probe."""
    engine = make_engine()
    signal = _make_identity_signal(
        [ident(IdentifierType.email, "alice@example.com")],
        source="apple_contacts",
        co_occurrence_context="test signal",
    )
    [expected_id] = engine.assert_identities([signal])

    found = engine.resolve(ident(IdentifierType.calendar_email, "alice@example.com"))
    assert found == expected_id


@pytest.mark.unit
def test_ambiguous_cross_family_match_fails_closed() -> None:
    """Same value under two family types on DIFFERENT canonicals → no-match, never a winner."""
    engine = make_engine()
    conn = engine._conn_or_raise()
    now_s = NOW.isoformat()
    storage.create_person(conn, "person-a", "A", now_s)
    storage.create_person(conn, "person-b", "B", now_s)
    storage.insert_identifier(
        conn, "person-a", "email", "shared@example.com", "shared@example.com", "test", now_s
    )
    # LEGACY split-record state: the live writer now dedups the email FAMILY, so the
    # cross-family divergence this test guards must be constructed raw (pre-existing data).
    conn.execute(
        """INSERT INTO identifiers
           (canonical_id, identifier_type, value, normalized_value, source, observed_at)
           VALUES ('person-b', 'calendar_email', 'shared@example.com',
                   'shared@example.com', 'test', ?)""",
        (now_s,),
    )
    conn.commit()

    assert storage.lookup_identifier(conn, "email", "shared@example.com", as_of=AS_OF) is None
    assert (
        storage.lookup_identifier(conn, "calendar_email", "shared@example.com", as_of=AS_OF) is None
    )


@pytest.mark.unit
def test_non_family_types_stay_exact() -> None:
    """A non-email type keeps the exact (type, value) contract — no family widening."""
    engine = make_engine()
    signal = _make_identity_signal(
        [ident(IdentifierType.phone_e164, "+15550001234")],
        source="test",
        co_occurrence_context="test signal",
    )
    [expected_id] = engine.assert_identities([signal])
    conn = engine._conn_or_raise()

    assert storage.lookup_identifier(conn, "phone_e164", "+15550001234", as_of=AS_OF) == str(
        expected_id.value
    )
    # A different type probing the same value must NOT match.
    assert storage.lookup_identifier(conn, "imessage_handle", "+15550001234", as_of=AS_OF) is None


@pytest.mark.unit
def test_family_lookup_query_plan_is_index_backed() -> None:
    """E080 discipline: the family IN-probe stays on the UNIQUE(type, normalized_value) index."""
    engine = make_engine()
    conn = engine._conn_or_raise()
    placeholders = ",".join("?" for _ in EMAIL_FAMILY_IDENTIFIER_TYPES)
    plan_rows = conn.execute(
        "EXPLAIN QUERY PLAN SELECT DISTINCT canonical_id FROM identifiers "
        f"WHERE identifier_type IN ({placeholders}) AND normalized_value = ? "
        f"AND {storage._AS_OF_PREDICATE}",
        (*EMAIL_FAMILY_IDENTIFIER_TYPES, "probe@example.com", AS_OF, AS_OF),
    ).fetchall()
    plan = " | ".join(str(row) for row in plan_rows)
    assert "USING" in plan and "INDEX" in plan.upper(), plan
    assert "SCAN identifiers" not in plan, plan


@pytest.mark.unit
def test_lookup_uses_shared_family_constant() -> None:
    """RZI-014: the equivalence class is the the shared schemas single home, not a local copy."""
    src = storage.lookup_identifier.__doc__ or ""
    assert "EMAIL_FAMILY_IDENTIFIER_TYPES" in src
    assert EMAIL_FAMILY_IDENTIFIER_TYPES == ("email", "slack_email", "zoom_email", "calendar_email")


# ── F5 people health honesty (calendar-contacts-bellwether-closure) ───────────


@pytest.mark.unit
def test_source_sync_status_reports_real_heartbeat() -> None:
    """The ONE typed accessor: after a successful provider sync the heartbeat is REAL —
    not the null the old CLI's swallowed AttributeError rendered forever."""
    engine = make_engine()
    engine.record_provider_sync("apple_contacts", NOW)

    status = engine.source_sync_status(["apple_contacts", "local_heuristics"])
    assert status["apple_contacts"] is not None
    assert status["apple_contacts"].date() == NOW.date()
    assert status["local_heuristics"] is None  # genuinely never synced


@pytest.mark.unit
def test_source_sync_status_raises_when_uninitialized() -> None:
    """A read failure is loud and typed — never coerced into 'never synced' (F5)."""
    from universal_contacts.schemas.errors import UniversalContactsError

    engine = PeopleEngine(db_path=":memory:", now=NOW)  # NOT initialized
    with pytest.raises(UniversalContactsError):
        engine.source_sync_status(["apple_contacts"])


@pytest.mark.unit
def test_cli_health_renders_real_last_sync(tmp_path) -> None:
    """`universal-contacts health` agrees with the engine heartbeat (surface agreement, F5)."""
    import json as _json

    from click.testing import CliRunner

    from universal_contacts.cli import cli as people_cli

    db_path = str(tmp_path / "people.db")
    engine = PeopleEngine(db_path=db_path, now=NOW)
    engine.initialize()
    engine.record_provider_sync("apple_contacts", NOW)

    result = CliRunner().invoke(people_cli, ["--db", db_path, "health", "--json"])
    assert result.exit_code == 0, result.output
    payload = _json.loads(result.output)
    by_source = {s["source"]: s["last_sync_at"] for s in payload["sources"]}
    assert by_source["apple_contacts"] is not None
    assert by_source["apple_contacts"].startswith("2024-01-15")
