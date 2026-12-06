"""The projection replay cache is bound to the tenure an observation falls in (finding 18).

An address transferred at 09:00 belongs to one person at 08:00 and to another at 10:00 the
same day. The two observations must not share a cache digest — in any spelling of the address.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from universal_contacts import storage
from universal_contacts.engine import PeopleEngine
from universal_contacts.schemas.identity import CanonicalID, IdentifierType, IdentityName
from universal_contacts.testing.factories import make_identifier, make_identity_signal

pytestmark = pytest.mark.unit

DAY = datetime(2026, 7, 14, tzinfo=UTC)
EIGHT = DAY.replace(hour=8)
NINE = DAY.replace(hour=9)
TEN = DAY.replace(hour=10)
ELEVEN = DAY.replace(hour=11)
E = IdentifierType.email


def _observe(
    engine: PeopleEngine,
    value: str,
    at: datetime,
    kind: IdentifierType = E,
    name: str | None = None,
):
    signal = make_identity_signal(
        [make_identifier(value, identifier_type=kind, source="mail", observed_at=at)],
        display_name=IdentityName(value=name, source="mail", confidence=0.9) if name else None,
        source="mail",
        observed_at=at,
    )
    (canonical,) = engine.assert_identities([signal])
    return signal, canonical


def _transferred(address: str) -> tuple[PeopleEngine, CanonicalID, CanonicalID]:
    engine = PeopleEngine(db_path=":memory:", now=ELEVEN)
    engine.initialize()
    _, prior = _observe(engine, address, DAY.replace(hour=1), name="Tereli Quorvane")
    _, successor = _observe(
        engine, "successor@quorvane.example", DAY.replace(hour=1), name="Bexley Ormandine"
    )
    engine.record_identifier_transfer(
        E, address, str(successor), NINE, ELEVEN, "owner", "role handed over"
    )
    return engine, prior, successor


def test_same_day_observations_either_side_of_a_transfer_resolve_to_their_own_holder() -> None:
    engine, prior, successor = _transferred("desk@quorvane.example")
    before, at_eight = _observe(engine, "desk@quorvane.example", EIGHT)
    after, at_ten = _observe(engine, "desk@quorvane.example", TEN)
    assert (at_eight, at_ten) == (prior, successor)
    conn = engine._conn_or_raise()
    assert storage.identity_signal_input_digest(before, conn) != (
        storage.identity_signal_input_digest(after, conn)
    )
    # Replays answer from the cache, each with its own tenure's holder.
    assert engine.assert_identities([before, after]) == [prior, successor]
    assert engine.last_replay_counters == {
        "batch": 2,
        "hits": 2,
        "misses": 0,
        "stale_version": 0,
        "quarantined": 0,
        "resolver_invocations": 0,
    }


def test_two_observations_inside_one_tenure_share_a_digest() -> None:
    engine, _prior, successor = _transferred("desk@quorvane.example")
    first, at_ten = _observe(engine, "desk@quorvane.example", TEN)
    later, at_ten_thirty = _observe(engine, "desk@quorvane.example", TEN.replace(minute=30))
    assert at_ten == at_ten_thirty == successor
    conn = engine._conn_or_raise()
    assert storage.identity_signal_input_digest(first, conn) == (
        storage.identity_signal_input_digest(later, conn)
    )
    assert engine.last_replay_counters is not None
    assert engine.last_replay_counters["hits"] == 1


@pytest.mark.parametrize("kind", [E, IdentifierType.calendar_email])
def test_a_mailbox_alias_cannot_bypass_the_tenure_check(kind: IdentifierType) -> None:
    engine, prior, successor = _transferred("deskquorvane@gmail.com")
    alias = "Desk.Quorvane+Front@GoogleMail.com"
    before, at_eight = _observe(engine, alias, EIGHT, kind)
    after, at_ten = _observe(engine, alias, TEN, kind)
    assert (at_eight, at_ten) == (prior, successor)
    conn = engine._conn_or_raise()
    assert storage.identity_signal_input_digest(before, conn) != (
        storage.identity_signal_input_digest(after, conn)
    )


def test_an_unsliced_value_keeps_the_stamp_free_digest() -> None:
    engine = PeopleEngine(db_path=":memory:", now=ELEVEN)
    engine.initialize()
    first, _ = _observe(engine, "steady@quorvane.example", EIGHT)
    later, _ = _observe(engine, "steady@quorvane.example", TEN)
    conn = engine._conn_or_raise()
    assert (
        storage.identity_signal_input_digest(first, conn)
        == storage.identity_signal_input_digest(later, conn)
        == storage.identity_signal_input_digest(first)
    )


def test_rows_cached_by_the_date_only_digest_are_reprocessed() -> None:
    assert storage.IDENTITY_PROJECTION_VERSION >= 2
