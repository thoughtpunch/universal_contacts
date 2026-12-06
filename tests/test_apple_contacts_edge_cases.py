"""Edge-case behaviour of the Apple Contacts provider.

The macOS boundary is mocked two ways, never touching the real address book:
duck-typed ``SimpleNamespace`` cards fed through the ``_fetch_*`` seams, and a fake
``Contacts`` module in ``sys.modules`` for the permission / Me-card reads.
All names, emails and numbers are synthetic.
"""

from __future__ import annotations

import sys
import types
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from universal_contacts.providers.apple_contacts import (
    AppleContactsProvider,
    _classify_url,
    _labeled_values,
    _lookup_by_name,
)
from universal_contacts.schemas.directory import DirectoryCard, DirectoryUpsertSummary
from universal_contacts.schemas.errors import ProviderAuthError, ProviderUnavailableError
from universal_contacts.schemas.evidence import IdentitySignal, RelationshipEvidence
from universal_contacts.schemas.identity import IdentifierType
from universal_contacts.schemas.ids import CanonicalID
from universal_contacts.schemas.protocols import (
    DirectoryCardSink,
    PhoneEnrichmentSink,
    SourceRecordRetractor,
)
from universal_contacts.schemas.providers import ProviderStatus
from universal_contacts.testing.mocks import MockEvidenceSink

pytestmark = pytest.mark.unit

NOW = datetime(2026, 9, 5, 12, 0, tzinfo=UTC)


# ── duck-typed CNContact builders ────────────────────────────────────────────


def _lv(value: Any, label: str = "") -> SimpleNamespace:
    return SimpleNamespace(value=value, label=label)


def _phone(raw: str) -> SimpleNamespace:
    return SimpleNamespace(stringValue=raw)


def _card(identifier: str = "card-1", **fields: Any) -> SimpleNamespace:
    base: dict[str, Any] = {
        "identifier": identifier,
        "givenName": "",
        "middleName": "",
        "familyName": "",
        "nickname": "",
        "organizationName": "",
        "jobTitle": "",
        "departmentName": "",
        "emailAddresses": [],
        "phoneNumbers": [],
        "urlAddresses": [],
        "socialProfiles": [],
        "instantMessageAddresses": [],
        "contactRelations": [],
    }
    base.update(fields)
    return SimpleNamespace(**base)


def _rel(label: str, name: str | None) -> SimpleNamespace:
    return _lv(SimpleNamespace(name=name) if name is not None else None, label)


# ── fake sinks ───────────────────────────────────────────────────────────────


class IdentitySink:
    def __init__(
        self,
        ids: dict[tuple[IdentifierType, str], CanonicalID] | None = None,
        person: Any = None,
    ) -> None:
        self.calls: list[list[IdentitySignal]] = []
        self._ids = ids or {}
        self._person = person

    def assert_identities(self, signals: list[IdentitySignal]) -> list[CanonicalID]:
        self.calls.append(signals)
        return [CanonicalID.new() for _ in signals]

    def get_canonical_id_for_identifier(
        self, identifier_type: IdentifierType, value: str
    ) -> CanonicalID | None:
        return self._ids.get((identifier_type, value))

    def get_person(self, canonical_id: CanonicalID) -> Any:
        return self._person


class BareSink:
    """IdentitySink with no lookup methods at all."""

    def __init__(self) -> None:
        self.calls: list[list[IdentitySignal]] = []

    def assert_identities(self, signals: list[IdentitySignal]) -> list[CanonicalID]:
        self.calls.append(signals)
        return []


class EvidenceSink(MockEvidenceSink):
    @property
    def evidence(self) -> list[RelationshipEvidence]:
        return [e for batch in self.evidence_calls for e in batch]


class Retractor(SourceRecordRetractor):
    def __init__(self) -> None:
        self.seen: list[set[str]] = []

    def retract_absent_source_records(
        self, identifier_type: IdentifierType, seen: set[str], now: datetime
    ) -> int:
        self.seen.append(set(seen))
        return 2


class EnrichmentSink(PhoneEnrichmentSink):
    def __init__(self) -> None:
        self.numbers: list[str] = []

    def enqueue_enrichment(self, number: str, context: list[str], source: str) -> None:
        self.numbers.append(number)

    def is_enriched(self, number: str) -> bool:
        return False


class DirectorySink(DirectoryCardSink):
    def __init__(self) -> None:
        self.cards: list[DirectoryCard] = []
        self.retracted: list[set[str]] = []

    def upsert_directory_cards(
        self, cards: list[DirectoryCard], now: datetime
    ) -> DirectoryUpsertSummary:
        self.cards = list(cards)
        return DirectoryUpsertSummary(cards=len(cards), changed=len(cards), removed=0)

    def retract_absent_directory_cards(self, source: str, seen: set[str], now: datetime) -> int:
        self.retracted.append(set(seen))
        return 1

    def activate_relation_web(self, now: datetime) -> int:
        return 0


def _provider(
    contacts: list[Any], *, me: str | None = None, sink: Any = None, **kwargs: Any
) -> AppleContactsProvider:
    provider = AppleContactsProvider(identity_sink=sink or IdentitySink(), now=NOW, **kwargs)
    provider._check_permission = lambda: None  # type: ignore[method-assign]
    provider._fetch_raw_contacts = lambda: contacts  # type: ignore[method-assign]
    provider._fetch_me_identifier = lambda: me  # type: ignore[method-assign]
    return provider


def _signal(contact: Any) -> IdentitySignal | None:
    return AppleContactsProvider(identity_sink=IdentitySink(), now=NOW)._contact_to_signal(contact)


def _idents(signal: IdentitySignal | None) -> list[tuple[IdentifierType, str]]:
    assert signal is not None
    return [(i.identifier_type, i.value) for i in signal.identifiers]


# ── legacy (naive, no directory sink) sync ───────────────────────────────────


def test_legacy_sync_retracts_absent_cards_and_enqueues_phone_only() -> None:
    retractor = Retractor()
    enrichment = EnrichmentSink()
    sink = IdentitySink()
    contacts = [
        _card("card-1", givenName="Quillon", phoneNumbers=[_lv(_phone("+1 555 010 1234"))]),
        _card("", givenName="Nameless", emailAddresses=[_lv("nameless@example.com")]),
    ]
    health = _provider(
        contacts, sink=sink, source_record_retractor=retractor, enrichment_sink=enrichment
    ).sync()

    assert health.status is ProviderStatus.ready
    assert health.records_available == 2
    assert retractor.seen == [{"card-1"}]  # the blank card id is never reported as seen
    assert enrichment.numbers == ["+15550101234"]


def test_legacy_sync_with_empty_read_never_retracts() -> None:
    retractor = Retractor()
    sink = IdentitySink()
    health = _provider([], sink=sink, source_record_retractor=retractor).sync()
    assert health.records_available == 0
    assert retractor.seen == []
    assert sink.calls == []


# ── directory-mode sync ──────────────────────────────────────────────────────


def test_directory_sync_skips_unusable_cards_and_emits_relation_evidence() -> None:
    owner = CanonicalID.new()
    spouse = CanonicalID.new()
    sink = IdentitySink(
        ids={
            (IdentifierType.apple_contact_id, "me"): owner,
            (IdentifierType.apple_contact_id, "sp"): spouse,
        }
    )
    directory = DirectorySink()
    evidence = EvidenceSink()
    contacts = [
        _card("stub"),  # only an id, no name, no email → no signal, no card
        _card(
            "me",
            givenName="Pell",
            familyName="Ostrander",
            contactRelations=[_rel("spouse", "Vessa Ostrander"), _rel("friend", "")],
        ),
        _card("sp", givenName="Vessa", familyName="Ostrander"),
    ]
    health = _provider(
        contacts,
        me="me",
        sink=sink,
        directory_sink=directory,
        evidence_sink=evidence,
        owner_id=owner,
    ).sync()

    assert health.records_available == 2
    assert [c.card_id for c in directory.cards] == ["me", "sp"]
    me_card = directory.cards[0]
    assert [(r.label, r.name) for r in me_card.relations] == [("spouse", "Vessa Ostrander")]
    assert directory.retracted == [{"stub", "me", "sp"}]  # no retractor → card index only
    assert [(e.to_canonical_id, e.signal["subtype"]) for e in evidence.evidence] == [
        (spouse, "spouse")
    ]
    assert len(sink.calls) == 1 and sink.calls[0][0].is_self


def test_directory_sync_empty_read_retracts_nothing() -> None:
    directory = DirectorySink()
    retractor = Retractor()
    health = _provider([], directory_sink=directory, source_record_retractor=retractor).sync()
    assert health.records_available == 0
    assert directory.retracted == []
    assert retractor.seen == []


# ── relation evidence (_emit_contact_relations) ──────────────────────────────


def test_relation_evidence_cases() -> None:
    owner = CanonicalID.new()
    kin = CanonicalID.new()
    fan = CanonicalID.new()
    sink = IdentitySink(
        ids={
            (IdentifierType.apple_contact_id, "me"): owner,
            (IdentifierType.email, "kin@example.com"): kin,
            (IdentifierType.apple_contact_id, "fan"): fan,
            (IdentifierType.apple_contact_id, "fan2"): CanonicalID.new(),
        },
        person=SimpleNamespace(preferred_name="Pell Ostrander"),
    )
    evidence = EvidenceSink()
    contacts = [
        _card(
            "me",
            givenName="Pell",
            familyName="Ostrander",
            contactRelations=[
                _rel("", "Ignored Label"),  # no label → skipped
                _rel("brother", None),  # no relation object → no name → skipped
                _rel("sister", "Nobody Known"),  # unresolvable name → skipped
                _rel("partner", "Pell Ostrander"),  # names the owner themself → skipped
                _rel("_$!<Brother>!$_", "Corvin Q. Ostrander"),  # middle initial stripped
            ],
        ),
        # Resolved via email fallback (its card id is unknown); a mononym.
        _card(
            "kin-card",
            givenName="Corvin",
            familyName="Ostrander",
            emailAddresses=[_lv(""), _lv("other@example.com"), _lv("kin@example.com")],
        ),
        # Another card naming the owner → reverse (case 2) evidence.
        _card("fan", givenName="Mirela", contactRelations=[_rel("friend", "pell ostrander")]),
        # A card with no names at all still resolves (phase-1 full_name empty).
        _card("fan2", organizationName="Brindlewood"),
        # A card whose relations name a stranger and that resolves to nobody.
        _card("lost", givenName="Tamsin", contactRelations=[_rel("friend", "Someone Else")]),
    ]
    provider = _provider(contacts, sink=sink, evidence_sink=evidence, owner_id=owner)
    assert provider._emit_contact_relations(contacts) == 2
    assert [(e.to_canonical_id, e.signal["subtype"]) for e in evidence.evidence] == [
        (kin, "sibling"),
        (fan, "friend"),
    ]


@pytest.mark.parametrize("person", [None, SimpleNamespace(preferred_name="")])
def test_owner_without_usable_name_gets_no_reverse_evidence(person: Any) -> None:
    owner = CanonicalID.new()
    fan = CanonicalID.new()
    sink = IdentitySink(ids={(IdentifierType.apple_contact_id, "fan"): fan}, person=person)
    evidence = EvidenceSink()
    contacts = [_card("fan", givenName="Mirela", contactRelations=[_rel("friend", "")])]
    provider = _provider(contacts, sink=sink, evidence_sink=evidence, owner_id=owner)
    assert provider._emit_contact_relations(contacts) == 0
    assert evidence.evidence == []


def test_sink_without_lookup_methods_resolves_nothing() -> None:
    evidence = EvidenceSink()
    contacts = [_card("me", givenName="Pell", contactRelations=[_rel("spouse", "Vessa")])]
    provider = _provider(
        contacts, sink=BareSink(), evidence_sink=evidence, owner_id=CanonicalID.new()
    )
    assert provider._resolve_contact_canonical(contacts[0]) is None
    assert provider._emit_contact_relations(contacts) == 0


def test_resolve_contact_without_identifier_uses_email() -> None:
    target = CanonicalID.new()
    sink = IdentitySink(ids={(IdentifierType.email, "zq@example.com"): target})
    provider = _provider([], sink=sink)
    assert (
        provider._resolve_contact_canonical(_card("", emailAddresses=[_lv("zq@example.com")]))
        == target
    )
    assert (
        provider._resolve_contact_canonical(_card("", emailAddresses=[_lv("x@example.com")]))
        is None
    )


# ── _contact_to_signal field coverage ────────────────────────────────────────


def test_signal_collects_every_identifier_kind() -> None:
    profiles = [
        _lv(None),
        _lv(SimpleNamespace(service="GitHub", username="zorvath", urlString="")),
        _lv(SimpleNamespace(service="twitter", username="@zorvath", urlString="")),
        _lv(SimpleNamespace(service="instagram", username="@zq.pics", urlString="")),
        _lv(
            SimpleNamespace(service="linkedin", username="", urlString="https://linkedin.com/in/zq")
        ),
        _lv(SimpleNamespace(service="facebook", username="", urlString="https://facebook.com/zq")),
        _lv(
            SimpleNamespace(service="mastodon", username="", urlString="https://github.com/zq-alt")
        ),
        _lv(SimpleNamespace(service="flickr", username="zqphoto", urlString="")),
        _lv(SimpleNamespace(service="", username="orphan", urlString="")),  # dropped
        _lv(SimpleNamespace(service="github", username="", urlString="")),  # dropped
    ]
    ims = [
        _lv(None),
        _lv(SimpleNamespace(service="iMessage", username="zq@example.com")),
        _lv(SimpleNamespace(service="Skype", username="zq.skype")),
        _lv(SimpleNamespace(service="skype", username="")),  # dropped
    ]
    contact = _card(
        "card-z",
        givenName="Zorvath",
        middleName="Q",
        familyName="Quellin",
        emailAddresses=[_lv(""), _lv("zq@example.com")],
        phoneNumbers=[
            _lv(None),
            _lv(_phone("")),
            _lv(_phone("12")),
            _lv(_phone("+1 555 010 1299")),
        ],
        urlAddresses=[_lv(""), _lv("https://x.com/zorvath")],
        socialProfiles=profiles,
        instantMessageAddresses=ims,
        organizationName="  Brindlewood Labs ",
        jobTitle="Lead",
        departmentName=" Research ",
    )
    signal = _signal(contact)
    assert _idents(signal) == [
        (IdentifierType.apple_contact_id, "card-z"),
        (IdentifierType.email, "zq@example.com"),
        (IdentifierType.phone_e164, "+15550101299"),
        (IdentifierType.twitter_handle, "zorvath"),
        (IdentifierType.github_handle, "zorvath"),
        (IdentifierType.twitter_handle, "zorvath"),
        (IdentifierType.instagram_handle, "zq.pics"),
        (IdentifierType.linkedin_url, "https://linkedin.com/in/zq"),
        (IdentifierType.facebook_url, "https://facebook.com/zq"),
        (IdentifierType.github_handle, "zq-alt"),
        (IdentifierType.url, "flickr:zqphoto"),
        (IdentifierType.imessage_id, "zq@example.com"),
        (IdentifierType.imessage_handle, "skype:zq.skype"),
        (IdentifierType.org, "brindlewood labs"),
        (IdentifierType.job_title, "lead"),
        (IdentifierType.department, "research"),
    ]
    assert signal is not None and signal.display_name is not None
    assert signal.display_name.value == "Zorvath Q Quellin"


def test_phone_only_card_is_named_by_its_first_number() -> None:
    contact = _card(
        "card-p", phoneNumbers=[_lv(None), _lv(_phone("")), _lv(_phone("+1 555 010 1277"))]
    )
    signal = _signal(contact)
    assert signal is not None and signal.display_name is not None
    assert signal.display_name.value == "+1 555 010 1277"


def test_nameless_emailless_card_is_skipped() -> None:
    assert _signal(_card("card-x", phoneNumbers=[_lv(_phone(""))])) is None


def test_email_only_card_has_no_display_name() -> None:
    signal = _signal(_card("", emailAddresses=[_lv("anon@example.com")]))
    assert signal is not None
    assert signal.display_name is None


def test_card_with_no_identifiers_is_skipped() -> None:
    assert _signal(_card("", givenName="Ghost")) is None


# ── helpers ──────────────────────────────────────────────────────────────────


def test_labeled_values_tolerates_non_iterables() -> None:
    assert _labeled_values(SimpleNamespace(emailAddresses=5), "emailAddresses") == []
    assert _labeled_values(SimpleNamespace(), "emailAddresses") == []


def test_lookup_by_name_fallbacks() -> None:
    cid = CanonicalID.new()
    names = {"vessa ostrander": cid}
    assert _lookup_by_name(" Vessa Ostrander ", names) == cid
    assert _lookup_by_name("Vessa J. Ostrander", names) == cid  # initial stripped
    assert _lookup_by_name("Vessa Marie Ostrander", names) == cid  # first + last
    assert _lookup_by_name("Vessa J. Quill", names) is None  # stripped key misses too
    assert _lookup_by_name("Vessa", names) is None
    assert _lookup_by_name("J", names) is None  # every part is an initial


def test_lookup_by_name_strips_dotted_middle_initial() -> None:
    """A dotted initial ("J.") is stripped, as documented, not only a bare one ("J").

    First+last cannot rescue this case: the card's name keeps a second given name.
    """
    cid = CanonicalID.new()
    names = {"mira ann quellin": cid}
    assert _lookup_by_name("Mira J Ann Quellin", names) == cid
    assert _lookup_by_name("Mira J. Ann Quellin", names) == cid


def test_classify_url_edge_cases() -> None:
    assert _classify_url("https://fb.com/zq") == (IdentifierType.facebook_url, "https://fb.com/zq")
    assert _classify_url("https://instagram.com/p/abc") == (
        IdentifierType.url,
        "https://instagram.com/p/abc",
    )
    assert _classify_url("https://github.com/orgs/acme") == (
        IdentifierType.url,
        "https://github.com/orgs/acme",
    )
    # urlparse raises ValueError on a malformed IPv6 host → treated as a plain URL.
    assert _classify_url("https://[x.com/zq") == (IdentifierType.url, "https://[x.com/zq")


# ── macOS boundary via a fake Contacts module ────────────────────────────────


def _fake_contacts(
    monkeypatch: pytest.MonkeyPatch, *, status: int = 3, me: Any = None
) -> types.ModuleType:
    module = types.ModuleType("Contacts")

    class _Store:
        @staticmethod
        def authorizationStatusForEntityType_(entity: int) -> int:
            return status

        @classmethod
        def alloc(cls) -> _Store:
            return cls()

        def init(self) -> _Store:
            return self

        def unifiedMeContactWithKeysToFetch_error_(self, keys: list[str], err: Any) -> Any:
            assert keys == ["CNContactIdentifierKey"]
            return me, None

    module.CNContactStore = _Store  # type: ignore[attr-defined]
    module.CNContactIdentifierKey = "CNContactIdentifierKey"  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "Contacts", module)
    return module


def _bare_provider() -> AppleContactsProvider:
    return AppleContactsProvider(identity_sink=IdentitySink(), now=NOW)


def test_check_permission_authorized_passes(monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_contacts(monkeypatch, status=3)
    assert _bare_provider()._check_permission() is None


@pytest.mark.parametrize(
    ("status", "message"), [(0, "not yet granted"), (1, "denied"), (2, "denied")]
)
def test_check_permission_rejects_unauthorized(
    monkeypatch: pytest.MonkeyPatch, status: int, message: str
) -> None:
    _fake_contacts(monkeypatch, status=status)
    with pytest.raises(ProviderAuthError, match=message):
        _bare_provider()._check_permission()


def test_check_permission_without_pyobjc(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "Contacts", None)  # makes `import Contacts` raise
    with pytest.raises(ProviderUnavailableError, match="pyobjc-framework-Contacts"):
        _bare_provider()._check_permission()


@pytest.mark.parametrize(
    ("me", "expected"),
    [
        (None, None),
        (SimpleNamespace(identifier=lambda: "ME-CARD"), "ME-CARD"),
        (SimpleNamespace(identifier=lambda: ""), None),
    ],
)
def test_fetch_me_identifier(
    monkeypatch: pytest.MonkeyPatch, me: Any, expected: str | None
) -> None:
    _fake_contacts(monkeypatch, me=me)
    assert _bare_provider()._fetch_me_identifier() == expected
