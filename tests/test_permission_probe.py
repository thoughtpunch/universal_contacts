"""§2 probes: granted = a bounded REAL read succeeded; never an inferred flag."""

from __future__ import annotations

import sqlite3
import sys
from unittest.mock import MagicMock

import pytest

from universal_contacts.bootstrap.permission_probe import (
    probes_attribution,
    request_permission,
    run_permission_probes,
)

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def fake_eventkit(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    """Default Calendar to denied so unit tests never import or touch real EventKit."""
    eventkit = MagicMock()
    eventkit.EKEventStore.authorizationStatusForEntityType_.return_value = 2
    monkeypatch.setitem(sys.modules, "EventKit", eventkit)
    return eventkit


def _fake_macos_home(tmp_path, *, with_dbs: bool):
    (tmp_path / "Library").mkdir()
    if with_dbs:
        for rel in ("Library/Accounts/Accounts4.sqlite", "Library/Messages/chat.db"):
            p = tmp_path / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(str(p))
            conn.execute("CREATE TABLE t (id TEXT)")
            conn.close()
    return tmp_path


def test_no_permission_process_yields_degraded_probes_not_satisfied(tmp_path, monkeypatch) -> None:
    """The no-FDA daemon shape: Library visible, gated DBs invisible → degraded w/ remediation."""
    home = _fake_macos_home(tmp_path, with_dbs=False)
    monkeypatch.setattr("pathlib.Path.home", staticmethod(lambda: home))
    denied_contacts = MagicMock()
    denied_contacts.CNContactStore.authorizationStatusForEntityType_.return_value = 2

    # monkeypatch.setitem restores ONLY this key — patch.dict(sys.modules, …) snapshots the
    # whole module table and evicts pyobjc modules imported inside the window, forcing a fatal
    # objc._objc C-extension reload later in the worker (review finding 1).
    monkeypatch.setitem(sys.modules, "Contacts", denied_contacts)
    probes = {p.source: p for p in run_permission_probes()}

    assert probes["accounts_db"].granted is False
    assert probes["accounts_db"].reason == "full_disk_access_denied"
    assert "the app that launched the command" in (probes["accounts_db"].remediation or "")
    assert "Privacy_AllFilesAccess" in (probes["accounts_db"].deep_link or "")
    assert probes["messages_db"].granted is False
    assert probes["contacts"].granted is False
    assert probes["contacts"].reason == "contacts_unauthorized"
    assert probes["calendar"].granted is False
    assert probes["calendar"].reason == "calendar_unauthorized"


def test_granted_probes_come_from_real_reads(tmp_path, monkeypatch, fake_eventkit) -> None:
    home = _fake_macos_home(tmp_path, with_dbs=True)
    monkeypatch.setattr("pathlib.Path.home", staticmethod(lambda: home))
    ok_contacts = MagicMock()
    ok_contacts.CNContactStore.authorizationStatusForEntityType_.return_value = 3
    fake_eventkit.EKEventStore.authorizationStatusForEntityType_.return_value = 4
    calendar_store = fake_eventkit.EKEventStore.alloc.return_value.init.return_value
    calendar_store.calendarsForEntityType_.return_value = [object()]

    monkeypatch.setitem(sys.modules, "Contacts", ok_contacts)
    probes = {p.source: p for p in run_permission_probes()}

    assert probes["accounts_db"].granted and probes["messages_db"].granted
    assert probes["accounts_db"].remediation is None and probes["accounts_db"].deep_link is None
    assert probes["contacts"].granted is True
    assert probes["calendar"].granted is True


def test_attribution_is_honest_python_cli_for_bare_process(monkeypatch) -> None:
    """A bare dev process attributes to python-cli — stated, never pretended (RZI-007)."""
    monkeypatch.delenv("UNIVERSAL_CONTACTS_ATTRIBUTED_BUNDLE", raising=False)
    assert probes_attribution() == "python-cli"


def test_attribution_reports_the_host_asserted_bundle(monkeypatch) -> None:
    """The spawning host (which KNOWS the bundle) asserts attribution — the child's own
    NSBundle is always Python and can never say Universal Contacts (review finding 5)."""
    monkeypatch.setenv("UNIVERSAL_CONTACTS_ATTRIBUTED_BUNDLE", "com.example.contacts")
    assert probes_attribution() == "com.example.contacts"


# ── first-run-permission-request-prompt: promptable classification + a real request path ──────────


def test_probes_carry_promptable_classification_and_manual_fda_copy(
    tmp_path, monkeypatch, fake_eventkit
) -> None:
    """Contacts/Calendar are promptable; Full Disk Access is not.

    FDA's remediation is the followable manual-add copy (the '+', naming the app that launched the command), never the
    impossible 'enable Universal Contacts'.
    """
    home = _fake_macos_home(tmp_path, with_dbs=False)
    monkeypatch.setattr("pathlib.Path.home", staticmethod(lambda: home))
    contacts = MagicMock()
    contacts.CNContactStore.authorizationStatusForEntityType_.return_value = 0  # notDetermined
    fake_eventkit.EKEventStore.authorizationStatusForEntityType_.return_value = 0
    monkeypatch.setitem(sys.modules, "Contacts", contacts)

    probes = {p.source: p for p in run_permission_probes()}

    # RZI-025: Contacts/Calendar have a request API; not-determined → requestable_now True.
    assert probes["contacts"].has_request_api is True
    assert probes["contacts"].requestable_now is True
    assert probes["calendar"].has_request_api is True
    assert probes["calendar"].requestable_now is True
    # Full Disk Access has no request API and is never promptable.
    assert probes["accounts_db"].has_request_api is False
    assert probes["accounts_db"].requestable_now is False
    assert probes["messages_db"].has_request_api is False
    # FDA copy is the manual-add flow, not "enable Universal Contacts".
    fda = probes["accounts_db"].remediation or ""
    assert "click the +" in fda and "the app that launched the command" in fda
    assert "enable Universal Contacts" not in fda
    # A never-asked promptable source offers the prompt, not a dead-end Settings instruction.
    assert probes["contacts"].reason == "contacts_not_determined"
    assert "permission prompt" in (probes["contacts"].remediation or "")
    assert probes["calendar"].reason == "calendar_not_determined"
    assert "permission prompt" in (probes["calendar"].remediation or "")


def test_request_permission_never_calls_request_access_on_not_determined(
    tmp_path, monkeypatch
) -> None:
    """daemon-tcc-request-guard (RZI-007): a notDetermined Contacts → request_permission is a
    STATUS-ONLY re-probe. It MUST NOT call the SDK requestAccess (a background request auto-denies
    and stickily poisons the TCC state, blocking the foreground host prompt). The not-determined
    state is preserved so the host prompt can still fire; the verdict stays honestly promptable."""
    home = _fake_macos_home(tmp_path, with_dbs=True)
    monkeypatch.setattr("pathlib.Path.home", staticmethod(lambda: home))
    contacts = MagicMock()
    contacts.CNContactStore.authorizationStatusForEntityType_.return_value = 0  # notDetermined
    store = contacts.CNContactStore.alloc.return_value.init.return_value
    monkeypatch.setitem(sys.modules, "Contacts", contacts)

    result = request_permission("contacts")

    store.requestAccessForEntityType_completionHandler_.assert_not_called()
    assert result.source == "contacts"
    assert result.granted is False
    assert result.has_request_api is True
    assert result.requestable_now is True
    assert result.reason == "contacts_not_determined"


def test_request_permission_never_calls_calendar_request_access_on_not_determined(
    tmp_path, monkeypatch, fake_eventkit
) -> None:
    """Calendar is status-only in the daemon too; the host owns request_calendar_permission."""
    home = _fake_macos_home(tmp_path, with_dbs=True)
    monkeypatch.setattr("pathlib.Path.home", staticmethod(lambda: home))
    contacts = MagicMock()
    contacts.CNContactStore.authorizationStatusForEntityType_.return_value = 3
    monkeypatch.setitem(sys.modules, "Contacts", contacts)
    fake_eventkit.EKEventStore.authorizationStatusForEntityType_.return_value = 0
    store = fake_eventkit.EKEventStore.alloc.return_value.init.return_value

    result = request_permission("calendar")

    store.requestFullAccessToEventsWithCompletion.assert_not_called()
    fake_eventkit.EKEventStore.alloc.assert_not_called()
    assert result.source == "calendar"
    assert result.granted is False
    assert result.has_request_api is True
    assert result.requestable_now is True
    assert result.reason == "calendar_not_determined"


def test_request_permission_never_prompts_when_denied(tmp_path, monkeypatch) -> None:
    """A real denied answer is never re-prompted (macOS won't show it) — honest re-probe only."""
    home = _fake_macos_home(tmp_path, with_dbs=True)
    monkeypatch.setattr("pathlib.Path.home", staticmethod(lambda: home))
    contacts = MagicMock()
    contacts.CNContactStore.authorizationStatusForEntityType_.return_value = 2  # denied
    store = contacts.CNContactStore.alloc.return_value.init.return_value
    monkeypatch.setitem(sys.modules, "Contacts", contacts)

    result = request_permission("contacts")

    store.requestAccessForEntityType_completionHandler_.assert_not_called()
    assert result.granted is False
    # RZI-025: a denied source HAS a request API but is NOT requestable now → the surface must offer
    # "Open System Settings" (deep-link), never a no-op "Grant access".
    assert result.has_request_api is True
    assert result.requestable_now is False
    assert result.reason == "contacts_unauthorized"
    assert "Privacy_Contacts" in (result.deep_link or "")


def test_request_permission_never_prompts_for_non_promptable_source(tmp_path, monkeypatch) -> None:
    """A Full Disk Access source has no request API — request_permission never fires a prompt."""
    home = _fake_macos_home(tmp_path, with_dbs=True)
    monkeypatch.setattr("pathlib.Path.home", staticmethod(lambda: home))
    contacts = MagicMock()
    contacts.CNContactStore.authorizationStatusForEntityType_.return_value = 3
    store = contacts.CNContactStore.alloc.return_value.init.return_value
    monkeypatch.setitem(sys.modules, "Contacts", contacts)

    result = request_permission("accounts_db")

    store.requestAccessForEntityType_completionHandler_.assert_not_called()
    assert result.source == "accounts_db"


# ── permission-attribution-boot-observability-fix (MAJOR FINDING #2): the daemon's promptable
# status read is NON-AUTHORITATIVE for signed-bundle attribution (TCC resolves an authorized
# ancestor), and a packaged promptable "granted" carries the stale-grant tccutil diagnostic. ──


def test_promptable_probes_are_not_attribution_authoritative(
    tmp_path, monkeypatch, fake_eventkit
) -> None:
    """A promptable TCC status read by the daemon cannot prove the grant is the signed bundle's own
    (responsible-process resolution walks to an ancestor) → attribution_authoritative False. FDA
    file reads are self-proving → True."""
    home = _fake_macos_home(tmp_path, with_dbs=True)
    monkeypatch.setattr("pathlib.Path.home", staticmethod(lambda: home))
    ok_contacts = MagicMock()
    ok_contacts.CNContactStore.authorizationStatusForEntityType_.return_value = 3
    fake_eventkit.EKEventStore.authorizationStatusForEntityType_.return_value = 3
    cal = fake_eventkit.EKEventStore.alloc.return_value.init.return_value
    cal.calendarsForEntityType_.return_value = [object()]
    monkeypatch.setitem(sys.modules, "Contacts", ok_contacts)

    probes = {p.source: p for p in run_permission_probes()}

    assert probes["contacts"].attribution_authoritative is False
    assert probes["calendar"].attribution_authoritative is False
    # FDA verdicts are self-proving (a real file read either works or it does not).
    assert probes["accounts_db"].attribution_authoritative is True
    assert probes["messages_db"].attribution_authoritative is True


def test_packaged_promptable_granted_carries_stale_grant_diagnostic(
    tmp_path, monkeypatch, fake_eventkit
) -> None:
    """Under the packaged app (an attributed bundle asserted), a promptable source reading granted
    is surfaced with the exact `tccutil reset` remediation — never silently relied on (RZI-007)."""
    home = _fake_macos_home(tmp_path, with_dbs=True)
    monkeypatch.setattr("pathlib.Path.home", staticmethod(lambda: home))
    monkeypatch.setenv("UNIVERSAL_CONTACTS_ATTRIBUTED_BUNDLE", "com.example.contacts")
    ok_contacts = MagicMock()
    ok_contacts.CNContactStore.authorizationStatusForEntityType_.return_value = 3
    fake_eventkit.EKEventStore.authorizationStatusForEntityType_.return_value = 3
    cal = fake_eventkit.EKEventStore.alloc.return_value.init.return_value
    cal.calendarsForEntityType_.return_value = [object()]
    monkeypatch.setitem(sys.modules, "Contacts", ok_contacts)

    probes = {p.source: p for p in run_permission_probes()}

    diag = probes["contacts"].diagnostic or ""
    assert "tccutil reset Contacts com.example.contacts" in diag
    assert "signed bundle" in diag
    assert "tccutil reset Calendar com.example.contacts" in (probes["calendar"].diagnostic or "")
    # FDA sources never carry the promptable diagnostic.
    assert probes["accounts_db"].diagnostic is None


def test_bare_dev_daemon_promptable_granted_has_no_diagnostic(
    tmp_path, monkeypatch, fake_eventkit
) -> None:
    """Under a bare dev daemon (python-cli) an inherited grant IS the honest best effort — the
    attributed_to already states it, so no stale-grant diagnostic is attached."""
    home = _fake_macos_home(tmp_path, with_dbs=True)
    monkeypatch.setattr("pathlib.Path.home", staticmethod(lambda: home))
    monkeypatch.delenv("UNIVERSAL_CONTACTS_ATTRIBUTED_BUNDLE", raising=False)
    ok_contacts = MagicMock()
    ok_contacts.CNContactStore.authorizationStatusForEntityType_.return_value = 3
    fake_eventkit.EKEventStore.authorizationStatusForEntityType_.return_value = 3
    cal = fake_eventkit.EKEventStore.alloc.return_value.init.return_value
    cal.calendarsForEntityType_.return_value = [object()]
    monkeypatch.setitem(sys.modules, "Contacts", ok_contacts)

    probes = {p.source: p for p in run_permission_probes()}

    assert probes["contacts"].attributed_to == "python-cli"
    assert probes["contacts"].diagnostic is None
    assert probes["calendar"].diagnostic is None
