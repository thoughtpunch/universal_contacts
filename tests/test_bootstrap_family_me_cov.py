"""Branch-complete tests for the Family Sharing and Contacts Me-card bootstrap readers.

The Accounts DB path, ``subprocess.run`` and the pyobjc ``Contacts`` module are faked at the
boundary; nothing reads the real system. Synthetic data only.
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

from universal_contacts.bootstrap import contacts_me_proactive, family_sharing
from universal_contacts.bootstrap.contacts_me_proactive import (
    ContactRelation,
    ContactsMeProactiveReader,
    MeCardData,
    _get_attr,
)
from universal_contacts.bootstrap.family_sharing import (
    FamilySharingParticipant,
    FamilySharingReader,
    _infer_relation,
)

pytestmark = pytest.mark.unit

# conftest stubs both ``read`` methods per-test; capture the real ones at import time.
_REAL_FAMILY_READ = FamilySharingReader.read
_REAL_ME_READ = ContactsMeProactiveReader.read


# ── Family Sharing ──────────────────────────────────────────────────────────


def _family_db(path: Path, rows: list[tuple[object, object, object, object]] | None) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    if rows is not None:
        conn.execute("CREATE TABLE ZFAMILYMEMBER (ZFULLNAME TEXT, ZROLE TEXT, ZAGE, ZISSELF)")
        conn.executemany("INSERT INTO ZFAMILYMEMBER VALUES (?, ?, ?, ?)", rows)
    else:
        conn.execute("CREATE TABLE unrelated (x)")
    conn.commit()
    conn.close()
    return path


@pytest.fixture
def accounts_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "Library/Accounts/Accounts4.sqlite"
    monkeypatch.setattr(family_sharing, "_ACCOUNTS_DB", path)
    return path


def _fake_fmfd(monkeypatch, out) -> list[list[str]]:
    calls: list[list[str]] = []

    def run(cmd, **kwargs):
        calls.append(list(cmd))
        if isinstance(out, BaseException):
            raise out
        rc, stdout = out
        return subprocess.CompletedProcess(cmd, rc, stdout=stdout, stderr=b"")

    monkeypatch.setattr(family_sharing.subprocess, "run", run)
    return calls


def test_infer_relation_unmatched_role_falls_through_to_age() -> None:
    assert _infer_relation("Member", 9) == ("child", 0.90)
    assert _infer_relation("member", 40) == ("unknown", 0.40)
    assert _infer_relation("member", None) == ("unknown", 0.30)
    assert _infer_relation("Parent/Guardian", None) == ("parent", 0.85)
    assert _infer_relation(None, None) == ("unknown", 0.30)


def test_family_reads_participants_from_accounts_db(accounts_db: Path, monkeypatch) -> None:
    _family_db(
        accounts_db,
        [
            ("Orla Vexmoor", "organizer", None, 0),
            ("Tamsin Vexmoor", "member", 11, None),
            ("", "member", 5, 0),  # nameless row skipped
            ("Self Row", "organizer", None, 1),  # self excluded by the query
        ],
    )
    calls = _fake_fmfd(monkeypatch, (1, b""))
    result = _REAL_FAMILY_READ(FamilySharingReader())
    assert result == [
        FamilySharingParticipant("Orla Vexmoor", "organizer", None, "spouse_or_partner", 0.80),
        FamilySharingParticipant("Tamsin Vexmoor", "member", 11, "child", 0.90),
    ]
    assert calls == []  # the plist fallback was never needed


@pytest.mark.parametrize(
    "rows",
    [
        None,  # no ZFAMILYMEMBER table → OperationalError → fall through
        [],  # table present, no rows
        [(None, None, None, 0)],  # only nameless rows
    ],
)
def test_family_accounts_db_empty_falls_back_to_plist(accounts_db: Path, monkeypatch, rows):
    _family_db(accounts_db, rows)
    plist = plistlib.dumps(
        {
            "FamilyMembers": [
                "not-a-dict",
                {"fullName": "Self Person", "isMe": True},
                {"firstName": "", "lastName": ""},  # no name → skipped
                {"firstName": "Brannoc", "lastName": "Vexmoor", "familyRole": "Parent Guardian"},
                {"fullName": "Ilsa Vexmoor", "age": 7},
                {"fullName": "Corwen Vexmoor", "ageClassification": "15"},
                {"fullName": "Dace Vexmoor", "age": "adult"},
            ]
        }
    )
    _fake_fmfd(monkeypatch, (0, plist))
    result = _REAL_FAMILY_READ(FamilySharingReader())
    assert [(p.name, p.age, p.inferred_relation) for p in result] == [
        ("Brannoc Vexmoor", None, "parent"),
        ("Ilsa Vexmoor", 7, "child"),
        ("Corwen Vexmoor", 15, "child"),
        ("Dace Vexmoor", None, "unknown"),
    ]


def test_family_accounts_db_error_and_plist_error_yield_empty(accounts_db: Path, monkeypatch):
    accounts_db.parent.mkdir(parents=True)
    accounts_db.write_bytes(b"definitely not sqlite" * 50)  # DatabaseError, not Operational
    _fake_fmfd(monkeypatch, subprocess.TimeoutExpired(["defaults"], 5))
    assert _REAL_FAMILY_READ(FamilySharingReader()) == []


@pytest.mark.parametrize(
    "out",
    [
        (1, b""),
        (0, b""),
        (0, plistlib.dumps({"FamilyMembers": []})),
        (0, plistlib.dumps({"FamilyMembers": [{"fullName": "Me", "isCurrentUser": True}]})),
    ],
)
def test_family_no_db_and_plist_without_members_yield_empty(accounts_db: Path, monkeypatch, out):
    _fake_fmfd(monkeypatch, out)
    assert _REAL_FAMILY_READ(FamilySharingReader()) == []


# ── Contacts Me card ────────────────────────────────────────────────────────


def _lv(label: str | None, value: object) -> SimpleNamespace:
    return SimpleNamespace(label=lambda: label, value=lambda: value)


def _fake_contacts(monkeypatch, *, status: int = 3, me_ids=None, contacts=None) -> MagicMock:
    module = MagicMock()
    module.CNContactStore.authorizationStatusForEntityType_.return_value = status
    store = module.CNContactStore.alloc.return_value.init.return_value
    store.meContactIdentifiers_.return_value = me_ids
    store.unifiedContactsMatchingPredicate_keysToFetch_error_.return_value = (contacts, None)
    monkeypatch.setitem(sys.modules, "Contacts", module)
    return module


def test_me_card_without_pyobjc(monkeypatch) -> None:
    monkeypatch.setitem(sys.modules, "Contacts", None)
    assert _REAL_ME_READ(ContactsMeProactiveReader()) == MeCardData()


def test_me_card_not_authorized(monkeypatch, caplog) -> None:
    caplog.set_level("INFO", logger="universal_contacts.bootstrap.contacts_me_proactive")
    _fake_contacts(monkeypatch, status=2)
    assert _REAL_ME_READ(ContactsMeProactiveReader()) == MeCardData()
    assert any(getattr(r, "reason", None) == "not_authorized" for r in caplog.records)


@pytest.mark.parametrize("me_ids", [None, [], [""]])
def test_me_card_not_set(monkeypatch, me_ids) -> None:
    _fake_contacts(monkeypatch, me_ids=me_ids)
    assert _REAL_ME_READ(ContactsMeProactiveReader()) == MeCardData()


def test_me_card_fetch_returns_no_contacts(monkeypatch) -> None:
    _fake_contacts(monkeypatch, me_ids=["ME-1"], contacts=[])
    assert _REAL_ME_READ(ContactsMeProactiveReader()) == MeCardData()


def test_me_card_failure_returns_empty(monkeypatch, caplog) -> None:
    module = _fake_contacts(monkeypatch)
    module.CNContactStore.alloc.side_effect = RuntimeError("store unavailable")
    assert _REAL_ME_READ(ContactsMeProactiveReader()) == MeCardData()
    assert any(r.message == "contacts_me_proactive_read_failed" for r in caplog.records)


def test_me_card_full_extraction(monkeypatch) -> None:
    me = SimpleNamespace(
        givenName=lambda: "Alice",
        familyName=lambda: "Vexmoor",
        emailAddresses=lambda: [_lv("home", "alice@example.com"), _lv("work", "")],
        phoneNumbers=lambda: [
            _lv("mobile", SimpleNamespace(stringValue=lambda: "+15550100001")),
            _lv("home", None),
            _lv("work", SimpleNamespace(stringValue=lambda: "")),
        ],
        contactRelations=lambda: [
            _lv("_$!<Spouse>!$_", SimpleNamespace(name=lambda: "Orla Vexmoor")),
            _lv("Godparent", SimpleNamespace(name=lambda: "Brannoc Teague")),
            _lv("son", SimpleNamespace(name=lambda: "")),  # nameless → skipped
            _lv(None, None),  # no relation object → skipped
        ],
    )
    _fake_contacts(monkeypatch, me_ids=["ME-1"], contacts=[me])
    data = _REAL_ME_READ(ContactsMeProactiveReader())
    assert data == MeCardData(
        name="Alice Vexmoor",
        emails=["alice@example.com"],
        phones=["+15550100001"],
        contact_relations=[
            ContactRelation("_$!<Spouse>!$_", "Orla Vexmoor", "spouse_or_partner"),
            ContactRelation("Godparent", "Brannoc Teague", "unknown"),
        ],
    )


def test_me_card_nameless_and_empty(monkeypatch) -> None:
    me = SimpleNamespace(
        givenName=lambda: None,
        familyName=lambda: None,
        emailAddresses=lambda: None,
        phoneNumbers=lambda: None,
        contactRelations=lambda: None,
    )
    _fake_contacts(monkeypatch, me_ids=["ME-1"], contacts=[me])
    assert _REAL_ME_READ(ContactsMeProactiveReader()) == MeCardData()


def test_get_attr_helper() -> None:
    assert _get_attr(SimpleNamespace(v=lambda: 1), "v") == 1
    assert _get_attr(SimpleNamespace(v="plain"), "v") == "plain"
    assert _get_attr(None, "v") is None


def test_modules_keep_no_backcompat_shims() -> None:
    for name in ("read_me_card_relations", "FamilyContactData"):
        assert not hasattr(contacts_me_proactive, name)
    for name in ("read_family_sharing", "FamilyMember"):
        assert not hasattr(family_sharing, name)
