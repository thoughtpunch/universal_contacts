"""macos-permission-attribution §1: permission-denied reads are typed holds, never bare None."""

from __future__ import annotations

import sys
from datetime import UTC, datetime
from unittest.mock import MagicMock

import pytest

from universal_contacts.bootstrap.macos_reader import MacOSSignalReader
from universal_contacts.bootstrap.signals import HeldOwnerSignal

pytestmark = pytest.mark.unit

NOW = datetime(2026, 7, 7, 12, 0, tzinfo=UTC)

# The roz-people conftest autouse-stubs every reader method (environment isolation); capture the
# REAL implementations at import time (same pattern as test_bootstrap._ORIG_READ_ID_FULLNAME).
_ORIG_READ_ACCOUNTS_DB = MacOSSignalReader.read_accounts_db
_ORIG_READ_CONTACTS_ME = MacOSSignalReader.read_contacts_me


def test_fda_denied_accounts_db_is_held_not_none(tmp_path, monkeypatch) -> None:
    """An unreadable Accounts dir (the no-FDA tell) emits a typed hold with the FDA remediation."""
    reader = MacOSSignalReader()
    fake_home = tmp_path
    (fake_home / "Library").mkdir()
    # Accounts dir exists but is unreadable → permission-denied, not source-absent.
    accounts = fake_home / "Library" / "Accounts"
    accounts.mkdir()
    monkeypatch.setattr("pathlib.Path.home", staticmethod(lambda: fake_home))
    monkeypatch.setattr("universal_contacts.bootstrap.macos_reader.os.access", lambda p, mode: False)

    signal = _ORIG_READ_ACCOUNTS_DB(reader)

    assert signal is None
    held = reader.drain_held()
    assert [h.source for h in held] == ["accounts_db"]
    assert held[0].reason == "full_disk_access_denied"
    assert "Full Disk Access" in held[0].remediation and "Roselyn" in held[0].remediation
    assert reader.drain_held() == []  # drained


def test_non_macos_home_is_plain_none_no_hold(tmp_path, monkeypatch) -> None:
    """No ~/Library at all (not a macOS home) is source-absent — None WITHOUT a hold."""
    reader = MacOSSignalReader()
    monkeypatch.setattr("pathlib.Path.home", staticmethod(lambda: tmp_path))

    assert _ORIG_READ_ACCOUNTS_DB(reader) is None
    assert reader.drain_held() == []


def test_invisible_accounts_dir_under_real_library_is_the_fda_tell(tmp_path, monkeypatch) -> None:
    """~/Library present but Accounts invisible (the TCC behavior) → held as FDA-denied."""
    reader = MacOSSignalReader()
    (tmp_path / "Library").mkdir()  # Library visible, Accounts NOT (what a no-FDA process sees)
    monkeypatch.setattr("pathlib.Path.home", staticmethod(lambda: tmp_path))

    assert _ORIG_READ_ACCOUNTS_DB(reader) is None
    assert [h.reason for h in reader.drain_held()] == ["full_disk_access_denied"]


def test_contacts_unauthorized_is_held(monkeypatch) -> None:
    fake_contacts = MagicMock()
    fake_contacts.CNContactStore.authorizationStatusForEntityType_.return_value = 2  # denied
    reader = MacOSSignalReader()
    # setitem, not patch.dict: the latter evicts pyobjc modules imported inside the window
    # and forces a fatal objc reload later in the worker (review finding 1).
    monkeypatch.setitem(sys.modules, "Contacts", fake_contacts)
    signal = _ORIG_READ_CONTACTS_ME(reader, ["owner@example.com"])

    assert signal is None
    held = reader.drain_held()
    assert [h.reason for h in held] == ["contacts_unauthorized"]
    assert "Contacts" in held[0].remediation


@pytest.mark.skip(
    reason="Roselyn-coupled: exercises RoselynApp.owner_signal_holds (the backplane aggregate), "
    "which was not extracted. Re-home when universal_contacts grows its own app/aggregate layer."
)
def test_owner_signal_holds_aggregate_shape() -> None:
    """The backplane aggregate: count + sources + reasons + first remediation."""
    from types import SimpleNamespace

    from roselyn.app import RoselynApp

    held = [
        HeldOwnerSignal(
            source="accounts_db",
            reason="full_disk_access_denied",
            remediation="Grant Full Disk Access to Roselyn …",
        ),
        HeldOwnerSignal(
            source="contacts_me",
            reason="contacts_unauthorized",
            remediation="Allow Roselyn to access Contacts …",
        ),
    ]
    app = SimpleNamespace(people=SimpleNamespace(get_held_owner_signals=lambda: held))

    agg = RoselynApp.owner_signal_holds(app)

    assert agg["count"] == 2
    assert agg["sources"] == ["accounts_db", "contacts_me"]
    assert agg["reasons"] == ["contacts_unauthorized", "full_disk_access_denied"]
    assert agg["remediation"].startswith("Grant Full Disk Access")

    empty = SimpleNamespace(people=SimpleNamespace(get_held_owner_signals=lambda: []))
    assert RoselynApp.owner_signal_holds(empty) == {
        "count": 0,
        "sources": [],
        "reasons": [],
        "remediation": None,
    }
