"""Person-forget tombstone (soft-delete) storage + predicate tests (RZI-022).

Covers: tombstone write/clear, the single is_forgotten/forgotten_ids/get_forgotten predicate,
resolve() staying pure, read choke-points (search / get_all_known exclude), identifier
suppression (no resurrection on re-observe), owner fail-closed guard, idempotence, and undo.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from universal_contacts.engine import PeopleEngine
from universal_contacts.errors import (
    NotForgottenError,
    OwnerCannotBeForgottenError,
    PersonNotFoundError,
)
from universal_contacts.schemas.identity import ForgetScope, IdentifierType, RawIdentifier
from universal_contacts.schemas.ids import CanonicalID
from universal_contacts.testing.factories import make_identifier as _make_identifier
from universal_contacts.testing.factories import make_identity_signal as _make_identity_signal

NOW = datetime(2026, 7, 16, 12, 0, 0, tzinfo=UTC)


def _engine() -> PeopleEngine:
    engine = PeopleEngine(db_path=":memory:", now=NOW)
    engine.initialize()
    return engine


def _email(value: str) -> RawIdentifier:
    return _make_identifier(
        value, identifier_type=IdentifierType.email, source="test", observed_at=NOW
    )


def _signal(value: str, *, is_self: bool = False):
    return _make_identity_signal(
        [_email(value)],
        source="test",
        co_occurrence_context="test",
        observed_at=NOW,
        is_self=is_self,
    )


def _make_person(engine: PeopleEngine, value: str) -> CanonicalID:
    return engine.assert_identities([_signal(value)])[0]


@pytest.mark.unit
def test_forget_sets_tombstone_and_predicate() -> None:
    e = _engine()
    cid = _make_person(e, "alice@example.com")
    assert e.is_forgotten(cid) is False

    rec = e.forget_person(cid, reason="owner asked", scope=ForgetScope.whole_person, now=NOW)

    assert rec.canonical_id == cid
    assert rec.scope is ForgetScope.whole_person
    assert e.is_forgotten(cid) is True
    assert cid in e.forgotten_ids()
    forgotten = e.get_forgotten()
    assert [r.canonical_id for r in forgotten] == [cid]


@pytest.mark.unit
def test_forgotten_person_excluded_from_read_surfaces_and_public_resolution() -> None:
    e = _engine()
    cid = _make_person(e, "alice@example.com")
    e.forget_person(cid, reason=None, scope=ForgetScope.whole_person, now=NOW)

    # Read choke-points exclude the forgotten person.
    assert cid not in [p.canonical_id for p in e.get_all_known()]
    assert e.search("alice") == []
    # Public resolution exposes neither the forgotten person nor their id; the
    # tombstone-aware suppression check is is_forgotten_identifier.
    assert e.resolve(_email("alice@example.com")) is None
    assert e.is_forgotten_identifier(_email("alice@example.com")) is True


@pytest.mark.unit
def test_identifier_suppression_prevents_resurrection() -> None:
    e = _engine()
    cid = _make_person(e, "alice@example.com")
    e.forget_person(cid, reason=None, scope=ForgetScope.whole_person, now=NOW)

    # A re-observed known identifier is flagged as belonging to a forgotten person.
    assert e.is_forgotten_identifier(_email("alice@example.com")) is True
    # Re-asserting the same identity does not lift the tombstone (still forgotten).
    e.assert_identities([_signal("alice@example.com")])
    assert e.is_forgotten(cid) is True
    assert cid not in [p.canonical_id for p in e.get_all_known()]


@pytest.mark.unit
def test_owner_cannot_be_forgotten() -> None:
    e = _engine()
    e.assert_identities([_signal("me@example.com", is_self=True)])
    owner = e.get_owner_id()
    assert owner is not None
    with pytest.raises(OwnerCannotBeForgottenError):
        e.forget_person(owner, reason=None, scope=ForgetScope.whole_person, now=NOW)
    # No tombstone was written.
    assert e.is_forgotten(owner) is False


@pytest.mark.unit
def test_forget_unknown_person_raises() -> None:
    e = _engine()
    ghost = CanonicalID(value=__import__("uuid").uuid4())
    with pytest.raises(PersonNotFoundError):
        e.forget_person(ghost, reason=None, scope=ForgetScope.whole_person, now=NOW)


@pytest.mark.unit
def test_forget_is_idempotent() -> None:
    e = _engine()
    cid = _make_person(e, "alice@example.com")
    e.forget_person(cid, reason="one", scope=ForgetScope.whole_person, now=NOW)
    e.forget_person(cid, reason="two", scope=ForgetScope.whole_person, now=NOW)
    assert e.is_forgotten(cid) is True
    assert len(e.get_forgotten()) == 1  # still exactly one tombstone


@pytest.mark.unit
def test_undo_clears_tombstone_and_reincludes() -> None:
    e = _engine()
    cid = _make_person(e, "alice@example.com")
    e.forget_person(cid, reason=None, scope=ForgetScope.whole_person, now=NOW)

    e.unforget_person(cid, now=NOW)

    assert e.is_forgotten(cid) is False
    assert cid in [p.canonical_id for p in e.get_all_known()]
    assert e.get_forgotten() == []


@pytest.mark.unit
def test_undo_on_not_forgotten_raises() -> None:
    e = _engine()
    cid = _make_person(e, "alice@example.com")
    with pytest.raises(NotForgottenError):
        e.unforget_person(cid, now=NOW)
