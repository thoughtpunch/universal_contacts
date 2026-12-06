"""The probabilistic scorer on its own: arithmetic, symmetry, and every comparison level.

All names are invented; mailboxes use reserved example domains.
"""

from __future__ import annotations

import dataclasses
import itertools
import math

import pytest

from universal_contacts import matching
from universal_contacts.matching import (
    DEFAULT_MODEL,
    CityObservation,
    FrequencyTables,
    Level,
    MatchModel,
    NameObservation,
    PersonEvidence,
    compare_names,
    names_contradict,
    parse_name,
    posterior_from_weights,
    score_pair,
)
from universal_contacts.name_frequency import given_name_frequency, surname_frequency
from universal_contacts.schemas.errors import ConfigError

pytestmark = pytest.mark.unit

PUBLIC = frozenset({"mail.example"})


def person(
    *names: str | NameObservation,
    emails: tuple[str, ...] = (),
    phones: tuple[str, ...] = (),
    orgs: tuple[str, ...] = (),
    accounts: tuple[tuple[str, str], ...] = (),
    cities: tuple[CityObservation, ...] = (),
) -> PersonEvidence:
    return PersonEvidence(
        names=tuple(n if isinstance(n, NameObservation) else NameObservation(n) for n in names),
        emails=emails,
        phones=phones,
        orgs=orgs,
        accounts=accounts,
        cities=cities,
    )


def tables(*records: PersonEvidence, pseudo_count: float = 1000.0) -> FrequencyTables:
    return FrequencyTables.from_evidence(records, PUBLIC, pseudo_count)


def weights(result: matching.MatchResult) -> dict[str, float]:
    return {line.family: line.weight for line in result.evidence}


def levels(result: matching.MatchResult) -> dict[str, str]:
    return {line.family: line.level for line in result.evidence}


# ── The worked example from research.md ───────────────────────────────────────

# A store of 10,000 people where the given name and the surname are each on 102 records
# (100 beyond the pair itself), so the full name's frequency is exactly the reference 1e-4
# and the tabled weights apply unadjusted. A 12-person mail domain is the small context.
WORKED = FrequencyTables(
    population=10000,
    pseudo_count=0.0,
    given_counts={"lioren": 102},
    surname_counts={"quillmere": 102},
    domain_people={"quillworks.example": 12},
)


def test_worked_example_arithmetic() -> None:
    name_only = score_pair(person("Lioren Quillmere"), person("Lioren Quillmere"), WORKED)
    with_domain = score_pair(
        person("Lioren Quillmere", emails=("lq@quillworks.example",)),
        person("Lioren Quillmere", emails=("lioren@quillworks.example",)),
        WORKED,
    )
    with_city = score_pair(
        person(
            "Lioren Quillmere",
            emails=("lq@quillworks.example",),
            cities=(CityObservation("Port Elow"),),
        ),
        person(
            "Lioren Quillmere",
            emails=("lioren@quillworks.example",),
            cities=(CityObservation("Port Elow"),),
        ),
        WORKED,
    )
    with_phone_conflict = score_pair(
        person(
            "Lioren Quillmere",
            emails=("lq@quillworks.example",),
            phones=("+15550100",),
            cities=(CityObservation("Port Elow"),),
        ),
        person(
            "Lioren Quillmere",
            emails=("lioren@quillworks.example",),
            phones=("+15550101",),
            cities=(CityObservation("Port Elow"),),
        ),
        WORKED,
    )

    assert round(name_only.posterior, 3) == 0.180
    assert round(with_domain.posterior, 3) == 0.569
    assert round(with_city.posterior, 3) == 0.828
    assert round(with_phone_conflict.posterior, 3) == 0.773
    # Each further agreement raised confidence; the disagreement lowered it.
    assert name_only.posterior < with_domain.posterior < with_city.posterior
    assert with_phone_conflict.posterior < with_city.posterior


def test_posterior_is_prior_plus_sum_of_weights() -> None:
    result = score_pair(
        person("Lioren Quillmere", emails=("lq@quillworks.example",)),
        person("Lioren Quillmere", emails=("lioren@quillworks.example",)),
        WORKED,
    )
    total = sum(line.weight for line in result.evidence)
    assert result.posterior == pytest.approx(posterior_from_weights(DEFAULT_MODEL.prior, [total]))
    assert result.log_odds == pytest.approx(math.log2(0.0001 / 0.9999) + total)
    assert weights(result)["name"] == pytest.approx(math.log2(0.22 / 0.0001))
    assert weights(result)["email"] == pytest.approx(math.log2(0.12 / 0.02))
    assert posterior_from_weights(0.0001, []) == pytest.approx(0.0001)


def test_level_weight_is_log2_m_over_u() -> None:
    assert Level(0.3, 0.01).weight == pytest.approx(math.log2(30))


# ── Determinism, symmetry, monotonicity ───────────────────────────────────────

SAMPLES = [
    person("Lioren Quillmere", emails=("lq@quillworks.example",), phones=("+15550100",)),
    person("Lio Quillmere", emails=("lio@quillworks.example",), phones=("+15550101",)),
    person("Lioren", emails=("lioren@quillworks.example",)),
    person("Uncle Lioren Quillmere"),
    person("Dr. Lioren Quillmere", orgs=("Quillworks",)),
    person("Maren Quillmere", accounts=(("slack_uid", "U1"),)),
    person("liorenquillmere", "Lioren Q", emails=("liorenquillmere@mail.example",)),
    person("Robert Vantrask", "Bob Vantrask", cities=(CityObservation("Port Elow", "phone"),)),
    person(),
]


def test_scoring_is_deterministic_and_symmetric() -> None:
    table = tables(*SAMPLES)
    for a, b in itertools.product(SAMPLES, repeat=2):
        forward, again, backward = (
            score_pair(a, b, table),
            score_pair(a, b, table),
            score_pair(b, a, table),
        )
        assert forward == again
        # The whole result — posterior, every line's level, weight and wording, the flags.
        assert forward == backward
        assert 0.0 < forward.posterior < 1.0


def test_tied_name_comparisons_explain_themselves_the_same_way_in_both_directions() -> None:
    """Two name pairs tie on weight and level; one involves a mailbox-derived name.

    Which of the tied pairs is reported must not depend on argument order, or the
    ``mailbox_derived_name`` flag flips when the two records are swapped.
    """
    one = person(
        NameObservation("Alice Vantrask", "email_local_part", "mailbox"),
        NameObservation("Zereli Quillmere", "contacts"),
    )
    other = person("Vantrask, Alice", "Quillmere, Zereli")
    table = FrequencyTables()
    forward, backward = score_pair(one, other, table), score_pair(other, one, table)
    assert forward == backward
    # The tie goes to the independently observed name, whichever side it is on.
    assert "mailbox_derived_name" not in forward.flags
    shuffled = dataclasses.replace(one, names=tuple(reversed(one.names)))
    assert score_pair(shuffled, other, table) == forward


def test_adding_agreement_never_lowers_and_disagreement_never_raises() -> None:
    table = tables()
    base_a, base_b = person("Zorvan Quillabrook"), person("Zorvan Quillabrook")
    base = score_pair(base_a, base_b, table).posterior

    def both(**extra: object) -> float:
        return score_pair(
            dataclasses.replace(base_a, **extra), dataclasses.replace(base_b, **extra), table
        ).posterior

    assert both(phones=("+15550100",)) > base
    assert both(accounts=(("slack_uid", "U1"),)) > base
    assert both(orgs=("Quillworks",)) > base
    assert both(cities=(CityObservation("Port Elow"),)) > base
    conflict = score_pair(
        dataclasses.replace(base_a, phones=("+15550100",)),
        dataclasses.replace(base_b, phones=("+15550101",)),
        table,
    ).posterior
    assert conflict < base


def test_exact_mailbox_never_scores_below_two_mailboxes_at_one_small_domain() -> None:
    """Review #21: stronger agreement must not lower the posterior.

    A full name and a bare given name at two mailboxes of one 12-person domain scored 0.569;
    making the second mailbox the SAME mailbox dropped the pair to 0.010, because the exact
    mailbox level threw away the small context that gave the given name its weight.
    """
    table = FrequencyTables(population=5000, domain_people={"quillworks.example": 12})
    full = person("Liora Quillmere", emails=("liora@quillworks.example",))
    two_mailboxes = score_pair(full, person("Liora", emails=("lq@quillworks.example",)), table)
    same_mailbox = score_pair(full, person("Liora", emails=("liora@quillworks.example",)), table)

    assert round(two_mailboxes.posterior, 3) == 0.569
    assert levels(two_mailboxes)["email"] == "same_small_domain"
    assert levels(same_mailbox)["email"] == "exact_mailbox"
    # The shared small context is still there when the mailbox itself is shared.
    assert levels(same_mailbox)["name"] == levels(two_mailboxes)["name"]
    assert weights(same_mailbox)["name"] == weights(two_mailboxes)["name"]
    assert same_mailbox.posterior > two_mailboxes.posterior


@pytest.mark.parametrize(
    "domain", ["quillworks.example", "bigco.example", "mail.example", "unseen.example"]
)
@pytest.mark.parametrize(
    ("name_a", "name_b"),
    [
        ("Liora Quillmere", "Liora"),
        ("Liora Quillmere", "Liora Quillmere"),
        ("Liora", "Liora"),
        ("Liora Quillmere", "Lia Quillmere"),
        ("Liora Quillmere", "Maren Quillmere"),
        ("Liora Quillmere", "Maren Vantrask"),
        ("Liora Quillmere", "liora@quillworks.example"),
    ],
)
def test_email_agreement_ladder_is_monotonic(domain: str, name_a: str, name_b: str) -> None:
    """Different domains < no mailbox < one shared domain < the same mailbox, for any names."""
    table = FrequencyTables(
        population=5000,
        domain_people={"quillworks.example": 12, "bigco.example": 900, "mail.example": 3000},
        public_domains=PUBLIC,
    )

    def score(emails_a: tuple[str, ...], emails_b: tuple[str, ...]) -> float:
        pair = person(name_a, emails=emails_a), person(name_b, emails=emails_b)
        return score_pair(*pair, table).posterior

    ladder = [
        score((f"a@{domain}",), ("b@elsewhere.example",)),
        score((), ()),
        score((f"a@{domain}",), (f"b@{domain}",)),
        score((f"a@{domain}",), (f"a@{domain}",)),
    ]
    assert ladder == sorted(ladder)
    assert ladder[-1] > ladder[1]


def test_missing_evidence_is_zero_not_negative() -> None:
    result = score_pair(person("Zorvan Quillabrook", phones=("+15550100",)), person(), tables())
    assert all(weight == 0.0 for weight in weights(result).values())
    assert result.posterior == pytest.approx(0.0001)
    assert levels(result)["name"] == "unavailable"


# ── Name levels ───────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("a", "b", "level"),
    [
        ("Zorvan Quillabrook", "Zorvan Quillabrook", "exact_full_name"),
        ("José Quillabrook", "Jose Quillabrook", "exact_full_name"),
        ("Robert Vantrask", "Bob Vantrask", "nickname_exact_surname"),
        ("Bob Vantrask", "Robert Vantrask", "nickname_exact_surname"),
        ("Lioren Vantrask", "Lyoren Vantrask", "typo_one_component"),
        ("Zorvan Quillabrook", "Zorvan Quillabrok", "typo_one_component"),
        ("Zorvan Quillabrook", "Maren Quillabrook", "surname_agree_given_conflict"),
        ("Tim Vantrask", "Tom Vantrask", "surname_agree_given_conflict"),
        ("Zorvan Quillabrook", "Maren Vantrask", "incompatible"),
        ("Zorvan Quillabrook", "Zorvan Vantrask", "incompatible"),
        ("Zorvan Quillabrook", "Z Quillabrook", "initial_and_surname"),
        ("Zorvan Quillabrook", "M Quillabrook", "surname_agree_given_conflict"),
        ("Zorvan Quillabrook", "Zorvan Q", "partial_not_comparable"),
        ("Zorvan Quillabrook", "Maren Q", "incompatible"),
        ("Zorvan Quillabrook", "Zorvan V", "incompatible"),
        ("Zorvan", "Zorvan", "given_only"),
        ("Zorvan", "Maren", "incompatible"),
        ("Robert", "Bob", "partial_not_comparable"),
        ("Zorvan", "Zorvan Quillabrook", "given_only"),
        ("Quillabrook", "Zorvan Quillabrook", "partial_not_comparable"),
        ("Bob", "Robert Vantrask", "partial_not_comparable"),
        ("Maren", "Zorvan Quillabrook", "incompatible"),
    ],
)
def test_name_comparison_levels(a: str, b: str, level: str) -> None:
    parsed_a, parsed_b = parse_name(a), parse_name(b)
    assert parsed_a is not None and parsed_b is not None
    assert compare_names(parsed_a, parsed_b) == (level, False)
    assert compare_names(parsed_b, parsed_a) == (level, False)


def test_squashed_name_is_the_same_name_flagged_mailbox_derived() -> None:
    squashed, spaced = parse_name("electratalbot"), parse_name("Electra Talbot")
    assert squashed is not None and spaced is not None
    assert compare_names(squashed, spaced) == ("exact_full_name", True)
    result = score_pair(person("electratalbot"), person("Electra Talbot"), tables())
    assert levels(result)["name"] == "exact_full_name"
    assert "mailbox_derived_name" in result.flags
    assert matching.reaches_review(result)


@pytest.mark.parametrize(
    "value", ["", "   ", "alice@example.com", "+1 555 0100", "U0ABC123XYZ", "Mom", "12345"]
)
def test_values_that_are_not_human_names_carry_no_name_evidence(value: str) -> None:
    assert parse_name(value) is None


def test_parse_name_keeps_titles_as_fields() -> None:
    assert parse_name("Uncle Nick Quillabrook") == matching.ParsedName(
        "nick", "quillabrook", "uncle", "", False
    )
    assert parse_name("Dr. Zorvan Quillabrook Jr.") == matching.ParsedName(
        "zorvan", "quillabrook", "", "jr", True
    )
    # A title and one token: role unknown, compared as a single-word name.
    assert parse_name("Dr. Quillabrook") == matching.ParsedName("quillabrook", "", "", "", True)
    assert parse_name("Dr.") is None


def test_nickname_level_is_symmetric_and_weaker_than_exact() -> None:
    table = tables()
    exact = score_pair(person("Robert Vantrask"), person("Robert Vantrask"), table)
    forward = score_pair(person("Robert Vantrask"), person("Bob Vantrask"), table)
    backward = score_pair(person("Bob Vantrask"), person("Robert Vantrask"), table)
    assert forward.posterior == backward.posterior
    assert 0 < weights(forward)["name"] < weights(exact)["name"]
    assert matching.nickname_related("bob", "robert") and matching.nickname_related("robert", "bob")
    assert not matching.nickname_related("zorvan", "maren")


def test_same_surname_different_given_is_negative_and_never_reviewed() -> None:
    result = score_pair(
        person("Zorvan Quillabrook", emails=("z@quillworks.example",)),
        person("Maren Quillabrook", emails=("m@quillworks.example",)),
        tables(),
    )
    assert weights(result)["name"] < 0
    assert not matching.reaches_review(result)


def test_given_name_only_is_zero_without_a_shared_small_context() -> None:
    alone = score_pair(person("Zorvan"), person("Zorvan Quillabrook"), tables())
    assert weights(alone)["name"] == 0.0 and levels(alone)["name"] == "given_only"
    assert alone.posterior == pytest.approx(0.0001)

    public = score_pair(
        person("Zorvan", emails=("z1@mail.example",)),
        person("Zorvan Quillabrook", emails=("z2@mail.example",)),
        tables(),
    )
    assert weights(public)["name"] == 0.0


def test_given_name_in_small_context_weighs_by_frequency_and_context_size() -> None:
    def score(given: str, people_at_domain: int) -> matching.MatchResult:
        table = FrequencyTables(
            population=5000,
            given_counts={"john": 150},
            domain_people={"quillworks.example": people_at_domain},
        )
        return score_pair(
            person(given, emails=("a@quillworks.example",)),
            person(f"{given} Quillabrook", emails=("b@quillworks.example",)),
            table,
        )

    rare_small, rare_larger = score("Zorvan", 12), score("Zorvan", 45)
    common_small, common_larger = score("John", 12), score("John", 45)
    large_company = score("Zorvan", 400)

    assert levels(rare_small)["name"] == "given_only_small_context"
    assert matching.reaches_review(rare_small)
    # A bigger context and a commoner given name both weaken the same agreement.
    assert weights(rare_small)["name"] >= weights(rare_larger)["name"]
    assert weights(common_larger)["name"] < weights(common_small)["name"]
    assert weights(common_small)["name"] < weights(rare_small)["name"]
    assert not matching.reaches_review(common_small)
    # Past the small-context limit a given name alone counts for nothing again.
    assert levels(large_company)["name"] == "given_only"
    assert levels(large_company)["email"] == "same_large_domain"
    assert not matching.reaches_review(large_company)
    # Never worth more than an exact full name at reference frequency.
    assert weights(rare_small)["name"] <= DEFAULT_MODEL.levels["name.exact_full_name"].weight


def test_full_name_in_small_context_is_never_worth_less_than_its_given_name() -> None:
    table = FrequencyTables(population=5000, domain_people={"quillworks.example": 12})
    full = score_pair(
        person("John Smith", emails=("a@quillworks.example",)),
        person("John Smith", emails=("b@quillworks.example",)),
        table,
    )
    given = score_pair(
        person("John", emails=("a@quillworks.example",)),
        person("John Smith", emails=("b@quillworks.example",)),
        table,
    )
    assert weights(full)["name"] >= weights(given)["name"]


def test_term_frequency_ranks_exact_full_names_by_rarity() -> None:
    table = tables()
    rare = score_pair(person("Zorvan Quillabrook"), person("Zorvan Quillabrook"), table)
    common = score_pair(person("John Smith"), person("John Smith"), table)
    assert rare.posterior > common.posterior
    assert rare.posterior >= matching.REVIEW_THRESHOLD > common.posterior

    # The same rare name carried by many local records reads as common in THIS store.
    crowd = [person("Zorvan Quillabrook") for _ in range(40)]
    crowded = score_pair(crowd[0], crowd[1], tables(*crowd))
    assert crowded.posterior < rare.posterior
    assert "full name on 40 of 40 people" in crowded.line("name").why  # type: ignore[union-attr]


def test_every_exact_full_name_pair_reaches_review_ranked_by_rarity() -> None:
    """Owner decision: an exact full-name pair is always worth a look. A very common name
    ranks low — its posterior stays far below the threshold — but it is not dropped."""
    table = tables()
    rare = score_pair(person("Zorvan Quillabrook"), person("Zorvan Quillabrook"), table)
    common = score_pair(person("John Smith"), person("John Smith"), table)
    squashed = score_pair(person("johnsmith"), person("John Smith"), table)
    reordered = score_pair(person("Smith, John"), person("Dr. John Smith"), table)

    assert common.posterior < matching.REVIEW_THRESHOLD < rare.posterior
    for result in (rare, common, squashed, reordered):
        assert matching.EXACT_FULL_NAME_FLAG in result.flags
        assert matching.reaches_review(result)
    # The exemption is for the exact name only. Everything weaker still needs the threshold.
    for a, b in [
        ("John Smith", "Jack Smith"),  # nickname
        ("John Smith", "Jon Smyth"),  # sounds alike
        ("John Smith", "Mary Smith"),  # relatives
        ("John", "John Smith"),  # given name only
        ("John", "John"),
        ("Tim Smith", "Tom Smith"),  # phonetic resemblance
        ("John Smith", "John Smith Jr."),  # a generational title: two records
        ("Uncle John Smith", "John Smith"),
    ]:
        result = score_pair(person(a), person(b), table)
        assert matching.EXACT_FULL_NAME_FLAG not in result.flags, (a, b)
        assert not matching.reaches_review(result), (a, b)


def test_exact_full_name_is_flagged_whichever_name_pair_scores_best() -> None:
    """One record's exact namesake variant must be seen even when another of its names
    produces the heavier line (a given name inside a small shared context)."""
    table = FrequencyTables(population=5000, domain_people={"quillworks.example": 12})
    a = person("John Smith", "Zorvan", emails=("a@quillworks.example",))
    b = person("John Smith", "Zorvan Quillabrook", emails=("b@quillworks.example",))
    forward, backward = score_pair(a, b, table), score_pair(b, a, table)
    assert forward == backward
    assert matching.EXACT_FULL_NAME_FLAG in forward.flags


def test_name_frequency_helpers_fall_back_for_unknown_names() -> None:
    assert given_name_frequency("john") > given_name_frequency("zorvan") > 0
    assert surname_frequency("smith") > surname_frequency("quillabrook") > 0


# ── Titles ────────────────────────────────────────────────────────────────────


def test_kinship_title_on_one_side_is_evidence_of_distinct_records() -> None:
    table = tables()
    plain = score_pair(person("Nick Quillabrook"), person("Nick Quillabrook"), table)
    uncle = score_pair(person("Uncle Nick Quillabrook"), person("Nick Quillabrook"), table)
    junior = score_pair(person("Nick Quillabrook Jr."), person("Nick Quillabrook"), table)
    doctor = score_pair(person("Dr. Nick Quillabrook"), person("Nick Quillabrook"), table)

    assert levels(uncle)["title"] == levels(junior)["title"] == "kinship_or_generation_mismatch"
    assert weights(uncle)["title"] < -7
    assert not matching.reaches_review(uncle) and not matching.reaches_review(junior)
    assert levels(doctor)["title"] == "honorific_one_side"
    assert weights(junior)["title"] < weights(doctor)["title"] < 0
    assert doctor.posterior < plain.posterior
    assert "title" not in levels(plain)
    # The same title on both sides is no evidence either way.
    both = score_pair(person("Uncle Nick Quillabrook"), person("Uncle Nick Quillabrook"), table)
    assert "title" not in levels(both)


def test_names_contradict_only_on_comparable_contradictions() -> None:
    assert names_contradict("Zorvan Quillabrook", "Maren Vantrask")
    assert names_contradict("Zorvan Quillabrook", "Maren Quillabrook")
    assert names_contradict("Uncle Nick Quillabrook", "Nick Quillabrook")
    assert not names_contradict("Zorvan Quillabrook", "Zorvan Quillabrook")
    assert not names_contradict("Zorvan", "Zorvan Quillabrook")
    assert not names_contradict("Dr. Nick Quillabrook", "Nick Quillabrook")
    assert not names_contradict("alice@example.com", "Maren Vantrask")
    assert not names_contradict("Maren Vantrask", "")


# ── Email / employer, phone, account, city ────────────────────────────────────


def test_email_family_takes_exactly_one_level() -> None:
    table = FrequencyTables(
        population=5000,
        domain_people={"quillworks.example": 12, "bigco.example": 900},
        public_domains=PUBLIC,
    )

    def email_level(a: PersonEvidence, b: PersonEvidence) -> str:
        return levels(score_pair(a, b, table))["email"]

    assert (
        email_level(
            person(emails=("z@quillworks.example",), orgs=("Quillworks",)),
            person(emails=("Z@quillworks.example",), orgs=("Quillworks",)),
        )
        == "exact_mailbox"
    )
    assert (
        email_level(
            person(emails=("a@quillworks.example",), orgs=("Quillworks",)),
            person(emails=("b@quillworks.example",), orgs=("Quillworks",)),
        )
        == "same_small_domain"
    )
    assert (
        email_level(person(emails=("a@bigco.example",)), person(emails=("b@bigco.example",)))
        == "same_large_domain"
    )
    assert (
        email_level(
            person(emails=("a@mail.example",), orgs=("Quill  Works",)),
            person(orgs=("quill works",)),
        )
        == "same_employer"
    )
    assert (
        email_level(person(emails=("a@quillworks.example",)), person(orgs=("Other Co",)))
        == "conflict"
    )
    # Two public mailboxes say nothing about an employer, for or against.
    assert (
        email_level(person(emails=("a@mail.example",)), person(emails=("b@mail.example",)))
        == "not_comparable"
    )
    assert email_level(person(emails=("no-at-sign",)), person()) == "not_comparable"
    assert table.people_at("unknown.example") == 2


def test_phone_and_whatsapp_of_one_number_count_once() -> None:
    table = tables()
    phone_only = score_pair(person(phones=("+15550100",)), person(phones=("+15550100",)), table)
    phone_and_whatsapp = score_pair(
        person(phones=("+15550100", "15550100@s.whatsapp.net")),
        person(phones=("15550100@s.whatsapp.net",)),
        table,
    )
    assert phone_only.posterior == phone_and_whatsapp.posterior
    assert levels(phone_and_whatsapp)["phone"] == "same_number"
    conflict = score_pair(person(phones=("+15550100",)), person(phones=("+15550101",)), table)
    assert weights(conflict)["phone"] < 0


def test_account_handles_compare_inside_their_namespace() -> None:
    table = tables()
    same = score_pair(
        person(accounts=(("slack_uid", "U1"),)), person(accounts=(("slack_uid", "u1 "),)), table
    )
    different = score_pair(
        person(accounts=(("slack_uid", "U1"),)), person(accounts=(("slack_uid", "U2"),)), table
    )
    elsewhere = score_pair(
        person(accounts=(("slack_uid", "U1"),)), person(accounts=(("github_handle", "U1"),)), table
    )
    assert levels(same)["account"] == "same_handle" and weights(same)["account"] > 0
    assert levels(different)["account"] == "conflict" and weights(different)["account"] < 0
    assert levels(elsewhere)["account"] == "not_comparable"


def test_city_from_a_phone_number_adds_nothing_once_the_phone_is_counted() -> None:
    table = tables()
    area_code = (CityObservation("Port Elow", "phone"),)

    with_phone = score_pair(
        person(phones=("+15550100",), cities=area_code),
        person(phones=("+15550100",), cities=area_code),
        table,
    )
    assert weights(with_phone)["city"] == 0.0
    assert with_phone.line("city").suppressed  # type: ignore[union-attr]
    assert "correlated_evidence_counted_once" in with_phone.flags

    # Without a shared phone the area-code city is the only geography there is.
    without_phone = score_pair(person(cities=area_code), person(cities=area_code), table)
    assert weights(without_phone)["city"] > 0

    independent = (CityObservation("Port Elow"),)
    seen = score_pair(
        person(phones=("+15550100",), cities=independent),
        person(phones=("+15550100",), cities=independent),
        table,
    )
    assert weights(seen)["city"] > 0
    differ = score_pair(
        person(cities=independent), person(cities=(CityObservation("Vantry"),)), table
    )
    assert levels(differ)["city"] == "conflict" and weights(differ)["city"] < 0
    one_sided = score_pair(person(cities=independent), person(cities=area_code[:0]), table)
    assert levels(one_sided)["city"] == "not_comparable"


# ── Correlated evidence ───────────────────────────────────────────────────────


def test_name_parsed_from_the_shared_mailbox_adds_nothing_beyond_the_mailbox() -> None:
    """Review #20: one mailbox seen twice is one piece of evidence, however rare the name in it.

    Contract change: the derived name used to add "the remainder" of its full-name weight,
    which lifted a 0.010 pair to 0.957 on nothing but the mailbox restated.
    """
    table = tables()
    mailbox = ("zorvan.quillabrook@quillworks.example",)
    derived = NameObservation("Zorvan Quillabrook", "email_local_part", "mailbox", mailbox)

    same_mailbox = score_pair(person(emails=mailbox), person(emails=mailbox), table)
    derived_both = score_pair(
        person(derived, emails=mailbox), person(derived, emails=mailbox), table
    )
    derived_one = score_pair(
        person(derived, emails=mailbox), person("Zorvan Quillabrook", emails=mailbox), table
    )
    independent = score_pair(
        person("Zorvan Quillabrook", emails=mailbox),
        person("Zorvan Quillabrook", emails=mailbox),
        table,
    )

    for restated in (derived_both, derived_one):
        name_line = restated.line("name")
        assert name_line is not None and name_line.suppressed
        assert name_line.level == "exact_full_name" and name_line.weight == 0.0
        assert restated.posterior == same_mailbox.posterior
        assert set(restated.flags) == {"mailbox_derived_name", "correlated_evidence_counted_once"}
    assert not matching.reaches_review(derived_both)
    # Two sources that each wrote the name down are independent of the mailbox.
    assert independent.posterior > same_mailbox.posterior
    assert not independent.line("name").suppressed  # type: ignore[union-attr]


def test_derived_name_counts_when_its_origin_is_not_the_shared_evidence() -> None:
    table = tables()
    shared = "shared.inbox@quillworks.example"
    own_a, own_b = "zorvan.quillabrook@one.example", "zorvanquillabrook@two.example"

    def derived(origin: str) -> NameObservation:
        return NameObservation("Zorvan Quillabrook", "email_local_part", "mailbox", (origin,))

    # Each name was parsed from a mailbox the other record does not hold: two observations.
    result = score_pair(
        person(derived(own_a), emails=(shared, own_a)),
        person(derived(own_b), emails=(shared, own_b)),
        table,
    )
    name_line = result.line("name")
    assert name_line is not None and not name_line.suppressed and name_line.weight > 0
    assert "correlated_evidence_counted_once" not in result.flags

    # Origin not recorded: with a shared mailbox the name cannot be shown to be independent.
    unknown = NameObservation("Zorvan Quillabrook", "email_local_part", "mailbox")
    cautious = score_pair(
        person(unknown, emails=(shared, own_a)), person(unknown, emails=(shared, own_b)), table
    )
    assert cautious.line("name").weight == 0.0  # type: ignore[union-attr]
    assert cautious.line("name").suppressed  # type: ignore[union-attr]


def test_name_looked_up_from_the_shared_phone_adds_nothing_beyond_the_phone() -> None:
    table = tables()
    looked_up = NameObservation("Zorvan Quillabrook", "caller_id", "phone", ("+15550100",))
    phone_only = score_pair(person(phones=("+15550100",)), person(phones=("+15550100",)), table)
    with_names = score_pair(
        person(looked_up, phones=("+15550100",)),
        person(looked_up, phones=("15550100@s.whatsapp.net",)),
        table,
    )
    assert with_names.posterior == phone_only.posterior
    assert with_names.line("name").suppressed  # type: ignore[union-attr]
    assert "mailbox_derived_name" not in with_names.flags
    # Looked up from two different numbers, the same rare name is two observations.
    other = NameObservation("Zorvan Quillabrook", "caller_id", "phone", ("+15550101",))
    apart = score_pair(
        person(looked_up, phones=("+15550100",)), person(other, phones=("+15550101",)), table
    )
    assert apart.line("name").weight > 0  # type: ignore[union-attr]
    assert not apart.line("name").suppressed  # type: ignore[union-attr]


def test_mailbox_derived_name_is_not_discounted_by_a_merely_shared_domain() -> None:
    table = FrequencyTables(population=5000, domain_people={"quillworks.example": 12})
    derived = NameObservation("zorvan", "email_local_part", "mailbox")
    result = score_pair(
        person(derived, emails=("zorvan@quillworks.example",)),
        person("Zorvan Quillabrook", emails=("zq@quillworks.example",)),
        table,
    )
    name_line = result.line("name")
    assert name_line is not None and not name_line.suppressed
    assert name_line.level == "given_only_small_context"
    assert result.flags == ("mailbox_derived_name",)


def test_derived_name_never_counts_as_a_contradiction() -> None:
    table = tables()
    derived = NameObservation("Maren Vantrask", "email_local_part", "mailbox")
    result = score_pair(person(derived), person("Zorvan Quillabrook"), table)
    assert levels(result)["name"] == "derived_not_comparable"
    assert weights(result)["name"] == 0.0

    from_phone = NameObservation("Zorvan Quillabrook", "caller_id", "phone")
    no_phone_counted = score_pair(person(from_phone), person("Zorvan Quillabrook"), table)
    assert not no_phone_counted.line("name").suppressed  # type: ignore[union-attr]
    assert "mailbox_derived_name" not in no_phone_counted.flags


def test_best_name_pair_is_chosen_across_all_names() -> None:
    table = tables()
    result = score_pair(
        person("Maren Vantrask", "Zorvan Quillabrook"), person("Zorvan Quillabrook"), table
    )
    assert levels(result)["name"] == "exact_full_name"


# ── Model validation and serialisation ────────────────────────────────────────


@pytest.mark.parametrize(
    "overrides",
    [
        {"prior": 0.0},
        {"prior": 1.0},
        {"levels": {**DEFAULT_MODEL.levels, "name.incompatible": Level(0.0, 0.5)}},
        {"levels": {"name.exact_full_name": Level(0.2, 0.1)}},
        {"name_tf_floor": 0.5},
    ],
)
def test_invalid_model_is_a_typed_error(overrides: dict[str, object]) -> None:
    with pytest.raises(ConfigError) as raised:
        MatchModel(**overrides)  # type: ignore[arg-type]
    assert raised.value.details["step"] == "match_model"


def test_reasons_carry_model_version_prior_and_every_family() -> None:
    result = score_pair(
        person("Uncle Nick Quillabrook", phones=("+15550100",)),
        person("Nick Quillabrook", phones=("+15550100",)),
        tables(),
    )
    reasons = result.as_reasons()
    assert reasons["source"] == matching.REASON_SOURCE
    assert reasons["model_version"] == matching.MODEL_VERSION
    assert reasons["prior"] == 0.0001
    assert reasons["review_threshold"] == matching.REVIEW_THRESHOLD == 0.20
    assert [line["family"] for line in reasons["evidence"]] == [
        "name",
        "title",
        "email",
        "phone",
        "account",
        "city",
    ]
    for line in reasons["evidence"]:
        assert set(line) == {"family", "level", "weight", "why", "m", "u", "suppressed"}
    assert result.line("nope") is None


# ── "This looks like you" ─────────────────────────────────────────────────────


def test_looks_like_owner_needs_the_owners_name_and_the_owners_domain() -> None:
    """Contract change (review #23): a public provider the owner also uses no longer counts
    as "the owner's domain"; see tests/test_public_domains.py for the public-domain cases."""
    table = FrequencyTables(public_domains=PUBLIC)
    owner = person("Zorvan Quillabrook", emails=("zorvan@quillworks.example", "zq@mail.example"))

    def looks(other: PersonEvidence) -> bool:
        return matching.looks_like_owner(owner, other, table)

    assert looks(person("Zorvan Quillabrook", emails=("zq2@quillworks.example",)))
    assert looks(person("zorvanquillabrook", emails=("other@quillworks.example",)))
    assert not looks(person("zorvanquillabrook", emails=("other@mail.example",)))
    assert not looks(person("Zorvan Quillabrook", emails=("z@elsewhere.example",)))
    assert not looks(person("Zorvan Quillabrook"))
    assert not looks(person("Maren Quillabrook", emails=("m@quillworks.example",)))
    assert not looks(person("Zorvan", emails=("z@quillworks.example",)))
    assert not looks(person("Zorvan Quillabrook Jr.", emails=("jr@quillworks.example",)))
    assert not looks(person("U0ABC123XYZ", emails=("x@quillworks.example",)))
