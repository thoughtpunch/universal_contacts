"""Pair shapes that must not survive scoring or re-scoring.

Two families of false candidates were reproduced with synthetic data and are pinned here:
relatives whose given names merely resemble each other, and a "shared given name in a small
context" where the shared word is not a given name at all (a surname, a role, the
organisation itself). All names are invented; mailboxes use reserved example domains.
"""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

import pytest

from universal_contacts import matching, storage
from universal_contacts.engine import PeopleEngine
from universal_contacts.matching import FrequencyTables, NameObservation, PersonEvidence
from universal_contacts.schemas.evidence import IdentitySignal
from universal_contacts.schemas.identity import IdentifierType as T
from universal_contacts.schemas.identity import IdentityName, RawIdentifier

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)
NOW_S = NOW.isoformat()

SMALL = FrequencyTables(population=5000, domain_people={"quillworks.example": 12})


def person(*names: str, emails: tuple[str, ...] = (), orgs: tuple[str, ...] = ()) -> PersonEvidence:
    return PersonEvidence(names=tuple(NameObservation(n) for n in names), emails=emails, orgs=orgs)


def make_engine() -> PeopleEngine:
    engine = PeopleEngine(db_path=":memory:", now=NOW)
    engine.initialize()
    return engine


def ingest(engine: PeopleEngine, *people: tuple[str, str]) -> list[str]:
    signals = [
        IdentitySignal(
            identifiers=[
                RawIdentifier(identifier_type=T.email, value=email, source="test", observed_at=NOW)
            ],
            co_occurrence_context="survivor test",
            display_name=IdentityName(value=name, source="test", confidence=0.9),
            source="test",
            observed_at=NOW,
        )
        for name, email in people
    ]
    return [str(cid.value) for cid in engine.assert_identities(signals)]


# ── Same surname, given names that only resemble each other ───────────────────

RESEMBLING = [
    ("Carl", "Carol"),
    ("Daniel", "Danielle"),
    ("Eric", "Erica"),
    ("Paul", "Paula"),
    ("Jean", "Joan"),
    ("Lioren", "Lyoren"),
]


@pytest.mark.parametrize(("first", "second"), RESEMBLING)
def test_resembling_given_names_under_a_rare_surname_do_not_reach_review(
    first: str, second: str
) -> None:
    """A rare surname makes two relatives' names rarer, not likelier to be one person: the
    rarity bonus belongs to an agreeing full name, not to given names that differ."""
    table = FrequencyTables(population=5000)
    result = matching.score_pair(
        person(f"{first} Quillabrook"), person(f"{second} Quillabrook"), table
    )
    line = result.line("name")
    surname_typo = matching.score_pair(
        person(f"{first} Quillabrook"), person(f"{first} Quillabrok"), table
    ).line("name")
    assert line is not None and line.level == "typo_one_component"
    assert surname_typo is not None and line.weight < surname_typo.weight
    assert not matching.reaches_review(result)
    # Not even inside a small shared mail domain (the family's own).
    at_home = matching.score_pair(
        person(f"{first} Quillabrook", emails=("a@quillworks.example",)),
        person(f"{second} Quillabrook", emails=("b@quillworks.example",)),
        SMALL,
    )
    assert not matching.reaches_review(at_home)


def test_resembling_given_names_with_independent_evidence_still_reach_review() -> None:
    """The same shape beside a shared account is worth a look: half the rarity bonus stays."""
    table = FrequencyTables(population=5000)
    a = PersonEvidence(
        names=(NameObservation("Lioren Vantrask"),), accounts=(("url", "https://lv.example"),)
    )
    b = PersonEvidence(
        names=(NameObservation("Lyoren Vantrask"),), accounts=(("url", "https://lv.example"),)
    )
    assert matching.reaches_review(matching.score_pair(a, b, table))


def test_surname_typo_with_the_same_given_name_keeps_its_rarity_bonus() -> None:
    table = FrequencyTables(population=5000)
    result = matching.score_pair(person("Zorvan Quillabrook"), person("Zorvan Quillabrok"), table)
    line = result.line("name")
    assert line is not None and line.level == "typo_one_component"
    assert line.weight > matching.DEFAULT_MODEL.levels["name.typo_one_component"].weight


def test_common_surname_counts_against_resembling_given_names_in_full() -> None:
    table = FrequencyTables.from_evidence([person("Carl Smith") for _ in range(40)])
    base = matching.DEFAULT_MODEL.levels["name.typo_one_component"].weight
    common = matching.score_pair(person("Carl Smith"), person("Carol Smith"), table).line("name")
    rare = matching.score_pair(person("Carl Quillabrook"), person("Carol Quillabrook"), table).line(
        "name"
    )
    assert common is not None and rare is not None
    assert common.weight < base < rare.weight


def test_relatives_with_resembling_names_are_not_queued_and_not_kept_by_rescore() -> None:
    engine = make_engine()
    carl, carol = ingest(
        engine,
        ("Carl Quillabrook", "carl@example.com"),
        ("Carol Quillabrook", "carol@example.org"),
    )
    assert engine.get_pending_candidates() == []
    # What an older scorer queued is retired by a re-score.
    conn = engine._conn_or_raise()
    with conn:
        assert storage.insert_merge_candidate(
            conn,
            str(uuid4()),
            carl,
            carol,
            0.71,
            {"source": "deterministic_name_collision", "match_type": "phonetic"},
            NOW_S,
        )
    engine.rescore_merge_candidates(apply=True)
    assert engine.get_pending_candidates() == []


# ── A shared word that is not a given name earns no small-context weight ──────

NOT_A_GIVEN_NAME = [
    # An honorific on a single word marks a surname: two relatives at the family domain.
    (
        person("Mr Quillabrook", emails=("a@quillworks.example",)),
        person("Mrs Quillabrook", emails=("b@quillworks.example",)),
    ),
    (
        person("Dr. Quillabrook", emails=("a@quillworks.example",)),
        person("Quillabrook Vantrask", emails=("b@quillworks.example",)),
    ),
    # A household, not a person.
    (
        person("Quillabrook", emails=("a@quillworks.example",)),
        person("Quillabrook Family", emails=("b@quillworks.example",)),
    ),
    # The organisation's own name, taken from its domain or stated as the employer.
    (
        person("Quillworks", emails=("a@quillworks.example",)),
        person("Quillworks Billing", emails=("b@quillworks.example",)),
    ),
    (
        person("Brannoch", emails=("a@quillworks.example",), orgs=("Brannoch",)),
        person("Brannoch Accounts", emails=("b@quillworks.example",)),
    ),
    (
        person("Quillworks", emails=("a@quillworks.example",)),
        person("Quillworks Vantrask", emails=("b@quillworks.example",)),
    ),
    (
        person("Elowen", emails=("a@quillworks.example",), orgs=("Elowen Partners",)),
        person("Elowen Vantrask", emails=("b@quillworks.example",)),
    ),
    # Role mailboxes.
    (
        person("Support", emails=("a@quillworks.example",)),
        person("Support Team", emails=("b@quillworks.example",)),
    ),
    (
        person("Zorvan", emails=("a@quillworks.example",)),
        person("Zorvan Support", emails=("b@quillworks.example",)),
    ),
]


@pytest.mark.parametrize(("a", "b"), NOT_A_GIVEN_NAME)
def test_shared_non_given_word_in_a_small_context_does_not_reach_review(
    a: PersonEvidence, b: PersonEvidence
) -> None:
    forward, backward = matching.score_pair(a, b, SMALL), matching.score_pair(b, a, SMALL)
    assert forward == backward
    line = forward.line("name")
    assert line is not None and line.level != "given_only_small_context"
    assert line.weight <= 0
    assert not matching.reaches_review(forward)


def test_word_the_store_knows_as_a_surname_is_not_a_given_name_in_context() -> None:
    relatives = [person(f"{given} Quillabrook") for given in ("Maren", "Tobin", "Liora")]
    a = person("Quillabrook", emails=("a@quillworks.example",))
    b = person("Quillabrook", emails=("b@quillworks.example",))
    table = FrequencyTables.from_evidence([*relatives, a, b])
    result = matching.score_pair(a, b, table)
    assert result.line("name").level == "given_only"  # type: ignore[union-attr]
    assert not matching.reaches_review(result)


def test_real_given_name_in_a_small_context_still_reaches_review() -> None:
    a = person("Zorvan", emails=("a@quillworks.example",))
    b = person("Zorvan Quillabrook", emails=("b@quillworks.example",))
    result = matching.score_pair(a, b, SMALL)
    assert result.line("name").level == "given_only_small_context"  # type: ignore[union-attr]
    assert matching.reaches_review(result)


def test_household_and_role_names_at_one_small_domain_are_not_queued() -> None:
    engine = make_engine()
    ingest(
        engine,
        ("Mr Quillabrook", "h1@quillabrook.example"),
        ("Mrs Quillabrook", "h2@quillabrook.example"),
        ("Quillworks", "office@quillworks.example"),
        ("Quillworks Billing", "accounts@quillworks.example"),
        ("Support", "s1@elowen.example"),
        ("Support Team", "s2@elowen.example"),
    )
    assert engine.get_pending_candidates() == []
