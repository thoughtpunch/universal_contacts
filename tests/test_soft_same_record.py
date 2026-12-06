"""Soft values never attach an observation across records (review finding 17).

Two providers describing someone with the same name and the same company URL are two
observations: the second becomes its own person plus a review candidate. Only a replay of the
very observation that created a projection answers with that projection.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from universal_contacts import resolution, storage
from universal_contacts.engine import PeopleEngine
from universal_contacts.schemas.identity import IdentifierType, IdentityName
from universal_contacts.testing.factories import make_identifier, make_identity_signal

pytestmark = pytest.mark.unit

NOW = datetime(2026, 6, 23, 9, tzinfo=UTC)
URL = IdentifierType.url
ORG = IdentifierType.org
NAME = "Tereli Quorvane"
SITE = "https://quorbex.example/team"


def _engine() -> PeopleEngine:
    engine = PeopleEngine(db_path=":memory:", now=NOW)
    engine.initialize()
    return engine


def _signal(source: str, *idents: tuple[IdentifierType, str], at: datetime = NOW):
    return make_identity_signal(
        [make_identifier(v, identifier_type=t, source=source, observed_at=at) for t, v in idents],
        display_name=IdentityName(value=NAME, source=source, confidence=0.9),
        source=source,
        observed_at=at,
    )


def _pending_pairs(engine: PeopleEngine) -> list[set[str]]:
    rows = engine._conn_or_raise().execute(
        "SELECT a_canonical_id, b_canonical_id FROM merge_candidates WHERE status = 'pending'"
    )
    return [{str(a), str(b)} for a, b in rows]


def test_another_providers_record_with_the_same_soft_values_is_its_own_person() -> None:
    engine = _engine()
    (first,) = engine.assert_identities([_signal("directory_a", (URL, SITE), (ORG, "Quorbex"))])
    (second,) = engine.assert_identities([_signal("directory_b", (URL, SITE))])
    assert second != first
    assert storage.count_persons(engine._conn_or_raise()) == 2
    assert _pending_pairs(engine) == [{str(first), str(second)}]


def test_a_different_record_from_the_same_provider_is_its_own_person() -> None:
    engine = _engine()
    (first,) = engine.assert_identities([_signal("directory_a", (URL, SITE), (ORG, "Quorbex"))])
    (second,) = engine.assert_identities([_signal("directory_a", (URL, SITE))])
    assert second != first
    assert _pending_pairs(engine) == [{str(first), str(second)}]


def test_an_exact_replay_answers_from_its_projection_even_when_the_cache_is_stale() -> None:
    engine = _engine()
    signal = _signal("directory_a", (URL, SITE), (ORG, "Quorbex"))
    (first,) = engine.assert_identities([signal])
    conn = engine._conn_or_raise()
    with conn:
        conn.execute("UPDATE identity_projection_state SET projection_version = 1")
    later = _signal("directory_a", (URL, SITE), (ORG, "Quorbex"), at=NOW.replace(hour=17))
    assert engine.assert_identities([later, signal]) == [first, first]
    assert engine.last_replay_counters is not None
    assert engine.last_replay_counters["stale_version"] == 2
    assert storage.count_persons(conn) == 1
    assert _pending_pairs(engine) == []


def test_a_replay_is_not_honoured_once_the_holder_no_longer_has_the_values() -> None:
    engine = _engine()
    signal = _signal("directory_a", (URL, SITE))
    (first,) = engine.assert_identities([signal])
    conn = engine._conn_or_raise()
    other = "00000000-0000-4000-8000-0000000000d1"
    with conn:
        storage.create_person(conn, other, "Bexley Ormandine", NOW.isoformat())
        conn.execute("UPDATE identifiers SET canonical_id = ?", (other,))
        conn.execute("UPDATE identity_projection_state SET projection_version = 1")
    (again,) = engine.assert_identities([signal])
    assert str(again) not in {str(first), other}


def test_the_resolver_alone_never_treats_soft_agreement_as_a_replay() -> None:
    engine = _engine()
    conn = engine._conn_or_raise()
    signal = _signal("directory_a", (URL, SITE))
    with conn:
        first = resolution.process_signal(conn, signal, 0.85, NOW.isoformat())
        second = resolution.process_signal(conn, signal, 0.85, NOW.isoformat())
        replayed = resolution.process_signal(
            conn, signal, 0.85, NOW.isoformat(), replay_of=first
        )
    assert second != first and replayed == first
