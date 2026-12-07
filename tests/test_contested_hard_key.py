"""One hard key answering for two people never merges them (review finding 3, partial).

Covered here: a single address held by two people (a legacy split across email-family
types), and the blocked path, which no longer attaches a record to an arbitrary cardless
claimant. A record whose DIFFERENT keys belong to different people still links them — that
part of the finding is parked on ``fix/ingest-hardening-review3-full``.
"""

from __future__ import annotations

import pytest
from merge_undo_support import NOW, add, assert_one, conn, live, make_engine, merge_events, signal

from universal_contacts.engine import PeopleEngine

pytestmark = pytest.mark.unit

NOW_S = NOW.isoformat()
ADDRESS = "tereli@quorvane.example"


def _pending(engine: PeopleEngine) -> list[tuple[frozenset[str], str]]:
    rows = conn(engine).execute(
        "SELECT a_canonical_id, b_canonical_id, reasons FROM merge_candidates "
        "WHERE status = 'pending'"
    )
    return [(frozenset((str(a), str(b))), str(reasons)) for a, b, reasons in rows]


def _holdings(engine: PeopleEngine) -> dict[str, set[tuple[str, str]]]:
    held: dict[str, set[tuple[str, str]]] = {}
    for person, kind, value in conn(engine).execute(
        "SELECT canonical_id, identifier_type, normalized_value FROM identifiers"
    ):
        held.setdefault(str(person), set()).add((str(kind), str(value)))
    return held


def _split_address(engine: PeopleEngine) -> tuple[str, str]:
    a = add(engine, "Tereli Quorvane", [ADDRESS])
    b = add(engine, "Bexley Ormandine", ["bexley@ormandine.example"])
    c = conn(engine)
    with c:  # the same address under a sibling type on another person
        c.execute(
            "INSERT INTO identifiers (canonical_id, identifier_type, value, normalized_value, "
            "source, observed_at, valid_from) VALUES (?, 'calendar_email', ?, ?, 'legacy', ?, ?)",
            (b, ADDRESS, ADDRESS, NOW_S, "0001-01-01T00:00:00+00:00"),
        )
    return a, b


def test_an_address_held_by_two_people_merges_nobody() -> None:
    engine = make_engine()
    a, b = _split_address(engine)
    before = _holdings(engine)

    resolved = assert_one(
        engine, signal("Tereli Quorvane", emails=(ADDRESS, "fresh@quorvane.example"))
    )

    assert resolved not in {a, b}
    assert live(engine, a) and live(engine, b) and merge_events(engine) == []
    after = _holdings(engine)
    assert {a: after[a], b: after[b]} == before  # no membership moved
    assert after[resolved] == {("email", "fresh@quorvane.example")}  # the contested key stays out
    pending = _pending(engine)
    assert {pair for pair, _ in pending} == {
        frozenset((a, b)), frozenset((a, resolved)), frozenset((b, resolved))
    }
    assert all('"ambiguous_hard_link"' in reasons for _, reasons in pending)
    assert all("quorvane.example" not in reasons for _, reasons in pending)


def test_a_vetoed_pair_sharing_an_address_is_not_proposed_again() -> None:
    engine = make_engine()
    a, b = _split_address(engine)
    engine.assert_fact("not_same", a, other_person_id=b)
    resolved = assert_one(engine, signal("Tereli Quorvane", emails=(ADDRESS,)))
    assert resolved not in {a, b} and merge_events(engine) == []
    assert frozenset((a, b)) not in {pair for pair, _ in _pending(engine)}


def test_a_record_with_its_own_card_anchors_there_when_an_address_is_contested() -> None:
    engine = make_engine()
    a, b = _split_address(engine)
    card = assert_one(
        engine, signal("Tereli Q.", emails=("tq@quorvane.example",), cards=("card-77",))
    )
    resolved = assert_one(
        engine, signal("Tereli Q.", emails=("tq@quorvane.example", ADDRESS), cards=("card-77",))
    )
    assert resolved == card and merge_events(engine) == []
    assert _holdings(engine)[card] == {
        ("apple_contact_id", "card-77"), ("email", "tq@quorvane.example")
    }
    assert {pair for pair, _ in _pending(engine)} == {
        frozenset((a, b)), frozenset((a, card)), frozenset((b, card))
    }


def test_a_blocked_link_never_attaches_the_record_to_a_cardless_claimant() -> None:
    engine = make_engine()
    carded = assert_one(
        engine, signal("Kim Doe", emails=("kim@quill.example",), cards=("cn-kim",))
    )
    other = assert_one(
        engine, signal("Lee Poe", phones=("+15550100412",), cards=("cn-lee",))
    )
    cardless = add(engine, "Front Desk", ["desk@quill.example"])
    before = _holdings(engine)

    resolved = assert_one(
        engine,
        signal(
            "Front Desk",
            emails=("kim@quill.example", "desk@quill.example", "extra@quill.example"),
            phones=("+15550100412",),
        ),
    )

    assert resolved not in {carded, other, cardless}
    assert merge_events(engine) == []
    after = _holdings(engine)
    assert {p: after[p] for p in (carded, other, cardless)} == before
    assert after[resolved] == {("email", "extra@quill.example")}
