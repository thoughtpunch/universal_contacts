"""Branch-complete tests for MacOSSignalReader.

Every host boundary is faked: ``Path.home()`` points at a tmp dir, ``subprocess.run`` is
replaced, and pyobjc modules (``Foundation``, ``Contacts``) are injected into ``sys.modules``
for the duration of one test. Nothing touches the real system. Synthetic data only.
"""

from __future__ import annotations

import plistlib
import sqlite3
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from universal_contacts.bootstrap import macos_reader
from universal_contacts.bootstrap.macos_reader import MacOSSignalReader, _call, _valid_name

pytestmark = pytest.mark.unit

# conftest stubs every reader method per-test; capture the real ones at import time.
_REAL = {
    name: getattr(MacOSSignalReader, name)
    for name in (
        "read_accounts_db",
        "read_mobileme_accounts",
        "read_id_fullname",
        "read_git_config",
        "read_computer_name",
        "read_ssh_key_comments",
        "read_dscl_realname",
        "read_contacts_me",
    )
}


def _call_real(name: str, reader: MacOSSignalReader, *args):
    return _REAL[name](reader, *args)


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    h = tmp_path / "home"
    h.mkdir()
    monkeypatch.setattr("pathlib.Path.home", staticmethod(lambda: h))
    return h


def _fake_run(monkeypatch: pytest.MonkeyPatch, responder) -> list[list[str]]:
    calls: list[list[str]] = []

    def run(cmd, **kwargs):
        calls.append(list(cmd))
        out = responder(list(cmd))
        if isinstance(out, BaseException):
            raise out
        rc, stdout = out
        return subprocess.CompletedProcess(cmd, rc, stdout=stdout, stderr="")

    monkeypatch.setattr(macos_reader.subprocess, "run", run)
    return calls


# ── read_accounts_db ────────────────────────────────────────────────────────


def _accounts_db(home: Path, rows: list[tuple[str | None, str | None, int]]) -> Path:
    path = home / "Library/Accounts/Accounts4.sqlite"
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    conn.execute("CREATE TABLE ZACCOUNTTYPE (Z_PK INTEGER PRIMARY KEY, ZIDENTIFIER TEXT)")
    conn.execute("CREATE TABLE ZACCOUNT (ZUSERNAME TEXT, ZACCOUNTTYPE INTEGER, ZACTIVE INTEGER)")
    types: dict[str, int] = {}
    for username, ztype, active in rows:
        type_pk = None
        if ztype is not None:
            if ztype not in types:
                types[ztype] = len(types) + 1
                conn.execute("INSERT INTO ZACCOUNTTYPE VALUES (?, ?)", (types[ztype], ztype))
            type_pk = types[ztype]
        conn.execute("INSERT INTO ZACCOUNT VALUES (?, ?, ?)", (username, type_pk, active))
    conn.commit()
    conn.close()
    return path


def test_accounts_db_absent_without_library_is_plain_none(home: Path) -> None:
    reader = MacOSSignalReader()
    assert _call_real("read_accounts_db", reader) is None
    assert reader.drain_held() == []


def test_accounts_db_library_present_accounts_dir_invisible_is_held(home: Path) -> None:
    (home / "Library").mkdir()
    reader = MacOSSignalReader()
    assert _call_real("read_accounts_db", reader) is None
    held = reader.drain_held()
    assert [(h.source, h.reason) for h in held] == [("accounts_db", "full_disk_access_denied")]
    assert reader.drain_held() == []  # drained


def test_accounts_db_dir_unreadable_is_held(home: Path, monkeypatch) -> None:
    (home / "Library/Accounts").mkdir(parents=True)
    monkeypatch.setattr(macos_reader.os, "access", lambda p, mode: False)
    reader = MacOSSignalReader()
    assert _call_real("read_accounts_db", reader) is None
    assert [h.reason for h in reader.drain_held()] == ["full_disk_access_denied"]


def test_accounts_db_dir_readable_but_db_missing_is_plain_none(home: Path) -> None:
    (home / "Library/Accounts").mkdir(parents=True)
    reader = MacOSSignalReader()
    assert _call_real("read_accounts_db", reader) is None
    assert reader.drain_held() == []


def test_accounts_db_file_unreadable_is_held(home: Path, monkeypatch) -> None:
    _accounts_db(home, [])
    monkeypatch.setattr(macos_reader.os, "access", lambda p, mode: False)
    reader = MacOSSignalReader()
    assert _call_real("read_accounts_db", reader) is None
    assert [h.reason for h in reader.drain_held()] == ["full_disk_access_denied"]


def test_accounts_db_open_failure_is_held(home: Path, monkeypatch) -> None:
    _accounts_db(home, [])

    def refuse(*a, **k):
        raise sqlite3.OperationalError("unable to open database file")

    monkeypatch.setattr(macos_reader.sqlite3, "connect", refuse)
    reader = MacOSSignalReader()
    assert _call_real("read_accounts_db", reader) is None
    assert [h.reason for h in reader.drain_held()] == ["full_disk_access_denied"]


def test_accounts_db_no_active_rows_is_none(home: Path) -> None:
    _accounts_db(home, [("alice@example.com", None, 0)])
    assert _call_real("read_accounts_db", MacOSSignalReader()) is None


def test_accounts_db_only_non_email_usernames_is_none(home: Path) -> None:
    _accounts_db(home, [("zorvath", None, 1)])
    assert _call_real("read_accounts_db", MacOSSignalReader()) is None


def test_accounts_db_without_apple_id_uses_first_email(home: Path) -> None:
    _accounts_db(
        home,
        [
            ("Quillon@Example.com", "com.apple.account.Google", 1),
            ("quillon@example.com", "com.apple.account.IMAP", 1),  # duplicate after lower()
            ("", None, 1),  # empty username skipped
            ("pell@gmail.com", "com.apple.account.Google", 1),  # consumer domain
            ("pell@work.example", "com.apple.account.Google", 1),  # work domain, once
            ("pell2@work.example", "com.apple.account.Google", 1),  # same domain, not re-added
        ],
    )
    sig = _call_real("read_accounts_db", MacOSSignalReader())
    assert sig is not None
    assert sig.confidence == 0.90
    assert sig.emails[0] == "quillon@example.com"
    assert sig.emails.count("quillon@example.com") == 1
    assert sig.work_domains == ["example.com", "work.example"]


def test_accounts_db_apple_id_is_primary(home: Path) -> None:
    _accounts_db(
        home,
        [
            ("other@example.org", None, 1),
            ("appleid@example.com", "com.apple.account.AppleAccount", 1),
            ("second@example.com", "com.apple.account.idms", 1),
        ],
    )
    sig = _call_real("read_accounts_db", MacOSSignalReader())
    assert sig is not None
    assert sig.confidence == 0.97
    assert sig.emails == ["appleid@example.com", "other@example.org", "second@example.com"]


def test_accounts_db_corrupt_file_logs_and_returns_none(home: Path, caplog) -> None:
    path = home / "Library/Accounts/Accounts4.sqlite"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"not a sqlite database" * 20)
    assert _call_real("read_accounts_db", MacOSSignalReader()) is None
    assert any(r.message == "owner_signal_read_failed" for r in caplog.records)


# ── read_mobileme_accounts ──────────────────────────────────────────────────


def _mobileme(home: Path, data: object) -> None:
    path = home / "Library/Preferences/MobileMeAccounts.plist"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(plistlib.dumps(data))


def test_mobileme_absent(home: Path) -> None:
    assert _call_real("read_mobileme_accounts", MacOSSignalReader()) is None


def test_mobileme_no_accounts(home: Path) -> None:
    _mobileme(home, {"Accounts": []})
    assert _call_real("read_mobileme_accounts", MacOSSignalReader()) is None


def test_mobileme_account_without_id(home: Path) -> None:
    _mobileme(home, {"Accounts": [{"AccountID": ""}]})
    assert _call_real("read_mobileme_accounts", MacOSSignalReader()) is None


def test_mobileme_email_and_name_from_services(home: Path) -> None:
    _mobileme(
        home,
        {
            "Accounts": [
                {
                    "AccountID": "alice@example.com",
                    "Services": ["not-a-dict", {"Name": "x"}, {"FullUserName": "Alice Vexmoor"}],
                }
            ]
        },
    )
    sig = _call_real("read_mobileme_accounts", MacOSSignalReader())
    assert sig is not None
    assert (sig.name, sig.emails, sig.confidence) == ("Alice Vexmoor", ["alice@example.com"], 0.95)


def test_mobileme_email_without_name(home: Path) -> None:
    _mobileme(home, {"Accounts": [{"AccountID": "alice@example.com"}]})
    sig = _call_real("read_mobileme_accounts", MacOSSignalReader())
    assert sig is not None and sig.name is None


def test_mobileme_corrupt_plist(home: Path, caplog) -> None:
    path = home / "Library/Preferences/MobileMeAccounts.plist"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"garbage")
    assert _call_real("read_mobileme_accounts", MacOSSignalReader()) is None
    assert any(r.message == "owner_signal_read_failed" for r in caplog.records)


# ── read_id_fullname ────────────────────────────────────────────────────────


def test_id_fullname_from_nsfullusername(monkeypatch) -> None:
    monkeypatch.setitem(
        sys.modules, "Foundation", SimpleNamespace(NSFullUserName=lambda: " Quillon Drae ")
    )
    calls = _fake_run(monkeypatch, lambda cmd: (0, "unused\n"))
    sig = _call_real("read_id_fullname", MacOSSignalReader())
    assert sig is not None and sig.name == "Quillon Drae"
    assert calls == []


def test_id_fullname_blank_nsfullusername_falls_back_to_id(monkeypatch) -> None:
    monkeypatch.setitem(sys.modules, "Foundation", SimpleNamespace(NSFullUserName=lambda: None))
    calls = _fake_run(monkeypatch, lambda cmd: (0, "Quillon Drae\n"))
    sig = _call_real("read_id_fullname", MacOSSignalReader())
    assert sig is not None and sig.name == "Quillon Drae"
    assert calls == [["id", "-F"]]


def test_id_fullname_nsfullusername_error_falls_back(monkeypatch, caplog) -> None:
    def boom():
        raise OSError("bridge failure")

    monkeypatch.setitem(sys.modules, "Foundation", SimpleNamespace(NSFullUserName=boom))
    _fake_run(monkeypatch, lambda cmd: (0, "Quillon Drae\n"))
    sig = _call_real("read_id_fullname", MacOSSignalReader())
    assert sig is not None and sig.name == "Quillon Drae"
    assert any(getattr(r, "source", None) == "ns_full_user_name" for r in caplog.records)


def test_id_fullname_no_pyobjc_and_id_fails(monkeypatch) -> None:
    monkeypatch.setitem(sys.modules, "Foundation", None)
    _fake_run(monkeypatch, lambda cmd: (1, ""))
    assert _call_real("read_id_fullname", MacOSSignalReader()) is None


def test_id_fullname_subprocess_error(monkeypatch, caplog) -> None:
    monkeypatch.setitem(sys.modules, "Foundation", None)
    _fake_run(monkeypatch, lambda cmd: subprocess.TimeoutExpired(cmd, 3))
    assert _call_real("read_id_fullname", MacOSSignalReader()) is None
    assert any(getattr(r, "source", None) == "id_fullname" for r in caplog.records)


# ── read_git_config ─────────────────────────────────────────────────────────


def test_git_config_absent(home: Path) -> None:
    assert _call_real("read_git_config", MacOSSignalReader()) is None


def test_git_config_without_user_section_values(home: Path) -> None:
    (home / ".gitconfig").write_text("[core]\n\teditor = vi\n")
    assert _call_real("read_git_config", MacOSSignalReader()) is None


def test_git_config_name_only(home: Path) -> None:
    (home / ".gitconfig").write_text("[user]\n\tname = Quillon Drae\n")
    sig = _call_real("read_git_config", MacOSSignalReader())
    assert sig is not None and sig.name == "Quillon Drae" and sig.emails == []


def test_git_config_unparseable(home: Path, caplog) -> None:
    (home / ".gitconfig").write_text("no section header\n")
    assert _call_real("read_git_config", MacOSSignalReader()) is None
    assert any(getattr(r, "source", None) == "git_config" for r in caplog.records)


# ── read_computer_name ──────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("rc", "stdout", "expected"),
    [
        (0, "Quillon's MacBook Pro\n", "Quillon"),
        (1, "Quillon's MacBook\n", None),
        (0, "", None),
        (0, "Studio-7\n", None),
        (0, "The's Mac\n", None),
    ],
)
def test_computer_name(monkeypatch, rc: int, stdout: str, expected: str | None) -> None:
    _fake_run(monkeypatch, lambda cmd: (rc, stdout))
    sig = _call_real("read_computer_name", MacOSSignalReader())
    assert (sig.name if sig else None) == expected


def test_computer_name_subprocess_error(monkeypatch, caplog) -> None:
    _fake_run(monkeypatch, lambda cmd: OSError("no scutil"))
    assert _call_real("read_computer_name", MacOSSignalReader()) is None
    assert any(getattr(r, "source", None) == "computer_name" for r in caplog.records)


# ── read_ssh_key_comments ───────────────────────────────────────────────────


def test_ssh_absent(home: Path) -> None:
    assert _call_real("read_ssh_key_comments", MacOSSignalReader()) is None


def test_ssh_comments(home: Path, monkeypatch) -> None:
    ssh = home / ".ssh"
    ssh.mkdir()
    (ssh / "a.pub").write_text("ssh-ed25519 AAAA alice@example.com\n")
    (ssh / "b.pub").write_text("ssh-ed25519 AAAA user@localhost\n")  # no dot in domain
    (ssh / "c.pub").write_text("ssh-ed25519 AAAA\n")  # no comment
    (ssh / "d.pub").write_text("ssh-rsa AAAA laptop-key\n")  # comment without @
    (ssh / "e.pub").write_text("unreadable")
    real_read_text = Path.read_text

    def read_text(self, *a, **k):
        if self.name == "e.pub":
            raise PermissionError("denied")
        return real_read_text(self, *a, **k)

    monkeypatch.setattr(Path, "read_text", read_text)
    sig = _call_real("read_ssh_key_comments", MacOSSignalReader())
    assert sig is not None and sig.emails == ["alice@example.com"]


def test_ssh_no_email_comments(home: Path) -> None:
    (home / ".ssh").mkdir()
    (home / ".ssh/a.pub").write_text("ssh-ed25519 AAAA laptop\n")
    assert _call_real("read_ssh_key_comments", MacOSSignalReader()) is None


def test_ssh_outer_failure(home: Path, monkeypatch, caplog) -> None:
    (home / ".ssh").mkdir()

    def boom(self, pattern):
        raise OSError("listing failed")

    monkeypatch.setattr(Path, "glob", boom)
    assert _call_real("read_ssh_key_comments", MacOSSignalReader()) is None
    assert any(getattr(r, "source", None) == "ssh_key_comments" for r in caplog.records)


# ── read_dscl_realname ──────────────────────────────────────────────────────


def test_dscl_uses_user_env(monkeypatch) -> None:
    monkeypatch.setenv("USER", "qdrae")
    calls = _fake_run(monkeypatch, lambda cmd: (0, "RealName:\n Quillon Drae\n"))
    sig = _call_real("read_dscl_realname", MacOSSignalReader())
    assert sig is not None and sig.name == "Quillon Drae"
    assert calls == [["dscl", ".", "read", "/Users/qdrae", "RealName"]]


def test_dscl_falls_back_to_whoami(monkeypatch) -> None:
    monkeypatch.delenv("USER", raising=False)
    monkeypatch.delenv("LOGNAME", raising=False)

    def responder(cmd):
        if cmd == ["whoami"]:
            return 0, "qdrae\n"
        return 0, "RealName: \n"

    calls = _fake_run(monkeypatch, responder)
    assert _call_real("read_dscl_realname", MacOSSignalReader()) is None
    assert calls[0] == ["whoami"]


def test_dscl_whoami_fails_no_username(monkeypatch) -> None:
    monkeypatch.delenv("USER", raising=False)
    monkeypatch.delenv("LOGNAME", raising=False)
    calls = _fake_run(monkeypatch, lambda cmd: (1, ""))
    assert _call_real("read_dscl_realname", MacOSSignalReader()) is None
    assert calls == [["whoami"]]


def test_dscl_command_fails(monkeypatch) -> None:
    monkeypatch.setenv("USER", "qdrae")
    _fake_run(monkeypatch, lambda cmd: (1, ""))
    assert _call_real("read_dscl_realname", MacOSSignalReader()) is None


def test_dscl_subprocess_error(monkeypatch, caplog) -> None:
    monkeypatch.setenv("USER", "qdrae")
    _fake_run(monkeypatch, lambda cmd: OSError("no dscl"))
    assert _call_real("read_dscl_realname", MacOSSignalReader()) is None
    assert any(getattr(r, "source", None) == "dscl_realname" for r in caplog.records)


# ── read_contacts_me ────────────────────────────────────────────────────────


def _labeled(value: str) -> SimpleNamespace:
    return SimpleNamespace(value=lambda: value)


def _contact(given: str, family: str, emails: list[str]) -> SimpleNamespace:
    return SimpleNamespace(
        givenName=lambda: given,
        familyName=lambda: family,
        emailAddresses=lambda: [_labeled(e) for e in emails],
    )


def _fake_contacts(monkeypatch, *, status: int = 3, me_ids=None, by_pred=None) -> MagicMock:
    contacts = MagicMock()
    contacts.CNContactStore.authorizationStatusForEntityType_.return_value = status
    store = contacts.CNContactStore.alloc.return_value.init.return_value
    store.meContactIdentifiers_.return_value = me_ids
    contacts.CNContact.predicateForContactsWithIdentifiers_.side_effect = lambda ids: ("me", *ids)
    contacts.CNContact.predicateForContactsMatchingEmailAddress_.side_effect = lambda e: (
        "email",
        e,
    )
    by_pred = by_pred or {}
    store.unifiedContactsMatchingPredicate_keysToFetch_error_.side_effect = lambda pred, keys, err: (
        by_pred.get(pred),
        None,
    )
    monkeypatch.setitem(sys.modules, "Contacts", contacts)
    return contacts


def test_contacts_me_without_pyobjc(monkeypatch) -> None:
    monkeypatch.setitem(sys.modules, "Contacts", None)
    assert _call_real("read_contacts_me", MacOSSignalReader(), ["alice@example.com"]) is None


def test_contacts_me_unauthorized_is_held(monkeypatch) -> None:
    _fake_contacts(monkeypatch, status=2)
    reader = MacOSSignalReader()
    assert _call_real("read_contacts_me", reader, ["alice@example.com"]) is None
    assert [(h.source, h.reason) for h in reader.drain_held()] == [
        ("contacts_me", "contacts_unauthorized")
    ]


def test_contacts_me_expands_me_card_and_co_membership(monkeypatch) -> None:
    me_card = _contact("Al", "", ["alice@example.com", ""])
    rich_card = _contact("Alice", "Vexmoor", ["alice@example.com", "alice@work.example"])
    short_card = _contact("A", "", ["a@example.net"])
    nameless = _contact("", "", [])
    _fake_contacts(
        monkeypatch,
        me_ids=["ME-1"],
        by_pred={
            ("me", "ME-1"): [me_card],
            ("email", "alice@example.com"): [rich_card, short_card, nameless],
            # seed with no matching cards → None result handled
        },
    )
    sig = _call_real(
        "read_contacts_me", MacOSSignalReader(), ["", "alice@example.com", "x@example.org"]
    )
    assert sig is not None
    assert sig.name == "Alice Vexmoor"
    assert sig.emails == ["a@example.net", "alice@example.com", "alice@work.example"]
    assert sig.confidence == 0.90


def test_contacts_me_no_me_card_and_nothing_found(monkeypatch) -> None:
    _fake_contacts(monkeypatch, me_ids=None)
    assert _call_real("read_contacts_me", MacOSSignalReader(), []) is None


def test_contacts_me_me_card_fetch_returns_none(monkeypatch) -> None:
    _fake_contacts(monkeypatch, me_ids=["ME-1"], by_pred={})
    assert _call_real("read_contacts_me", MacOSSignalReader(), []) is None


def test_contacts_me_failure_logs_and_returns_none(monkeypatch, caplog) -> None:
    contacts = _fake_contacts(monkeypatch)
    contacts.CNContactStore.alloc.side_effect = RuntimeError("store unavailable")
    assert _call_real("read_contacts_me", MacOSSignalReader(), ["alice@example.com"]) is None
    assert any(getattr(r, "source", None) == "contacts_me" for r in caplog.records)


# ── helpers ─────────────────────────────────────────────────────────────────


def test_call_helper_falls_back_to_attribute_and_absence() -> None:
    assert _call(SimpleNamespace(value=lambda: "v"), "value") == "v"
    assert _call(SimpleNamespace(value="plain"), "value") == "plain"  # not callable → attribute
    assert _call(object(), "value") is None


@pytest.mark.parametrize(
    ("raw", "expected"),
    [(None, None), ("", None), ("   ", None), ("qdrae", None), ("Quillon Drae", "Quillon Drae")],
)
def test_valid_name(raw: str | None, expected: str | None) -> None:
    assert _valid_name(raw) == expected
