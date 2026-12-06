"""A merged-away person never comes back through search (behavioral SURF-003).

``PeopleEngine.search`` already dropped FORGOTTEN people at its read choke-point but still
returned MERGED-AWAY (``is_active = 0``) rows, so after the owner merged a wrongly-split
duplicate the ghost kept answering searches by its own address — and every product surface that
resolves a person by name/address (dossier, Ask, ``/v1/query/*``) could reach it again.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from universal_contacts.engine import PeopleEngine
from universal_contacts.schemas.evidence import IdentitySignal
from universal_contacts.schemas.identity import IdentifierType
from universal_contacts.testing.factories import make_identifier, make_identity_signal

pytestmark = pytest.mark.unit

NOW = datetime(2026, 8, 26, 18, 0, tzinfo=UTC)
SURVIVOR_EMAIL = "sally@example.com"
DUPLICATE_EMAIL = "s.jones@example.com"


def _signal(value: str) -> IdentitySignal:
    return make_identity_signal(
        [
            make_identifier(
                value, identifier_type=IdentifierType.email, source="test", observed_at=NOW
            )
        ],
        source="test",
        co_occurrence_context="unit fixture",
        observed_at=NOW,
    )


def test_merged_away_person_is_not_a_search_result(tmp_path: Any) -> None:
    engine = PeopleEngine(db_path=str(tmp_path) + "/people.db")
    engine.initialize()
    [survivor] = engine.assert_identities([_signal(SURVIVOR_EMAIL)])
    [duplicate] = engine.assert_identities([_signal(DUPLICATE_EMAIL)])
    assert survivor != duplicate

    before = {str(p.canonical_id.value) for p in engine.search(DUPLICATE_EMAIL, limit=10)}
    assert str(duplicate.value) in before, "the duplicate was not findable before the merge"

    engine.merge_persons(
        person_id_a=str(survivor.value),
        person_id_b=str(duplicate.value),
        reason="same person, split by two addresses",
        source="owner",
    )

    after = {str(p.canonical_id.value) for p in engine.search(DUPLICATE_EMAIL, limit=10)}
    assert str(duplicate.value) not in after, "the merged-away person still answers search"
    assert after == {str(survivor.value)}, after
    # The soft-deleted row is preserved for provenance — this is suppression, not deletion.
    assert engine.get_person(duplicate) is not None
    assert engine.get_active_person(duplicate) is None


def test_owner_merge_is_appended_to_the_durable_merge_log(tmp_path: Any) -> None:
    """The owner-initiated merge must enter the merge log every downstream store consumes.

    ``merge_log`` is the durable "person A became person B" event stream; identity-merge healing
    walks it (behind a watermark) to repoint relationship evidence, dyad metrics, and resolved
    perception atoms. The resolver's automatic merges and the owner-initiated SPLIT both logged;
    the owner-initiated MERGE did not — so an owner correction left every derived row stranded on
    a canonical that no longer exists, and surfaces that join by identifier disagreed with
    surfaces that join by canonical id.
    """
    engine = PeopleEngine(db_path=str(tmp_path) + "/people.db")
    engine.initialize()
    [survivor] = engine.assert_identities([_signal(SURVIVOR_EMAIL)])
    [duplicate] = engine.assert_identities([_signal(DUPLICATE_EMAIL)])
    assert engine.merges_since(0) == []

    engine.merge_persons(
        person_id_a=str(survivor.value),
        person_id_b=str(duplicate.value),
        reason="same person, split by two addresses",
        source="owner",
    )

    merges = engine.merges_since(0)
    assert len(merges) == 1, merges
    assert merges[0]["merged_from"] == str(duplicate.value)
    assert merges[0]["merged_into"] == str(survivor.value)
    # The watermark walk is monotonic: a consumer that already read this seq sees nothing new.
    assert engine.merges_since(merges[0]["seq"]) == []
