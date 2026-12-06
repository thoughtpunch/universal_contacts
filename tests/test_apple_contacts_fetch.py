"""Boundary tests for AppleContactsProvider._fetch_raw_contacts (block-free container fetch).

The other contacts tests monkeypatch `_fetch_raw_contacts` away; these exercise it against a fake
`Contacts` module so the PyObjC (result, error) tuple contract, per-container iteration, dedupe,
and the fail-closed rule are covered without pyobjc. Fail-closed matters because the caller treats
the result as a COMPLETE read and retracts every absent card id (ERASE-005).
"""

from __future__ import annotations

import sys
import types
from datetime import UTC, datetime
from typing import Any, ClassVar

import pytest

from universal_contacts.providers.apple_contacts import AppleContactsProvider
from universal_contacts.schemas.errors import ProviderUnavailableError
from universal_contacts.testing.mocks import MockIdentitySink

NOW = datetime(2026, 10, 18, 12, 0, tzinfo=UTC)


class _FakeContact:
    def __init__(self, identifier: str) -> None:
        self._identifier = identifier

    def identifier(self) -> str:
        return self._identifier


class _FakeContainer:
    def __init__(self, identifier: str) -> None:
        self._identifier = identifier

    def identifier(self) -> str:
        return self._identifier


class _FakeStore:
    """Per-container results: a list of contacts, or None to simulate an NSError."""

    containers: ClassVar[list[_FakeContainer] | None] = []
    batches: ClassVar[dict[str, list[_FakeContact] | None]] = {}

    @classmethod
    def alloc(cls) -> type[_FakeStore]:
        return cls

    @classmethod
    def init(cls) -> type[_FakeStore]:
        return cls

    @classmethod
    def containersMatchingPredicate_error_(cls, predicate: Any, error: Any) -> tuple[Any, Any]:
        if cls.containers is None:
            return None, "NSError(containers)"
        return list(cls.containers), None

    @classmethod
    def unifiedContactsMatchingPredicate_keysToFetch_error_(
        cls, predicate: str, keys: list[str], error: Any
    ) -> tuple[Any, Any]:
        batch = cls.batches.get(predicate)
        if batch is None:
            return None, f"NSError({predicate})"
        return list(batch), None


@pytest.fixture
def fake_contacts(monkeypatch: pytest.MonkeyPatch) -> type[_FakeStore]:
    module = types.ModuleType("Contacts")
    for name in (
        "CNContactIdentifierKey",
        "CNContactNamePrefixKey",
        "CNContactGivenNameKey",
        "CNContactMiddleNameKey",
        "CNContactFamilyNameKey",
        "CNContactPreviousFamilyNameKey",
        "CNContactNameSuffixKey",
        "CNContactNicknameKey",
        "CNContactPhoneticGivenNameKey",
        "CNContactPhoneticMiddleNameKey",
        "CNContactPhoneticFamilyNameKey",
        "CNContactOrganizationNameKey",
        "CNContactDepartmentNameKey",
        "CNContactJobTitleKey",
        "CNContactEmailAddressesKey",
        "CNContactPhoneNumbersKey",
        "CNContactUrlAddressesKey",
        "CNContactSocialProfilesKey",
        "CNContactInstantMessageAddressesKey",
        "CNContactPostalAddressesKey",
        "CNContactBirthdayKey",
        "CNContactNonGregorianBirthdayKey",
        "CNContactDatesKey",
        "CNContactRelationsKey",
        "CNContactNoteKey",
    ):
        setattr(module, name, name)

    class _CNContact:
        @staticmethod
        def predicateForContactsInContainerWithIdentifier_(container_id: str) -> str:
            return container_id

    module.CNContact = _CNContact  # type: ignore[attr-defined]
    module.CNContactStore = _FakeStore  # type: ignore[attr-defined]
    # Any other key name the provider asks for resolves to its own name.
    module.__getattr__ = lambda name: name  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "Contacts", module)
    _FakeStore.containers = []
    _FakeStore.batches = {}
    return _FakeStore


def _provider() -> AppleContactsProvider:
    return AppleContactsProvider(identity_sink=MockIdentitySink(), now=NOW)


def _ids(contacts: list[Any]) -> list[str]:
    return [c.identifier() for c in contacts]


def test_fetches_every_container(fake_contacts: type[_FakeStore]) -> None:
    fake_contacts.containers = [_FakeContainer("icloud"), _FakeContainer("google")]
    fake_contacts.batches = {
        "icloud": [_FakeContact("a"), _FakeContact("b")],
        "google": [_FakeContact("c")],
    }
    assert _ids(_provider()._fetch_raw_contacts()) == ["a", "b", "c"]


def test_unified_contact_in_two_containers_is_returned_once(
    fake_contacts: type[_FakeStore],
) -> None:
    fake_contacts.containers = [_FakeContainer("icloud"), _FakeContainer("google")]
    fake_contacts.batches = {
        "icloud": [_FakeContact("shared"), _FakeContact("a")],
        "google": [_FakeContact("shared")],
    }
    assert _ids(_provider()._fetch_raw_contacts()) == ["shared", "a"]


def test_empty_containers_yield_empty_list(fake_contacts: type[_FakeStore]) -> None:
    fake_contacts.containers = [_FakeContainer("icloud")]
    fake_contacts.batches = {"icloud": []}
    assert _provider()._fetch_raw_contacts() == []


def test_no_containers_yield_empty_list(fake_contacts: type[_FakeStore]) -> None:
    fake_contacts.containers = []
    assert _provider()._fetch_raw_contacts() == []


def test_container_listing_error_raises(fake_contacts: type[_FakeStore]) -> None:
    fake_contacts.containers = None
    with pytest.raises(ProviderUnavailableError):
        _provider()._fetch_raw_contacts()


def test_one_failed_container_raises_instead_of_partial_snapshot(
    fake_contacts: type[_FakeStore],
) -> None:
    fake_contacts.containers = [_FakeContainer("icloud"), _FakeContainer("google")]
    fake_contacts.batches = {"icloud": [_FakeContact("a")], "google": None}
    with pytest.raises(ProviderUnavailableError):
        _provider()._fetch_raw_contacts()
