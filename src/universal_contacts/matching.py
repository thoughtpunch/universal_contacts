"""Probabilistic record matching: a small Fellegi–Sunter scorer with term-frequency adjustment.

Pure and deterministic — no I/O, no clock, no model. Two person evidence records are compared
family by family (name, title, email/employer, phone, account, city). Each family contributes
ONE comparison level whose weight is ``log2(m / u)``:

    m = P(level | the two records are the same person)
    u = P(level | they are different people)

The weights are added to the prior log odds and converted to a posterior::

    L = log2(prior / (1 - prior)) + sum(weights)        posterior = 1 / (1 + 2 ** -L)

Rules the scorer enforces:

* **One level per family; correlated evidence is counted once.** A phone and a WhatsApp
  account of the same number are one number. Several mailboxes at one domain are one domain
  agreement. A name that was parsed from a mailbox (or looked up from a phone number) the
  two records BOTH hold restates that mailbox or number: it adds nothing beyond it.
* **Missing or non-comparable evidence weighs zero; contradictions subtract.** The same
  surname with conflicting given names is negative (relatives). A kinship or generational
  title on one side only is strong evidence of two distinct records.
* **Term frequency.** A rare full name is stronger than a common one. Frequencies come from
  the store's own counts, shrunk toward the bundled reference tables so a value seen once
  cannot dominate. A given name alone is worth nothing — unless the two records also share a
  small context (a small company's mail domain), where the weight comes from the expected
  number of chance namesakes: given-name frequency × context size. Only a word that is
  plausibly a given name earns it — not a surname, a role or the organisation's own name.
* **Public mailbox providers are nobody's employer.** A listed provider, or a domain whose
  holders carry many unrelated surnames in this store, gives no weight and no context.
* **Monotonic.** Stronger agreement never lowers the posterior.
* **Symmetric.** ``score_pair(a, b) == score_pair(b, a)``, whole result, ties included.

The posterior is a model estimate, not a calibrated probability, and it never authorises a
merge: only an exact hard identifier merges automatically (see ``resolution.py``). The
scorer decides what is worth the owner's review (``reaches_review``: the posterior reaches
the threshold, or the two records carry the same full name), and explains why.
"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any

from nameparser import HumanName
from nicknames import NickNamer
from rapidfuzz.distance import JaroWinkler
from unidecode import unidecode

from universal_contacts.name_frequency import given_name_frequency, surname_frequency
from universal_contacts.schemas.errors import ConfigError
from universal_contacts.schemas.identity import is_opaque_identity_name
from universal_contacts.schemas.name_utils import is_role_address
from universal_contacts.schemas.phonetic import phonetic_key

#: Pairs at or above this posterior are worth the owner's review. Provisional operating
#: point: revisit once enough owner decisions exist to calibrate against.
REVIEW_THRESHOLD = 0.20

#: Result flag: the two records carry the same full name (given + family, exact or written
#: without a space) and no kinship or generational title sets them apart. Owner decision:
#: such a pair ALWAYS reaches review, ranked by its posterior — a very common name ranks low
#: but is not dropped.
EXACT_FULL_NAME_FLAG = "exact_full_name_pair"

MODEL_VERSION = "fs-2026.12-2"

#: Reason-source tag every candidate scored by this module carries.
REASON_SOURCE = "probabilistic_match"

#: A given-name spelling variant must sound the same AND be this similar (Jaro–Winkler).
#: Tim/Tom, Jan/Jon and Dan/Don share a phonetic key but are different names.
GIVEN_VARIANT_MIN_SIMILARITY = 0.83

#: A surname typo must be this similar (Jaro–Winkler) and at least this long.
SURNAME_TYPO_MIN_SIMILARITY = 0.92
SURNAME_TYPO_MIN_LENGTH = 4

#: Role words used in place of a name ("Uncle Nick", "Grandma Rosalind"). Vocabulary, not
#: personal data. A role word alone ("Mom") is not a name at all.
KINSHIP_TITLES: frozenset[str] = frozenset(
    {
        "uncle",
        "aunt",
        "auntie",
        "aunty",
        "grandma",
        "grandpa",
        "grandmother",
        "grandfather",
        "granny",
        "cousin",
        "nephew",
        "niece",
        "mom",
        "mum",
        "mommy",
        "dad",
        "daddy",
    }
)

GENERATION_SUFFIXES: frozenset[str] = frozenset({"jr", "sr", "ii", "iii", "iv"})

_nicknamer = NickNamer()


# ── Model ─────────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Level:
    """One comparison level: how often it happens among matches (m) and non-matches (u)."""

    m: float
    u: float

    @property
    def weight(self) -> float:
        return math.log2(self.m / self.u)


# Illustrative m/u from openspec/changes/probabilistic-matching/research.md. The three
# agreeing name levels are the weights AT the reference name frequency; the term-frequency
# adjustment moves them from there.
_DEFAULT_LEVELS: dict[str, Level] = {
    "name.exact_full_name": Level(0.22, 0.0001),
    "name.nickname_exact_surname": Level(0.12, 0.001),
    "name.typo_one_component": Level(0.12, 0.003),
    "name.surname_agree_given_conflict": Level(0.02, 0.025),
    "name.incompatible": Level(0.17, 0.8989),
    "title.kinship_or_generation_mismatch": Level(0.002, 0.5),
    "title.honorific_one_side": Level(0.4, 0.6),
    "email.exact_mailbox": Level(0.20, 0.002),
    "email.same_small_domain": Level(0.12, 0.020),
    "email.same_large_domain": Level(0.10, 0.050),
    "email.same_employer": Level(0.10, 0.035),
    "email.conflict": Level(0.48, 0.893),
    "phone.same_number": Level(0.30, 0.010),
    "phone.conflict": Level(0.70, 0.990),
    "account.same_handle": Level(0.20, 0.020),
    "account.conflict": Level(0.80, 0.980),
    "city.same_city": Level(0.62, 0.170),
    "city.conflict": Level(0.38, 0.830),
}


@dataclass(frozen=True)
class MatchModel:
    """A frozen, versioned model: prior, m/u per level, and term-frequency parameters."""

    version: str = MODEL_VERSION
    #: P(two records that reach the scorer without a shared hard identifier are one person).
    prior: float = 0.0001
    levels: Mapping[str, Level] = field(default_factory=lambda: dict(_DEFAULT_LEVELS))
    #: Full-name frequency at which the agreeing name levels carry their tabled weight.
    name_tf_reference: float = 1e-4
    #: Bounds on the estimated full-name frequency: a floor so one rare value cannot dominate,
    #: a cap so a very common name still counts for something.
    name_tf_floor: float = 1e-6
    name_tf_cap: float = 2e-3
    #: A shared mail domain with at most this many people is a small context.
    small_context_max: int = 50
    #: A mail domain whose holders carry more than this many distinct surnames is a public
    #: provider, listed or not: no single small organisation looks like that.
    public_domain_surnames: int = 50
    #: P(given names agree | same person, a surname is missing on one side).
    given_context_m: float = 0.9
    #: Converts "expected chance namesakes in the context" into the level's u.
    given_context_scale: float = 0.012
    #: Observations of a name token the compared pair itself may account for.
    duplicate_allowance: int = 2
    #: Records one person plausibly has under one full name before it reads as common.
    full_name_cluster_allowance: int = 4

    def __post_init__(self) -> None:
        problems: list[str] = []
        if not 0.0 < self.prior < 1.0:
            problems.append("prior must be in (0, 1)")
        for key, level in self.levels.items():
            if not (0.0 < level.m <= 1.0 and 0.0 < level.u <= 1.0):
                problems.append(f"{key}: m and u must be in (0, 1]")
        missing = sorted(set(_DEFAULT_LEVELS) - set(self.levels))
        if missing:
            problems.append(f"missing levels: {', '.join(missing)}")
        if not 0.0 < self.name_tf_floor <= self.name_tf_reference <= self.name_tf_cap <= 1.0:
            problems.append("need 0 < name_tf_floor <= name_tf_reference <= name_tf_cap <= 1")
        if problems:
            raise ConfigError(
                "Invalid match model: " + "; ".join(problems),
                details={
                    "step": "match_model",
                    "user_action": "Fix the model parameters; see matching.MatchModel.",
                },
            )


DEFAULT_MODEL = MatchModel()


# ── Evidence ──────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class NameObservation:
    """A name as one source wrote it.

    ``derived_from`` says the name was not read from a source but derived from another
    piece of this record's evidence: ``"mailbox"`` (parsed from an email local part) or
    ``"phone"`` (looked up from a phone number). Empty means independently observed.

    ``origins`` are the mailboxes or numbers it was derived from, as the record holds them.
    When the other record holds one of them too, the name is that shared identifier restated
    and adds nothing. A derived name with no recorded origin is assumed to come from
    whatever mailbox or number the two records share.
    """

    value: str
    source: str = ""
    derived_from: str = ""
    origins: tuple[str, ...] = ()


@dataclass(frozen=True)
class CityObservation:
    """A city for this record. ``derived_from="phone"`` marks area-code geography."""

    value: str
    derived_from: str = ""


@dataclass(frozen=True)
class PersonEvidence:
    """Everything known about one record that the scorer can compare."""

    names: tuple[NameObservation, ...] = ()
    #: Mailboxes (any email-family identifier), as normalized by ``normalization.normalize``.
    emails: tuple[str, ...] = ()
    #: Phone numbers in any representation; only the digits are compared.
    phones: tuple[str, ...] = ()
    orgs: tuple[str, ...] = ()
    #: ``(namespace, handle)`` — a handle only compares inside its own namespace.
    accounts: tuple[tuple[str, str], ...] = ()
    cities: tuple[CityObservation, ...] = ()


@dataclass(frozen=True)
class ParsedName:
    """A human name reduced to comparable parts (ASCII letters, lower case)."""

    given: str
    surname: str
    kinship: str
    generation: str
    honorific: bool


def letters_only(text: str) -> str:
    return "".join(ch for ch in text.lower() if ch.isalpha())


@lru_cache(maxsize=65536)
def parse_name(value: str) -> ParsedName | None:
    """Parse a display name; ``None`` when the value is not a human name at all.

    An email address, a phone number, a raw provider handle, an empty value, or a role word
    on its own ("Mom") carries no name evidence. Titles and suffixes are KEPT as their own
    fields — never silently dropped — because a title on one side only is evidence.
    """
    text = unidecode(value).strip().strip("'\"").strip()
    if "@" in text or not any(ch.isalpha() for ch in text) or is_opaque_identity_name(text):
        return None
    tokens = text.split()
    kinship = ""
    if letters_only(tokens[0]) in KINSHIP_TITLES:
        kinship = letters_only(tokens[0])
        tokens = tokens[1:]
        if not tokens:
            return None
    parsed = HumanName(" ".join(tokens))
    given = letters_only(parsed.first)
    surname = letters_only(parsed.last)
    if not given:
        # "Dr. Roe": one token of unknown role. Compared as a single-word name.
        given, surname = surname, ""
    if not given:
        return None
    suffixes = {letters_only(part) for part in parsed.suffix.replace(",", " ").split()}
    generation = min(suffixes & GENERATION_SUFFIXES, default="")
    return ParsedName(
        given=given,
        surname=surname,
        kinship=kinship,
        generation=generation,
        honorific=bool(letters_only(parsed.title)),
    )


@lru_cache(maxsize=8192)
def _nickname_set(given: str) -> frozenset[str]:
    return frozenset(_nicknamer.nicknames_of(given) | _nicknamer.canonicals_of(given))


def given_name_block_keys(given: str) -> frozenset[str]:
    """Keys under which every given name that is this one, a nickname of it, or a spelling
    variant of it also files. Two given names ``_given_relation`` calls exact, nickname or
    variant always share at least one key, so blocking on these never hides such a pair."""
    return frozenset({given, *_nickname_set(given), "~" + phonetic_key(given)[0]})


def nickname_related(a: str, b: str) -> bool:
    """Direct nickname relationship in either direction (Bob↔Robert). Symmetric."""
    return b in _nickname_set(a) or a in _nickname_set(b)


def _given_relation(a: str, b: str) -> str:
    """exact | initial | nickname | variant | conflict."""
    if a == b:
        return "exact"
    if len(a) == 1 or len(b) == 1:
        return "initial" if a[0] == b[0] else "conflict"
    if nickname_related(a, b):
        return "nickname"
    if (
        phonetic_key(a)[0] == phonetic_key(b)[0]
        and JaroWinkler.similarity(a, b) >= GIVEN_VARIANT_MIN_SIMILARITY
    ):
        return "variant"
    return "conflict"


def _surname_relation(a: str, b: str) -> str:
    """exact | initial | typo | conflict."""
    if a == b:
        return "exact"
    if len(a) == 1 or len(b) == 1:
        return "initial" if a[0] == b[0] else "conflict"
    if (
        min(len(a), len(b)) >= SURNAME_TYPO_MIN_LENGTH
        and JaroWinkler.similarity(a, b) >= SURNAME_TYPO_MIN_SIMILARITY
    ):
        return "typo"
    return "conflict"


_SAME_SURNAME_LEVEL = {
    "exact": "exact_full_name",
    "nickname": "nickname_exact_surname",
    "variant": "typo_one_component",
    "initial": "initial_and_surname",
    "conflict": "surname_agree_given_conflict",
}

#: Levels that say the two names are the same name.
AGREEING_NAME_LEVELS: frozenset[str] = frozenset(
    {"exact_full_name", "nickname_exact_surname", "typo_one_component"}
)
#: Levels that say the two names belong to different people.
CONTRADICTING_NAME_LEVELS: frozenset[str] = frozenset(
    {"surname_agree_given_conflict", "incompatible"}
)


def compare_names(a: ParsedName, b: ParsedName) -> tuple[str, bool]:
    """Return ``(level, squashed)`` for two parsed names. Symmetric.

    ``squashed`` is True when one side is written without a space ("electratalbot") and
    equals the other side's given + family name — the same name, but the squashed side was
    almost certainly guessed from a mailbox.
    """
    if a.surname and b.surname:
        given = _given_relation(a.given, b.given)
        surname = _surname_relation(a.surname, b.surname)
        if surname == "exact":
            return _SAME_SURNAME_LEVEL[given], False
        if surname == "typo" and given == "exact":
            return "typo_one_component", False
        if surname == "initial" and given != "conflict":
            return "partial_not_comparable", False
        return "incompatible", False
    if not a.surname and not b.surname:
        relation = _given_relation(a.given, b.given)
        if relation == "exact":
            return "given_only", False
        return ("incompatible" if relation == "conflict" else "partial_not_comparable"), False
    full, single = (a, b) if a.surname else (b, a)
    if single.given == full.given + full.surname:
        return "exact_full_name", True
    if single.given == full.given:
        return "given_only", False
    if single.given == full.surname:
        return "partial_not_comparable", False
    relation = _given_relation(single.given, full.given)
    return ("incompatible" if relation == "conflict" else "partial_not_comparable"), False


def _title_level(a: ParsedName, b: ParsedName) -> str:
    """'' | kinship_or_generation_mismatch | honorific_one_side."""
    if a.kinship != b.kinship or a.generation != b.generation:
        return "kinship_or_generation_mismatch"
    if a.honorific != b.honorific:
        return "honorific_one_side"
    return ""


def names_contradict(name_a: str, name_b: str) -> bool:
    """True when two display names are positive evidence of two different people.

    Used where a shared hard identifier would otherwise merge two records: only a comparable
    contradiction (conflicting given names, incompatible full names, a kinship or
    generational title on one side) blocks. A missing, partial or non-human name does not.
    """
    parsed_a, parsed_b = parse_name(name_a), parse_name(name_b)
    if parsed_a is None or parsed_b is None:
        return False
    level, _ = compare_names(parsed_a, parsed_b)
    return (
        level in CONTRADICTING_NAME_LEVELS
        or _title_level(parsed_a, parsed_b) == "kinship_or_generation_mismatch"
    )


# ── Frequency tables ──────────────────────────────────────────────────────────


def email_domain(mailbox: str) -> str:
    return mailbox.rsplit("@", 1)[-1].strip().lower() if "@" in mailbox else ""


@dataclass(frozen=True)
class FrequencyTables:
    """Local term frequencies, computed from the store itself.

    Counts are per person: a person contributes each distinct given name, surname, full
    name and mail domain once. ``pseudo_count`` shrinks the local estimate toward the
    bundled reference frequency (``name_frequency``): with few people the reference
    dominates, with many the store's own counts do.
    """

    population: int = 0
    given_counts: Mapping[str, int] = field(default_factory=dict)
    surname_counts: Mapping[str, int] = field(default_factory=dict)
    full_name_counts: Mapping[str, int] = field(default_factory=dict)
    domain_people: Mapping[str, int] = field(default_factory=dict)
    #: Distinct surnames among the people holding a mailbox at each domain.
    domain_surnames: Mapping[str, int] = field(default_factory=dict)
    #: Listed public mailbox providers: sharing one says nothing about an employer.
    public_domains: frozenset[str] = frozenset()
    pseudo_count: float = 1000.0

    @classmethod
    def from_evidence(
        cls,
        records: Iterable[PersonEvidence],
        public_domains: frozenset[str] = frozenset(),
        pseudo_count: float = 1000.0,
    ) -> FrequencyTables:
        given: Counter[str] = Counter()
        surname: Counter[str] = Counter()
        full: Counter[str] = Counter()
        domains: Counter[str] = Counter()
        domain_surnames: dict[str, set[str]] = {}
        population = 0
        for record in records:
            population += 1
            parsed = [p for p in (parse_name(n.value) for n in record.names) if p is not None]
            surnames = {p.surname for p in parsed if p.surname}
            given.update({p.given for p in parsed})
            surname.update(surnames)
            full.update({f"{p.given} {p.surname}" for p in parsed if p.surname})
            held = {email_domain(m) for m in record.emails} - {""}
            domains.update(held)
            for domain in held:
                domain_surnames.setdefault(domain, set()).update(surnames)
        return cls(
            population=population,
            given_counts=dict(given),
            surname_counts=dict(surname),
            full_name_counts=dict(full),
            domain_people=dict(domains),
            domain_surnames={domain: len(names) for domain, names in domain_surnames.items()},
            public_domains=public_domains,
            pseudo_count=pseudo_count,
        )

    def _share(self, count: int, allowance: int, reference: float) -> float:
        others = max(count - allowance, 0)
        return (others + self.pseudo_count * reference) / max(
            self.population + self.pseudo_count, 1.0
        )

    def given_share(self, given: str, model: MatchModel) -> float:
        """Smoothed share of people carrying this given name."""
        return self._share(
            self.given_counts.get(given, 0), model.duplicate_allowance, given_name_frequency(given)
        )

    def surname_share(self, surname: str, model: MatchModel) -> float:
        return self._share(
            self.surname_counts.get(surname, 0),
            model.duplicate_allowance,
            surname_frequency(surname),
        )

    def full_name_frequency(self, given: str, surname: str, model: MatchModel) -> float:
        """Chance that a different person carries this full name, within the model's bounds.

        The product of the smoothed marginals, raised to the observed full-name share when
        more records carry the name than one person plausibly accounts for.
        """
        independent = self.given_share(given, model) * self.surname_share(surname, model)
        observed = self._share(
            self.full_name_counts.get(f"{given} {surname}", 0),
            model.full_name_cluster_allowance,
            0.0,
        )
        return min(max(independent, observed, model.name_tf_floor), model.name_tf_cap)

    def is_public_domain(self, domain: str, model: MatchModel) -> bool:
        """A public mailbox provider: listed, or held by too many unrelated surnames here."""
        return (
            domain in self.public_domains
            or self.domain_surnames.get(domain, 0) > model.public_domain_surnames
        )

    def people_at(self, domain: str) -> int:
        """People holding a mailbox at this domain — at least the pair being compared."""
        return max(self.domain_people.get(domain, 0), 2)


# ── Result ────────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class EvidenceLine:
    """One family's contribution to a score, with the reason in plain words."""

    family: str
    level: str
    weight: float
    why: str
    m: float | None = None
    u: float | None = None
    #: True when correlated evidence already counted elsewhere reduced this line's weight.
    suppressed: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "family": self.family,
            "level": self.level,
            "weight": round(self.weight, 4),
            "why": self.why,
            "m": self.m,
            "u": self.u,
            "suppressed": self.suppressed,
        }


@dataclass(frozen=True)
class MatchResult:
    posterior: float
    log_odds: float
    prior: float
    model_version: str
    evidence: tuple[EvidenceLine, ...]
    flags: tuple[str, ...] = ()

    def line(self, family: str) -> EvidenceLine | None:
        return next((line for line in self.evidence if line.family == family), None)

    def as_reasons(self) -> dict[str, Any]:
        """JSON-ready explanation, stored in ``merge_candidates.reasons``."""
        return {
            "source": REASON_SOURCE,
            "model_version": self.model_version,
            "prior": self.prior,
            "posterior": round(self.posterior, 6),
            "log_odds": round(self.log_odds, 4),
            "review_threshold": REVIEW_THRESHOLD,
            "evidence": [line.as_dict() for line in self.evidence],
            "flags": list(self.flags),
        }


def posterior_from_weights(prior: float, weights: Iterable[float]) -> float:
    """``1 / (1 + 2 ** -L)`` for ``L = log2(prior / (1 - prior)) + sum(weights)``."""
    log_odds = math.log2(prior / (1.0 - prior)) + sum(weights)
    return 1.0 / (1.0 + 2.0**-log_odds)


def reaches_review(result: MatchResult) -> bool:
    """Worth the owner's review: the posterior earns it, or the full names are the same.

    The one review rule every candidate producer uses. An exact full-name pair is queued
    whatever its posterior (which still ranks it); nothing weaker — a shared given name, a
    nickname, a name that sounds alike, relatives — gets in below the threshold.
    """
    return result.posterior >= REVIEW_THRESHOLD or EXACT_FULL_NAME_FLAG in result.flags


# ── Family comparisons ────────────────────────────────────────────────────────


def _line(model: MatchModel, family: str, level: str, why: str) -> EvidenceLine:
    spec = model.levels[f"{family}.{level}"]
    return EvidenceLine(family, level, spec.weight, why, spec.m, spec.u)


def _neutral(family: str, level: str, why: str) -> EvidenceLine:
    return EvidenceLine(family, level, 0.0, why)


def work_domains(record: PersonEvidence, tables: FrequencyTables, model: MatchModel) -> set[str]:
    """The record's mail domains that can stand for an employer or a small context."""
    return {
        domain
        for domain in {email_domain(m) for m in record.emails} - {""}
        if not tables.is_public_domain(domain, model)
    }


def _norm_set(values: Iterable[str]) -> set[str]:
    return {" ".join(v.lower().split()) for v in values} - {""}


def _small_context(
    a: PersonEvidence, b: PersonEvidence, tables: FrequencyTables, model: MatchModel
) -> int | None:
    """People in the smallest small context the two records share, or ``None``.

    Computed from the shared work domains alone, independently of which email level is
    chosen: two records holding the SAME mailbox share that mailbox's domain too, so exact
    agreement never loses the context a mere domain agreement would have had.
    """
    shared = work_domains(a, tables, model) & work_domains(b, tables, model)
    people = min((tables.people_at(d) for d in shared), default=model.small_context_max + 1)
    return people if people <= model.small_context_max else None


def _email_line(
    a: PersonEvidence, b: PersonEvidence, tables: FrequencyTables, model: MatchModel
) -> EvidenceLine:
    """Email / employer family: exactly one level."""
    if _norm_set(a.emails) & _norm_set(b.emails):
        return _line(model, "email", "exact_mailbox", "both records hold the same mailbox")
    domains_a, domains_b = work_domains(a, tables, model), work_domains(b, tables, model)
    shared = domains_a & domains_b
    if shared:
        people = min(tables.people_at(d) for d in shared)
        level = "same_small_domain" if people <= model.small_context_max else "same_large_domain"
        return _line(
            model,
            "email",
            level,
            f"different mailboxes at one mail domain held by {people} people",
        )
    orgs_a, orgs_b = _norm_set(a.orgs), _norm_set(b.orgs)
    if orgs_a & orgs_b:
        return _line(model, "email", "same_employer", "both records name the same employer")
    if (domains_a or orgs_a) and (domains_b or orgs_b):
        return _line(model, "email", "conflict", "work mail domains and employers all differ")
    return _neutral(
        "email", "not_comparable", "no comparable work mailbox or employer on both sides"
    )


def _digits(value: str) -> str:
    return "".join(ch for ch in value.split("@", 1)[0] if ch.isdigit())


def _numbers(record: PersonEvidence) -> set[str]:
    return {_digits(p) for p in record.phones} - {""}


def _phone_line(a: PersonEvidence, b: PersonEvidence, model: MatchModel) -> EvidenceLine:
    """Phone family. A phone and a WhatsApp account of one number are one number."""
    numbers_a, numbers_b = _numbers(a), _numbers(b)
    if numbers_a & numbers_b:
        return _line(model, "phone", "same_number", "both records hold the same number")
    if numbers_a and numbers_b:
        return _line(model, "phone", "conflict", "both records hold numbers and none is shared")
    return _neutral("phone", "not_comparable", "no number on both sides")


def _account_line(a: PersonEvidence, b: PersonEvidence, model: MatchModel) -> EvidenceLine:
    accounts_a = {(ns.lower(), handle.strip().lower()) for ns, handle in a.accounts}
    accounts_b = {(ns.lower(), handle.strip().lower()) for ns, handle in b.accounts}
    if accounts_a & accounts_b:
        return _line(model, "account", "same_handle", "both records hold the same account handle")
    if {ns for ns, _ in accounts_a} & {ns for ns, _ in accounts_b}:
        return _line(
            model, "account", "conflict", "different handles in the same account namespace"
        )
    return _neutral("account", "not_comparable", "no account in a shared namespace")


def _cities(record: PersonEvidence, independent_only: bool) -> set[str]:
    return _norm_set(c.value for c in record.cities if not (independent_only and c.derived_from))


def _city_line(
    a: PersonEvidence, b: PersonEvidence, model: MatchModel, phone_weight: float
) -> EvidenceLine:
    """City family. Area-code geography adds nothing once the phone family has spoken."""
    derived_counts = phone_weight == 0.0
    cities_a, cities_b = _cities(a, not derived_counts), _cities(b, not derived_counts)
    if cities_a & cities_b:
        return _line(model, "city", "same_city", "both records name the same city")
    independent_a, independent_b = _cities(a, True), _cities(b, True)
    if independent_a and independent_b:
        return _line(model, "city", "conflict", "independently observed cities differ")
    if (_cities(a, False) & _cities(b, False)) and not derived_counts:
        return EvidenceLine(
            "city",
            "same_city",
            0.0,
            "the shared city comes from the phone number, which is already counted",
            suppressed=True,
        )
    return _neutral("city", "not_comparable", "no independently observed city on both sides")


def _tf_adjusted_line(
    level: str,
    names: tuple[ParsedName, ParsedName],
    tables: FrequencyTables,
    model: MatchModel,
) -> EvidenceLine:
    """An agreeing name level, moved from its tabled weight by the name's local frequency."""
    spec = model.levels[f"name.{level}"]
    frequency = max(
        tables.full_name_frequency(name.given, name.surname, model)
        for name in names
        if name.surname
    )
    adjustment = math.log2(model.name_tf_reference / frequency)
    if names[0].given != names[1].given and level == "typo_one_component":
        # Given names that only resemble each other under one surname are as likely two
        # relatives as one person, and a rare surname is exactly what relatives share. Only
        # one of the two name components agrees, so only half the rarity bonus is earned:
        # never enough on its own, enough beside independent evidence. A common name still
        # counts against the pair in full.
        adjustment = min(adjustment, adjustment / 2.0)
    u = spec.u * 2.0**-adjustment
    seen = max(tables.full_name_counts.get(f"{name.given} {name.surname}", 0) for name in names)
    return EvidenceLine(
        "name",
        level,
        spec.weight + adjustment,
        f"full name on {seen} of {tables.population} people; estimated frequency "
        f"{frequency:.1e} (term-frequency adjustment {adjustment:+.2f})",
        spec.m,
        u,
    )


def _given_context_line(
    given: str, context_people: int, tables: FrequencyTables, model: MatchModel
) -> EvidenceLine:
    """Given name agrees, a surname is missing, and the records share a small context.

    ``expected`` is the number of OTHER people in the context expected to carry the given
    name by chance: given-name frequency × context size. Capped at the exact-full-name
    reference weight, so a first name never outweighs a full name.
    """
    expected = (context_people - 1) * tables.given_share(given, model)
    cap = model.levels["name.exact_full_name"].weight
    m = model.given_context_m
    u = min(max(expected * model.given_context_scale, m / 2.0**cap), m)
    return EvidenceLine(
        "name",
        "given_only_small_context",
        math.log2(m / u),
        f"given name only, inside a shared context of {context_people} people; "
        f"{expected:.3f} chance namesakes expected there",
        m,
        u,
    )


_NEUTRAL_NAME_WHY = {
    "given_only": "given name agrees but a surname is missing: not enough on its own",
    "initial_and_surname": "surname agrees and an initial is compatible: not comparable",
    "partial_not_comparable": "the names overlap only partly: not comparable",
}

_CONTRADICTION_WHY = {
    "surname_agree_given_conflict": "same surname, different given names (relatives)",
    "incompatible": "the two names are incompatible",
}


@dataclass(frozen=True)
class _SharedEvidence:
    """What the two records hold in common that a derived name could merely restate."""

    mailboxes: frozenset[str]
    numbers: frozenset[str]
    #: Words that name an organisation on either record (its mail domains, its employers).
    organisation_words: frozenset[str] = frozenset()

    def restated_by(self, observation: NameObservation) -> bool:
        """True when this name was derived from a mailbox or number both records hold."""
        if observation.derived_from == "mailbox":
            shared, origins = self.mailboxes, _norm_set(observation.origins)
        elif observation.derived_from == "phone":
            shared, origins = self.numbers, {_digits(o) for o in observation.origins} - {""}
        else:
            return False
        return bool(shared & origins) if origins else bool(shared)


#: Words that make a name a household or a function, not a person.
_COLLECTIVE_NAME_WORDS: frozenset[str] = frozenset(
    {"family", "household", "group", "office", "department", "desk", "accounts", "reception"}
)


def _organisation_words(record: PersonEvidence) -> frozenset[str]:
    """The words that name this record's organisations: the labels of its mail domains
    (bar the top-level one) and its stated employers, whole and word by word."""
    labels = {
        letters_only(label)
        for mailbox in record.emails
        for label in email_domain(mailbox).split(".")[:-1]
    }
    employers = {letters_only(org) for org in record.orgs}
    words = {letters_only(word) for org in record.orgs for word in org.split()}
    return frozenset(labels | employers | words) - {""}


def _is_function_word(word: str) -> bool:
    return word in _COLLECTIVE_NAME_WORDS or is_role_address(word)


def _is_given_name_in_context(
    a: ParsedName, b: ParsedName, tables: FrequencyTables, organisation_words: frozenset[str]
) -> bool:
    """Whether the word two names share is plausibly a person's given name.

    Only then can "the same given name inside a small shared context" mean anything. The
    shared word is NOT taken for a given name when it is:

    - a single word carrying an honorific ("Mr Quillabrook") — that is a surname;
    - a role or a collective ("Support", "... Family", "... Billing");
    - the organisation's own name (a mail domain or an employer on either record);
    - a word this store knows as a family name more often than as a given name.
    """
    word = a.given
    if any(name.honorific and not name.surname for name in (a, b)):
        return False
    if any(_is_function_word(part) for name in (a, b) for part in (name.given, name.surname)):
        return False
    if word in organisation_words:
        return False
    return tables.surname_counts.get(word, 0) <= tables.given_counts.get(word, 0)


def _name_pair_lines(
    a: tuple[NameObservation, ParsedName],
    b: tuple[NameObservation, ParsedName],
    tables: FrequencyTables,
    model: MatchModel,
    context_people: int | None,
    shared: _SharedEvidence,
) -> tuple[EvidenceLine, EvidenceLine | None, bool, bool]:
    """Compare one name of each record.

    Returns ``(name line, title line, mailbox-derived?, same full name?)``. The last is the
    fact that the two names are one full name, observed apart from any identifier the
    records share, with no kinship or generational title between them — independent of what
    the line ends up weighing.
    """
    (obs_a, parsed_a), (obs_b, parsed_b) = a, b
    level, squashed = compare_names(parsed_a, parsed_b)
    if level in AGREEING_NAME_LEVELS:
        line = _tf_adjusted_line(level, (parsed_a, parsed_b), tables, model)
    elif level in CONTRADICTING_NAME_LEVELS:
        line = _line(model, "name", level, _CONTRADICTION_WHY[level])
    else:
        line = _neutral("name", level, _NEUTRAL_NAME_WHY[level])
    if (
        context_people is not None
        and parsed_a.given == parsed_b.given
        and line.weight >= 0
        and _is_given_name_in_context(parsed_a, parsed_b, tables, shared.organisation_words)
    ):
        # A shared given name in a small context: never worth less than the given name alone.
        in_context = _given_context_line(parsed_a.given, context_people, tables, model)
        if in_context.weight > line.weight:
            line = in_context

    origins = {obs_a.derived_from, obs_b.derived_from} - {""}
    if origins and line.weight < 0:
        line = _neutral("name", "derived_not_comparable", "a derived name is not a contradiction")
    restated = shared.restated_by(obs_a) or shared.restated_by(obs_b)
    if line.weight > 0 and restated:
        line = EvidenceLine(
            "name",
            line.level,
            0.0,
            line.why + "; the name was derived from a mailbox or number both records hold, "
            "which is already counted",
            line.m,
            line.u,
            suppressed=True,
        )
    title = _title_level(parsed_a, parsed_b)
    title_line = (
        _line(
            model,
            "title",
            title,
            "a kinship or generational title differs between the records"
            if title == "kinship_or_generation_mismatch"
            else "an honorific appears on one record only",
        )
        if title
        else None
    )
    same_full_name = (
        level == "exact_full_name"
        and title != "kinship_or_generation_mismatch"
        # A name read off a mailbox both records hold is that mailbox, not a second name.
        and not restated
    )
    return line, title_line, squashed or "mailbox" in origins, same_full_name


def _observation_key(observation: NameObservation) -> tuple[str, str, str, tuple[str, ...]]:
    return (
        observation.value,
        observation.source,
        observation.derived_from,
        tuple(sorted(observation.origins)),
    )


def _parsed_names(record: PersonEvidence) -> list[tuple[NameObservation, ParsedName]]:
    pairs = [(obs, parse_name(obs.value)) for obs in record.names]
    return sorted(
        ((obs, p) for obs, p in pairs if p is not None),
        key=lambda item: _observation_key(item[0]),
    )


def _name_lines(
    a: PersonEvidence,
    b: PersonEvidence,
    tables: FrequencyTables,
    model: MatchModel,
    context_people: int | None,
    shared: _SharedEvidence,
) -> tuple[list[EvidenceLine], bool, bool]:
    """Best single comparison across every name the two records carry.

    Also returns whether the chosen comparison involves a mailbox-derived name, and whether
    ANY pair of names is the same full name (the best-scoring pair need not be that one).

    The choice is a total order over the UNORDERED pair of observations, so swapping the two
    records returns the same lines and the same flags: heaviest total first, then the
    heavier name line, then the level, then an independently observed name over a derived
    one, then the two observations themselves.
    """
    names_a, names_b = _parsed_names(a), _parsed_names(b)
    if not names_a or not names_b:
        return [_neutral("name", "unavailable", "no human name on both sides")], False, False
    options: list[tuple[tuple[Any, ...], list[EvidenceLine], bool]] = []
    same_full_name = False
    for name_a in names_a:
        for name_b in names_b:
            line, title_line, derived, same = _name_pair_lines(
                name_a, name_b, tables, model, context_people, shared
            )
            same_full_name = same_full_name or same
            total = line.weight + (title_line.weight if title_line else 0.0)
            observations = sorted((_observation_key(name_a[0]), _observation_key(name_b[0])))
            options.append(
                (
                    (total, line.weight, line.level, not derived, observations),
                    [line, *([title_line] if title_line else [])],
                    derived,
                )
            )
    _, lines, mailbox_derived = max(options, key=lambda option: option[0])
    return lines, mailbox_derived, same_full_name


def score_pair(
    a: PersonEvidence,
    b: PersonEvidence,
    tables: FrequencyTables,
    model: MatchModel = DEFAULT_MODEL,
) -> MatchResult:
    """Score two records. Pure, deterministic, symmetric."""
    email_line = _email_line(a, b, tables, model)
    context_people = _small_context(a, b, tables, model)
    phone_line = _phone_line(a, b, model)
    account_line = _account_line(a, b, model)
    city_line = _city_line(a, b, model, max(phone_line.weight, 0.0))
    name_lines, mailbox_derived, same_full_name = _name_lines(
        a,
        b,
        tables,
        model,
        context_people,
        # A name read off a mailbox repeats that mailbox — not the domain around it.
        _SharedEvidence(
            mailboxes=frozenset(_norm_set(a.emails) & _norm_set(b.emails)),
            numbers=frozenset(_numbers(a) & _numbers(b)),
            organisation_words=_organisation_words(a) | _organisation_words(b),
        ),
    )
    evidence = (*name_lines, email_line, phone_line, account_line, city_line)
    log_odds = math.log2(model.prior / (1.0 - model.prior)) + sum(line.weight for line in evidence)
    flags: list[str] = []
    if same_full_name:
        flags.append(EXACT_FULL_NAME_FLAG)
    if mailbox_derived:
        flags.append("mailbox_derived_name")
    if any(line.suppressed for line in evidence):
        flags.append("correlated_evidence_counted_once")
    return MatchResult(
        posterior=1.0 / (1.0 + 2.0**-log_odds),
        log_odds=log_odds,
        prior=model.prior,
        model_version=model.version,
        evidence=evidence,
        flags=tuple(flags),
    )


def looks_like_owner(
    owner: PersonEvidence,
    other: PersonEvidence,
    tables: FrequencyTables,
    model: MatchModel = DEFAULT_MODEL,
) -> bool:
    """Whether this "looks like you": the owner's name at a mail domain of the owner's own.

    Both halves are required. The name must be one the owner's record independently carries
    (exact, squashed, or a direct nickname with the same surname) — not one merely derived
    from one of the owner's mailboxes. And the other record must hold a mailbox at a
    NON-PUBLIC domain already on the owner's record: at a public provider the owner's name
    is a namesake, and the domain alone says nothing. Review only, never a merge.
    """
    if not work_domains(owner, tables, model) & work_domains(other, tables, model):
        return False
    owner_names = [
        parsed
        for parsed in (parse_name(n.value) for n in owner.names if not n.derived_from)
        if parsed is not None
    ]
    other_names = [p for p in (parse_name(n.value) for n in other.names) if p is not None]
    return any(
        compare_names(mine, theirs)[0] in {"exact_full_name", "nickname_exact_surname"}
        and not _title_level(mine, theirs)
        for mine in owner_names
        for theirs in other_names
    )
