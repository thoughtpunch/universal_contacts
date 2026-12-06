"""Public mailbox providers: the bundled registry and the store-derived rule (review #23).

A public provider's domain never counts as an employer or a small shared context, and never
triggers "this looks like you" on the domain alone. All names are invented.
"""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

import pytest

from universal_contacts import matching, public_domains, resolution
from universal_contacts.engine import PeopleEngine
from universal_contacts.matching import FrequencyTables, NameObservation, PersonEvidence
from universal_contacts.schemas.evidence import IdentitySignal
from universal_contacts.schemas.identity import IdentifierType as T
from universal_contacts.schemas.identity import IdentityName, RawIdentifier
from universal_contacts.schemas.ids import CanonicalID
from universal_contacts.schemas.name_utils import FREE_EMAIL_PROVIDERS

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)

# 56 invented, mutually unrelated surnames.
SURNAMES = [
    head + tail
    for head in ("Quil", "Vant", "Elow", "Marr", "Tob", "Zor", "Bran", "Cald")
    for tail in ("abrook", "rask", "enby", "indel", "orwick", "umber", "ashe")
]


def person(*names: str | NameObservation, emails: tuple[str, ...] = ()) -> PersonEvidence:
    return PersonEvidence(
        names=tuple(n if isinstance(n, NameObservation) else NameObservation(n) for n in names),
        emails=emails,
    )


def make_engine() -> PeopleEngine:
    engine = PeopleEngine(db_path=":memory:", now=NOW)
    engine.initialize()
    return engine


def sig(name: str, email: str) -> IdentitySignal:
    return IdentitySignal(
        identifiers=[
            RawIdentifier(identifier_type=T.email, value=email, source="test", observed_at=NOW)
        ],
        co_occurrence_context="public domain test",
        display_name=IdentityName(value=name, source="test", confidence=0.9),
        source="test",
        observed_at=NOW,
    )


def ingest(engine: PeopleEngine, *signals: IdentitySignal) -> list[str]:
    return [str(engine.assert_identities([s])[0].value) for s in signals]


# ── The bundled registry ──────────────────────────────────────────────────────


def test_registry_is_substantial_bundled_data_and_covers_provider_aliases() -> None:
    registry = public_domains.public_mail_domains()
    assert len(registry) > 10_000
    # Aliases a short hand-kept list misses, and the hand-kept list itself.
    assert {
        "protonmail.ch",
        "gmail.com",
        "ymail.com",
        "live.co.uk",
        "web.de",
        "duck.com",
    } <= registry
    assert FREE_EMAIL_PROVIDERS <= registry
    assert all(domain == domain.strip().lower() and "." in domain for domain in registry)
    assert not any(domain.startswith("#") for domain in registry)
    # A company's own domain is not in it.
    assert "quillworks.example" not in registry
    assert public_domains.public_mail_domains() is registry


def test_two_mailboxes_at_an_alias_of_a_public_provider_are_no_small_context() -> None:
    """Review #23: ``protonmail.ch`` plus a first-name match scored 0.569 as a small employer."""
    engine = make_engine()
    ingest(
        engine,
        sig("Zorvan", "zorvan1@protonmail.ch"),
        sig("Zorvan Quillabrook", "zorvan2@protonmail.ch"),
    )
    assert engine.get_pending_candidates() == []
    conn = engine._conn_or_raise()
    context = resolution.match_context(conn)
    a, b = sorted(context.evidence)
    result, _ = resolution._score_candidate(conn, context, a, b)
    assert result.line("email").level == "not_comparable"  # type: ignore[union-attr]
    assert result.line("name").level == "given_only"  # type: ignore[union-attr]
    assert result.posterior == pytest.approx(0.0001)


# ── A domain many unrelated families use is public, whatever the registry says ──


def crowd(domain: str, surnames: list[str]) -> list[PersonEvidence]:
    return [
        person(f"Person {surname}", emails=(f"p{index}@{domain}",))
        for index, surname in enumerate(surnames)
    ]


def test_domain_held_by_many_unrelated_surnames_is_treated_as_public() -> None:
    limit = matching.DEFAULT_MODEL.public_domain_surnames
    many = FrequencyTables.from_evidence(crowd("townmail.example", SURNAMES[: limit + 1]))
    few = FrequencyTables.from_evidence(crowd("townmail.example", SURNAMES[:limit]))
    assert many.domain_surnames["townmail.example"] == limit + 1
    assert many.is_public_domain("townmail.example", matching.DEFAULT_MODEL)
    assert not few.is_public_domain("townmail.example", matching.DEFAULT_MODEL)
    assert not many.is_public_domain("quillworks.example", matching.DEFAULT_MODEL)
    listed = FrequencyTables(public_domains=frozenset({"mail.example"}))
    assert listed.is_public_domain("mail.example", matching.DEFAULT_MODEL)

    a = person("Zorvan Quillabrook", emails=("zq@townmail.example",))
    b = person("Zorvan Quillabrook", emails=("zorvan@townmail.example",))
    public = matching.score_pair(a, b, many)
    employer = matching.score_pair(a, b, few)
    assert public.line("email").level == "not_comparable"  # type: ignore[union-attr]
    assert employer.line("email").level == "same_small_domain"  # type: ignore[union-attr]
    # Different public providers are no employer conflict either.
    elsewhere = person("Zorvan Quillabrook", emails=("zq@quillworks.example",))
    assert matching.score_pair(a, elsewhere, many).line("email").weight == 0.0  # type: ignore[union-attr]


def test_one_large_family_at_its_own_domain_is_not_a_public_provider() -> None:
    relatives = [
        person(f"{given} Quillabrook", emails=(f"{given.lower()}@quillabrook.example",))
        for given in ("Zorvan", "Maren", "Tobin", "Liora", "Brannoch", "Eluned")
    ]
    table = FrequencyTables.from_evidence(relatives)
    assert table.domain_surnames["quillabrook.example"] == 1
    assert not table.is_public_domain("quillabrook.example", matching.DEFAULT_MODEL)


def test_unlisted_provider_used_by_many_families_gives_no_given_name_context() -> None:
    """Through the engine: 51 unrelated families at one unlisted domain, then a bare given
    name and a full name there. Not a small context, not an employer: nothing to review."""
    engine = make_engine()
    limit = matching.DEFAULT_MODEL.public_domain_surnames
    ingest(
        engine,
        *(
            sig(f"Person {surname}", f"p{index}@townmail.example")
            for index, surname in enumerate(SURNAMES[: limit + 1])
        ),
    )
    ingest(
        engine,
        sig("Zorvan", "zorvan1@townmail.example"),
        sig("Zorvan Quillabrook", "zorvan2@townmail.example"),
    )
    assert engine.get_pending_candidates() == []
    conn = engine._conn_or_raise()
    assert resolution.match_context(conn).tables.is_public_domain(
        "townmail.example", matching.DEFAULT_MODEL
    )


# ── "This looks like you" ─────────────────────────────────────────────────────


def test_looks_like_owner_needs_a_non_public_domain_on_the_owners_record() -> None:
    table = FrequencyTables(public_domains=frozenset({"mail.example"}))
    owner = person("Zorvan Quillabrook", emails=("zorvan@quillworks.example", "zq@mail.example"))
    looks = matching.looks_like_owner

    assert looks(owner, person("Zorvan Quillabrook", emails=("zq2@quillworks.example",)), table)
    assert looks(owner, person("zorvanquillabrook", emails=("zq3@quillworks.example",)), table)
    # The owner's name at a public provider the owner also uses is just a namesake there.
    assert not looks(owner, person("Zorvan Quillabrook", emails=("other@mail.example",)), table)
    assert not looks(owner, person("zorvanquillabrook", emails=("other@mail.example",)), table)
    # A non-public domain the owner does not hold is not the owner's domain.
    assert not looks(owner, person("Zorvan Quillabrook", emails=("z@elsewhere.example",)), table)


def test_looks_like_owner_ignores_names_the_owner_record_only_derived() -> None:
    table = FrequencyTables()
    owner = person(
        "Zorvan Quillabrook",
        NameObservation("Billing Desk", "email_local_part", "mailbox"),
        emails=("zorvan@quillworks.example", "billing.desk@quillworks.example"),
    )
    assert not matching.looks_like_owner(
        owner, person("Billing Desk", emails=("billing@quillworks.example",)), table
    )
    assert matching.looks_like_owner(
        owner, person("Zorvan Quillabrook", emails=("zq@quillworks.example",)), table
    )


def test_owner_name_at_a_shared_public_provider_is_not_flagged_as_the_owner() -> None:
    """Through the engine: the owner uses a public provider; a namesake there is an ordinary
    pair, never listed first as "this looks like you"."""
    engine = make_engine()
    [owner] = ingest(engine, sig("Zorvan Quillabrook", "zorvan@gmail.com"))
    engine.confirm_owner(CanonicalID(value=UUID(owner)), NOW)
    [other] = ingest(engine, sig("Zorvan Quillabrook", "z.quillabrook@gmail.com"))
    assert other != owner and engine.merges_since(0) == []
    for candidate in engine.get_pending_candidates():
        assert candidate["reasons"]["looks_like_owner"] is False
    conn = engine._conn_or_raise()
    _, like_owner = resolution._score_candidate(conn, resolution.match_context(conn), owner, other)
    assert like_owner is False
