"""Unit tests for AppleContactsProvider.

pyobjc is NOT imported in these tests. CNContact objects are replaced with
plain dataclasses that duck-type the same interface. The macOS API boundary
(_check_permission and _fetch_raw_contacts) is monkeypatched.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime

import pytest

from universal_contacts.providers.apple_contacts import (
    AppleContactsProvider,
    _classify_url,
    _map_apple_label_to_subtype,
)
from universal_contacts.schemas.errors import ProviderAuthError, ProviderUnavailableError
from universal_contacts.schemas.evidence import EvidenceType
from universal_contacts.schemas.identity import IdentifierType
from universal_contacts.schemas.ids import CanonicalID
from universal_contacts.schemas.providers import ProviderStatus
from universal_contacts.testing.mocks import MockEvidenceSink, MockIdentitySink

NOW = datetime(2024, 1, 15, 12, 0, 0, tzinfo=UTC)


# ---------------------------------------------------------------------------
# Mock CNContact objects -- duck-type the pyobjc interface
# ---------------------------------------------------------------------------


@dataclass
class MockLabeledValue:
    """Mock CNLabeledValue."""

    _value: object

    def value(self) -> object:
        return self._value


@dataclass
class MockPhoneNumber:
    """Mock CNPhoneNumber."""

    _string_value: str

    def stringValue(self) -> str:
        return self._string_value


@dataclass
class MockContact:
    """Mock CNContact with plain Python attributes."""

    _identifier: str
    _given_name: str = ""
    _family_name: str = ""
    _organization_name: str = ""
    _email_addresses: list[MockLabeledValue] = field(default_factory=list)
    _phone_numbers: list[MockLabeledValue] = field(default_factory=list)

    def identifier(self) -> str:
        return self._identifier

    def givenName(self) -> str:
        return self._given_name

    def familyName(self) -> str:
        return self._family_name

    def organizationName(self) -> str:
        return self._organization_name

    def emailAddresses(self) -> list[MockLabeledValue]:
        return self._email_addresses

    def phoneNumbers(self) -> list[MockLabeledValue]:
        return self._phone_numbers


def make_provider(contacts: list[MockContact]) -> tuple[AppleContactsProvider, MockIdentitySink]:
    """Build a provider wired to a MockIdentitySink with mocked boundaries."""
    sink = MockIdentitySink()
    provider = AppleContactsProvider(identity_sink=sink, now=NOW)
    provider._check_permission = lambda: None  # type: ignore[method-assign]
    provider._fetch_raw_contacts = lambda: contacts  # type: ignore[method-assign]
    # Hermetic: never ask the real macOS Contacts store for the owner's Me card.
    provider._fetch_me_identifier = lambda: None  # type: ignore[method-assign]
    return provider, sink


# ---------------------------------------------------------------------------
# 6.8 One signal per contact
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_emits_one_signal_per_contact() -> None:
    contacts = [
        MockContact(
            _identifier=f"id-{i}",
            _given_name=f"Person{i}",
            _email_addresses=[MockLabeledValue(f"person{i}@example.com")],
        )
        for i in range(5)
    ]
    provider, sink = make_provider(contacts)
    health = provider.sync()

    assert health.records_available == 5
    assert health.status == ProviderStatus.ready
    assert len(sink.all_signals) == 5


@pytest.mark.unit
def test_contact_with_no_identifiers_is_skipped() -> None:
    """A contact with no email/phone/id produces no signal."""
    contacts = [MockContact(_identifier="")]  # empty identifier, no emails/phones
    provider, sink = make_provider(contacts)
    provider.sync()
    assert len(sink.all_signals) == 0


# ---------------------------------------------------------------------------
# 6.9 Multiple emails → one signal with all email identifiers
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_contact_with_multiple_emails_produces_one_signal() -> None:
    contact = MockContact(
        _identifier="alice-id",
        _given_name="Alice",
        _email_addresses=[
            MockLabeledValue("alice@work.com"),
            MockLabeledValue("alice@personal.com"),
        ],
    )
    provider, sink = make_provider([contact])
    provider.sync()

    assert len(sink.all_signals) == 1
    signal = sink.all_signals[0]

    email_identifiers = [i for i in signal.identifiers if i.identifier_type == IdentifierType.email]
    assert len(email_identifiers) == 2
    values = {i.value for i in email_identifiers}
    assert values == {"alice@work.com", "alice@personal.com"}


@pytest.mark.unit
def test_contact_includes_apple_contact_id() -> None:
    contact = MockContact(
        _identifier="abc-123",
        _email_addresses=[MockLabeledValue("test@example.com")],
    )
    provider, sink = make_provider([contact])
    provider.sync()

    signal = sink.all_signals[0]
    contact_id_idents = [
        i for i in signal.identifiers if i.identifier_type == IdentifierType.apple_contact_id
    ]
    assert len(contact_id_idents) == 1
    assert contact_id_idents[0].value == "abc-123"


@pytest.mark.unit
def test_contact_phone_number_included() -> None:
    phone = MockLabeledValue(MockPhoneNumber("+14155550100"))
    contact = MockContact(
        _identifier="bob-id",
        _phone_numbers=[phone],
    )
    provider, sink = make_provider([contact])
    provider.sync()

    signal = sink.all_signals[0]
    phone_idents = [i for i in signal.identifiers if i.identifier_type == IdentifierType.phone_e164]
    assert len(phone_idents) == 1
    assert phone_idents[0].value == "+14155550100"


@pytest.mark.unit
def test_signal_source_is_apple_contacts() -> None:
    contact = MockContact(
        _identifier="id-1",
        _email_addresses=[MockLabeledValue("test@example.com")],
    )
    provider, sink = make_provider([contact])
    provider.sync()

    signal = sink.all_signals[0]
    assert signal.source == "apple_contacts"
    for ident in signal.identifiers:
        assert ident.source == "apple_contacts"


# ---------------------------------------------------------------------------
# 6.10 Permission denied raises ProviderAuthError
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_permission_denied_raises_provider_auth_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sink = MockIdentitySink()
    provider = AppleContactsProvider(identity_sink=sink, now=NOW)

    def denied() -> None:
        raise ProviderAuthError(
            "Contacts access denied.",
            details={
                "user_action": (
                    "Grant Contacts access in System Settings → Privacy & Security → Contacts"
                ),
            },
        )

    provider._check_permission = denied  # type: ignore[method-assign]

    with pytest.raises(ProviderAuthError) as exc_info:
        provider.sync()

    assert "System Settings" in str(exc_info.value.details.get("user_action", ""))


@pytest.mark.unit
def test_pyobjc_not_installed_raises_provider_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sink = MockIdentitySink()
    provider = AppleContactsProvider(identity_sink=sink, now=NOW)

    def unavailable() -> None:
        raise ProviderUnavailableError("pyobjc not installed")

    provider._check_permission = unavailable  # type: ignore[method-assign]

    with pytest.raises(ProviderUnavailableError):
        provider.sync()


# ---------------------------------------------------------------------------
# _classify_url -- URL → (IdentifierType, canonical_value)
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_classify_url_linkedin() -> None:
    itype, val = _classify_url("https://www.linkedin.com/in/aliceexample")
    assert itype == IdentifierType.linkedin_url
    assert "linkedin.com" in val


@pytest.mark.unit
def test_classify_url_facebook() -> None:
    itype, _val = _classify_url("https://www.facebook.com/alice.example")
    assert itype == IdentifierType.facebook_url


@pytest.mark.unit
def test_classify_url_twitter_extracts_handle() -> None:
    itype, val = _classify_url("http://twitter.com/andrewhoule")
    assert itype == IdentifierType.twitter_handle
    assert val == "andrewhoule"


@pytest.mark.unit
def test_classify_url_twitter_https() -> None:
    itype, val = _classify_url("https://twitter.com/aliceexample")
    assert itype == IdentifierType.twitter_handle
    assert val == "aliceexample"


@pytest.mark.unit
def test_classify_url_x_com_extracts_handle() -> None:
    itype, val = _classify_url("https://x.com/andrewhoule")
    assert itype == IdentifierType.twitter_handle
    assert val == "andrewhoule"


@pytest.mark.unit
def test_classify_url_instagram_extracts_handle() -> None:
    itype, val = _classify_url("https://instagram.com/username")
    assert itype == IdentifierType.instagram_handle
    assert val == "username"


@pytest.mark.unit
def test_classify_url_github_extracts_handle() -> None:
    itype, val = _classify_url("https://github.com/aliceexample")
    assert itype == IdentifierType.github_handle
    assert val == "aliceexample"


@pytest.mark.unit
def test_classify_url_twitter_special_paths_fall_through() -> None:
    itype, _ = _classify_url("https://twitter.com/intent/tweet")
    assert itype == IdentifierType.url


@pytest.mark.unit
def test_classify_url_unknown_falls_back_to_url() -> None:
    itype, val = _classify_url("https://example.com/page")
    assert itype == IdentifierType.url
    assert val == "https://example.com/page"


# ---------------------------------------------------------------------------
# Tasks 5.7-5.10 -- contactRelations → RelationshipEvidence emission
# ---------------------------------------------------------------------------


@dataclass
class MockContactRelationName:
    """Mock CNContactRelation -- the .value() of a CNLabeledValue<CNContactRelation>."""

    _name: str

    def name(self) -> str:
        return self._name


@dataclass
class MockContactRelation:
    """Mock CNLabeledValue<CNContactRelation>.

    In real Apple Contacts: labeled_value.label() → label string,
    labeled_value.value() → CNContactRelation whose .name() is the person's name.
    """

    _label: str
    _related_name: str = ""  # display name of the related person

    def label(self) -> str:
        return self._label

    def value(self) -> MockContactRelationName:
        return MockContactRelationName(self._related_name)


@dataclass
class MockContactWithRelations:
    """Mock CNContact with contactRelations support."""

    _identifier: str
    _given_name: str = ""
    _family_name: str = ""
    _email_addresses: list[MockLabeledValue] = field(default_factory=list)
    _phone_numbers: list[MockLabeledValue] = field(default_factory=list)
    _contact_relations: list[MockContactRelation] = field(default_factory=list)

    def identifier(self) -> str:
        return self._identifier

    def givenName(self) -> str:
        return self._given_name

    def familyName(self) -> str:
        return self._family_name

    def organizationName(self) -> str:
        return ""

    def emailAddresses(self) -> list[MockLabeledValue]:
        return self._email_addresses

    def phoneNumbers(self) -> list[MockLabeledValue]:
        return self._phone_numbers

    def contactRelations(self) -> list[MockContactRelation]:
        return self._contact_relations


class MockIdentitySinkWithLookup(MockIdentitySink):
    """MockIdentitySink that also supports get_canonical_id_for_identifier and get_person.

    Pre-seeds email/apple_contact_id → canonical_id mappings for test contacts.
    """

    def __init__(
        self,
        email_to_canonical: dict[str, CanonicalID] | None = None,
        contact_id_to_canonical: dict[str, CanonicalID] | None = None,
    ) -> None:
        super().__init__()
        self._email_map: dict[str, CanonicalID] = email_to_canonical or {}
        self._contact_id_map: dict[str, CanonicalID] = contact_id_to_canonical or {}

    def get_canonical_id_for_identifier(
        self, identifier_type: object, value: str
    ) -> CanonicalID | None:
        from universal_contacts.schemas.identity import IdentifierType as IT

        if identifier_type == IT.email:
            return self._email_map.get(value)
        if identifier_type == IT.apple_contact_id:
            return self._contact_id_map.get(value)
        return None


def make_relation_provider(
    contacts: list[MockContactWithRelations],
    owner_id: CanonicalID | None = None,
    email_to_canonical: dict[str, CanonicalID] | None = None,
    contact_id_to_canonical: dict[str, CanonicalID] | None = None,
) -> tuple[AppleContactsProvider, MockIdentitySinkWithLookup, MockEvidenceSink]:
    sink = MockIdentitySinkWithLookup(
        email_to_canonical=email_to_canonical or {},
        contact_id_to_canonical=contact_id_to_canonical or {},
    )
    evidence_sink = MockEvidenceSink()
    provider = AppleContactsProvider(
        identity_sink=sink,
        now=NOW,
        evidence_sink=evidence_sink,
        owner_id=owner_id,
    )
    provider._check_permission = lambda: None  # type: ignore[method-assign]
    provider._fetch_raw_contacts = lambda: contacts  # type: ignore[method-assign]
    provider._fetch_me_identifier = lambda: None  # type: ignore[method-assign]
    return provider, sink, evidence_sink


@pytest.mark.unit
def test_contact_with_spouse_relation_emits_contact_relation_evidence() -> None:
    """Owner's card has contactRelations=[spouse→Spouse Example]; emits contact_relation evidence.

    In Apple Contacts, the OWNER's contact card stores relationships to others
    (e.g. "my spouse is Spouse Example"). The provider must:
    1. Detect owner's card (resolves to owner_id)
    2. Build name→canonical map from all contacts
    3. Resolve the named person in the relation and emit owner→spouse evidence
    """
    owner = CanonicalID.new()
    spouse_canonical = CanonicalID.new()

    # Owner's contact card -- has a contactRelation pointing to the spouse by name
    owner_contact = MockContactWithRelations(
        _identifier="owner-contact-id",
        _given_name="Alice",
        _family_name="Example",
        _email_addresses=[MockLabeledValue("alice@example.com")],
        _contact_relations=[
            MockContactRelation(_label="spouse", _related_name="Spouse Example"),
        ],
    )
    # Spouse's contact card -- no contactRelations; resolved by apple_contact_id
    spouse_contact = MockContactWithRelations(
        _identifier="spouse-id",
        _given_name="Spouse",
        _family_name="Example",
        _email_addresses=[MockLabeledValue("spouse@example.com")],
        _contact_relations=[],
    )
    provider, _, evidence_sink = make_relation_provider(
        [owner_contact, spouse_contact],
        owner_id=owner,
        contact_id_to_canonical={
            "owner-contact-id": owner,
            "spouse-id": spouse_canonical,
        },
    )
    provider.sync()

    all_evidence = [ev for batch in evidence_sink.evidence_calls for ev in batch]
    contact_relation_ev = [
        e for e in all_evidence if e.evidence_type == EvidenceType.contact_relation
    ]
    assert len(contact_relation_ev) == 1
    ev = contact_relation_ev[0]
    assert ev.signal["subtype"] == "spouse"
    assert ev.signal["apple_label"] == "spouse"
    assert ev.to_canonical_id == spouse_canonical
    assert ev.from_canonical_id == owner


@pytest.mark.unit
def test_contact_with_no_relations_emits_no_contact_relation_evidence() -> None:
    """Contact with no contactRelations emits no contact_relation evidence (task 5.8)."""
    owner = CanonicalID.new()
    contact = MockContactWithRelations(
        _identifier="lucy-id",
        _given_name="Lucy",
        _family_name="Arnold",
        _email_addresses=[MockLabeledValue("lucy@example.com")],
        _contact_relations=[],
    )
    provider, _, evidence_sink = make_relation_provider([contact], owner_id=owner)
    provider.sync()

    all_evidence = [ev for batch in evidence_sink.evidence_calls for ev in batch]
    contact_relation_ev = [
        e for e in all_evidence if e.evidence_type == EvidenceType.contact_relation
    ]
    assert len(contact_relation_ev) == 0


@pytest.mark.unit
def test_evidence_sink_none_skips_emission_without_error() -> None:
    """evidence_sink=None skips contactRelations emission without raising (task 5.9)."""
    contact = MockContactWithRelations(
        _identifier="spouse-id",
        _given_name="Spouse",
        _email_addresses=[MockLabeledValue("k@example.com")],
        _contact_relations=[MockContactRelation("spouse")],
    )
    sink = MockIdentitySink()
    provider = AppleContactsProvider(identity_sink=sink, now=NOW)  # no evidence_sink
    provider._check_permission = lambda: None  # type: ignore[method-assign]
    provider._fetch_raw_contacts = lambda: [contact]  # type: ignore[method-assign]
    provider._fetch_me_identifier = lambda: None  # type: ignore[method-assign]
    # Must not raise
    provider.sync()
    assert len(sink.all_signals) == 1


@pytest.mark.unit
def test_unknown_apple_label_maps_to_known_contact() -> None:
    """Unknown Apple label maps to 'known_contact' (task 5.10)."""
    assert _map_apple_label_to_subtype("accountant") == "known_contact"
    assert _map_apple_label_to_subtype("boss") == "known_contact"
    assert _map_apple_label_to_subtype("spouse") == "spouse"
    assert _map_apple_label_to_subtype("_$!<son>!$_") == "child"


# ---------------------------------------------------------------------------
# Tasks 6.5-6.7: org field extraction into identifiers
# ---------------------------------------------------------------------------


@dataclass
class MockContactWithOrg:
    """MockContact extended with org/job_title/department fields."""

    _identifier: str
    _given_name: str = ""
    _family_name: str = ""
    _organization_name: str = ""
    _job_title: str = ""
    _department_name: str = ""
    _email_addresses: list[MockLabeledValue] = field(default_factory=list)
    _phone_numbers: list = field(default_factory=list)

    def identifier(self) -> str:
        return self._identifier

    def givenName(self) -> str:
        return self._given_name

    def familyName(self) -> str:
        return self._family_name

    def organizationName(self) -> str:
        return self._organization_name

    def jobTitle(self) -> str:
        return self._job_title

    def departmentName(self) -> str:
        return self._department_name

    def emailAddresses(self) -> list[MockLabeledValue]:
        return self._email_addresses

    def phoneNumbers(self) -> list:
        return self._phone_numbers


def _make_org_provider(contacts: list) -> tuple[AppleContactsProvider, MockIdentitySink]:
    sink = MockIdentitySink()
    provider = AppleContactsProvider(identity_sink=sink, now=NOW)
    provider._check_permission = lambda: None  # type: ignore[method-assign]
    provider._fetch_raw_contacts = lambda: contacts  # type: ignore[method-assign]
    provider._fetch_me_identifier = lambda: None  # type: ignore[method-assign]
    return provider, sink


@pytest.mark.unit
def test_org_identifier_stored_when_organization_name_set() -> None:
    """Contact with organizationName → 'org' identifier in signal (task 6.5)."""
    contact = MockContactWithOrg(
        _identifier="bob-id",
        _given_name="Bob",
        _family_name="Colleague",
        _organization_name="Northwind AI",
        _email_addresses=[MockLabeledValue("bob@northwindai.example.com")],
    )
    provider, sink = _make_org_provider([contact])
    provider.sync()

    assert len(sink.all_signals) == 1
    signal = sink.all_signals[0]
    org_ids = [i for i in signal.identifiers if i.identifier_type == IdentifierType.org]
    assert len(org_ids) == 1
    assert org_ids[0].value == "northwind ai"


@pytest.mark.unit
def test_job_title_identifier_stored() -> None:
    """Contact with jobTitle → 'job_title' identifier in signal (task 6.6)."""
    contact = MockContactWithOrg(
        _identifier="mom-id",
        _given_name="Carol",
        _family_name="Parent",
        _job_title="Mom",
        _email_addresses=[MockLabeledValue("carol@example.com")],
    )
    provider, sink = _make_org_provider([contact])
    provider.sync()

    signal = sink.all_signals[0]
    jt_ids = [i for i in signal.identifiers if i.identifier_type == IdentifierType.job_title]
    assert len(jt_ids) == 1
    assert jt_ids[0].value == "mom"


@pytest.mark.unit
def test_empty_org_name_produces_no_org_identifier() -> None:
    """Contact with empty organizationName → no 'org' identifier written (task 6.7)."""
    contact = MockContactWithOrg(
        _identifier="dave-id",
        _given_name="Dave",
        _family_name="Example",
        _organization_name="",
        _email_addresses=[MockLabeledValue("dave@example.com")],
    )
    provider, sink = _make_org_provider([contact])
    provider.sync()

    signal = sink.all_signals[0]
    org_ids = [i for i in signal.identifiers if i.identifier_type == IdentifierType.org]
    assert len(org_ids) == 0


# ── daemon-tcc-request-guard §2: the daemon gates on STATUS only, never calls requestAccess ───────


@pytest.mark.unit
def test_not_determined_status_gates_without_requesting(monkeypatch) -> None:
    """(a) Unit (RZI-007): a not-determined status raises typed and MUST NOT call the SDK
    requestAccess. The daemon runs in the background, where a requestAccess auto-denies and
    stickily poisons the TCC state — only the foreground host may request. not-determined is
    honestly surfaced (the host still prompts), never coerced into a background request."""
    import sys
    from unittest.mock import MagicMock

    from universal_contacts.providers.apple_contacts import AppleContactsProvider
    from universal_contacts.schemas.errors import ProviderAuthError

    fake = MagicMock()
    fake.CNContactStore.authorizationStatusForEntityType_.return_value = 0  # notDetermined
    store = fake.CNContactStore.alloc.return_value.init.return_value

    provider = AppleContactsProvider.__new__(AppleContactsProvider)
    monkeypatch.setitem(sys.modules, "Contacts", fake)
    with pytest.raises(ProviderAuthError):
        provider._check_permission()

    store.requestAccessForEntityType_completionHandler_.assert_not_called()


@pytest.mark.unit
def test_denied_status_gates_the_read_without_requesting(monkeypatch) -> None:
    """(c) Guard: a real denied answer raises typed and never re-prompts."""
    import sys
    from unittest.mock import MagicMock

    from universal_contacts.providers.apple_contacts import AppleContactsProvider
    from universal_contacts.schemas.errors import ProviderAuthError

    fake = MagicMock()
    fake.CNContactStore.authorizationStatusForEntityType_.return_value = 2  # denied

    provider = AppleContactsProvider.__new__(AppleContactsProvider)
    monkeypatch.setitem(sys.modules, "Contacts", fake)
    with pytest.raises(ProviderAuthError):
        provider._check_permission()

    store = fake.CNContactStore.alloc.return_value.init.return_value
    store.requestAccessForEntityType_completionHandler_.assert_not_called()


@pytest.mark.real_data
def test_status_gate_real_authorization_path() -> None:
    """(b) Real: the live CNContactStore authorization-STATUS path returns a definitive verdict.

    On a granted machine `_check_permission` passes; on a not-granted one it raises typed —
    the daemon reads status only and never calls requestAccess (foreground host owns requests).
    Marked `real_data` (the registered, `--real-data`-gated tier) so it NEVER runs in the default
    suite — the review-reproduced `objc._objc` reload crash came from this live pyobjc import
    sharing a worker with the sys.modules-mocked Contacts tests.
    """
    import contextlib

    from universal_contacts.providers.apple_contacts import AppleContactsProvider
    from universal_contacts.schemas.errors import ProviderAuthError, ProviderUnavailableError

    provider = AppleContactsProvider.__new__(AppleContactsProvider)
    # A typed gate is a valid real outcome; a crash/bare None is not.
    with contextlib.suppress(ProviderAuthError, ProviderUnavailableError):
        provider._check_permission()
