"""Branch-complete tests for the bounded permission probes.

``Path.home()`` points at a tmp dir and the pyobjc ``Contacts`` / ``EventKit`` modules are faked
per test via ``monkeypatch.setitem(sys.modules, ...)`` (restores only that key). Nothing touches
the real system.
"""

from __future__ import annotations

import sqlite3
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from universal_contacts.bootstrap import permission_probe
from universal_contacts.bootstrap.permission_probe import (
    _probe_calendar,
    _probe_contacts,
    _probe_sqlite_read,
    request_permission,
)

pytestmark = pytest.mark.unit


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    h = tmp_path / "home"
    h.mkdir()
    monkeypatch.setattr("pathlib.Path.home", staticmethod(lambda: h))
    return h


def _db(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    conn.execute("CREATE TABLE t (x)")
    conn.close()
    return path


# ── _probe_sqlite_read ──────────────────────────────────────────────────────


def test_sqlite_probe_source_absent_without_library(home: Path) -> None:
    assert _probe_sqlite_read(home / "Library/Messages/chat.db") == (False, "source_absent")


def test_sqlite_probe_unreadable_file(home: Path, monkeypatch) -> None:
    path = _db(home / "Library/Messages/chat.db")
    monkeypatch.setattr(permission_probe.os, "access", lambda p, mode: False)
    assert _probe_sqlite_read(path) == (False, "full_disk_access_denied")


def test_sqlite_probe_open_failure(home: Path) -> None:
    path = home / "Library/Messages/chat.db"
    path.mkdir(parents=True)  # a directory: exists + readable, but sqlite cannot open it
    assert _probe_sqlite_read(path) == (False, "full_disk_access_denied")


def test_sqlite_probe_granted(home: Path) -> None:
    assert _probe_sqlite_read(_db(home / "Library/Messages/chat.db")) == (True, None)


# ── _probe_contacts ─────────────────────────────────────────────────────────


def _contacts(monkeypatch, status=None, *, status_exc=None, read_exc=None) -> MagicMock:
    module = MagicMock()
    if status_exc:
        module.CNContactStore.authorizationStatusForEntityType_.side_effect = status_exc
    else:
        module.CNContactStore.authorizationStatusForEntityType_.return_value = status
    if read_exc:
        store = module.CNContactStore.alloc.return_value.init.return_value
        store.meContactIdentifiers_.side_effect = read_exc
    monkeypatch.setitem(sys.modules, "Contacts", module)
    return module


def test_contacts_probe_without_pyobjc(monkeypatch) -> None:
    monkeypatch.setitem(sys.modules, "Contacts", None)
    assert _probe_contacts() == (False, "source_absent")


def test_contacts_probe_status_unreadable(monkeypatch, caplog) -> None:
    _contacts(monkeypatch, status_exc=RuntimeError("bridge"))
    assert _probe_contacts() == (False, "contacts_status_unreadable")
    assert any(r.message == "contacts_probe_failed" for r in caplog.records)


def test_contacts_probe_authorized_but_read_fails(monkeypatch, caplog) -> None:
    _contacts(monkeypatch, 3, read_exc=RuntimeError("store"))
    assert _probe_contacts() == (False, "contacts_read_failed")
    assert any(r.message == "contacts_probe_read_failed" for r in caplog.records)


def test_contacts_probe_not_determined(monkeypatch) -> None:
    _contacts(monkeypatch, 0)
    assert _probe_contacts() == (False, "contacts_not_determined")


# ── _probe_calendar ─────────────────────────────────────────────────────────


def _eventkit(monkeypatch, status=None, *, status_exc=None, read_exc=None) -> MagicMock:
    module = MagicMock()
    if status_exc:
        module.EKEventStore.authorizationStatusForEntityType_.side_effect = status_exc
    else:
        module.EKEventStore.authorizationStatusForEntityType_.return_value = status
    if read_exc:
        store = module.EKEventStore.alloc.return_value.init.return_value
        store.calendarsForEntityType_.side_effect = read_exc
    monkeypatch.setitem(sys.modules, "EventKit", module)
    return module


def test_calendar_probe_without_pyobjc(monkeypatch) -> None:
    monkeypatch.setitem(sys.modules, "EventKit", None)
    assert _probe_calendar() == (False, "source_absent")


def test_calendar_probe_status_unreadable(monkeypatch, caplog) -> None:
    _eventkit(monkeypatch, status_exc=RuntimeError("bridge"))
    assert _probe_calendar() == (False, "calendar_status_unreadable")
    assert any(r.message == "calendar_probe_failed" for r in caplog.records)


def test_calendar_probe_authorized_but_read_fails(monkeypatch, caplog) -> None:
    _eventkit(monkeypatch, 3, read_exc=RuntimeError("store"))
    assert _probe_calendar() == (False, "calendar_read_failed")
    assert any(r.message == "calendar_probe_read_failed" for r in caplog.records)


def test_calendar_probe_not_determined(monkeypatch) -> None:
    _eventkit(monkeypatch, 0)
    assert _probe_calendar() == (False, "calendar_not_determined")


# ── request_permission ──────────────────────────────────────────────────────


def test_request_permission_unknown_source_raises_key_error(home: Path, monkeypatch) -> None:
    _contacts(monkeypatch, 2)
    _eventkit(monkeypatch, 2)
    with pytest.raises(KeyError):
        request_permission("bluetooth")
