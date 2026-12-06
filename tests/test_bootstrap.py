"""Tests for OwnerGroundTruthBootstrap and bootstrap submodules.

Tasks covered: 2.8, 3.9-3.12, 4.7-4.9, 9.1-9.6
"""

from __future__ import annotations

import re as _re
import sqlite3
import sys
from datetime import UTC, datetime
from unittest.mock import MagicMock, patch

import pytest

from universal_contacts import storage
from universal_contacts.bootstrap.bootstrap import (
    OwnerGroundTruthBootstrap,
)
from universal_contacts.bootstrap.contacts_me_proactive import (
    _LABEL_TO_RELATION,
    ContactsMeProactiveReader,
    MeCardData,
)
from universal_contacts.bootstrap.family_sharing import (
    FamilySharingParticipant,
    _infer_relation,
)
from universal_contacts.bootstrap.macos_reader import MacOSSignalReader
from universal_contacts.bootstrap.signals import HeldOwnerSignal, OwnerSignal

# Save original signal reader methods BEFORE autouse fixture patches them.
# Module-level code runs at import time, before any test fixtures execute.
_ORIG_READ_ACCOUNTS_DB = MacOSSignalReader.read_accounts_db
_ORIG_READ_GIT_CONFIG = MacOSSignalReader.read_git_config
_ORIG_READ_ID_FULLNAME = MacOSSignalReader.read_id_fullname

NOW = datetime(2024, 6, 1, 12, 0, 0, tzinfo=UTC)


# ── Helpers ───────────────────────────────────────────────────────────────────


def _fresh_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:", check_same_thread=False)
    conn.execute("PRAGMA foreign_keys = ON")
    storage.create_tables(conn)
    return conn


class _NullSignalReader:
    """Returns None for all signals -- simulates no OS data available."""

    def read_accounts_db(self) -> OwnerSignal | None:
        return None

    def read_mobileme_accounts(self) -> OwnerSignal | None:
        return None

    def read_id_fullname(self) -> OwnerSignal | None:
        return None

    def read_dscl_realname(self) -> OwnerSignal | None:
        return None

    def read_contacts_me(self, seed_emails: list[str]) -> OwnerSignal | None:
        return None

    def read_git_config(self) -> OwnerSignal | None:
        return None

    def read_computer_name(self) -> OwnerSignal | None:
        return None

    def read_ssh_key_comments(self) -> OwnerSignal | None:
        return None

    def drain_held(self) -> list[HeldOwnerSignal]:
        return []


class _NullFamilyReader:
    def read(self) -> list[FamilySharingParticipant]:
        return []


class _NullMeReader:
    def read(self) -> MeCardData:
        return MeCardData()


class _StaticSignalReader:
    def __init__(self, signals: dict[str, OwnerSignal | None]) -> None:
        self._signals = signals
        self._held: list[HeldOwnerSignal] = []

    def read_accounts_db(self) -> OwnerSignal | None:
        return self._signals.get("accounts_db")

    def read_mobileme_accounts(self) -> OwnerSignal | None:
        return self._signals.get("mobileme")

    def read_id_fullname(self) -> OwnerSignal | None:
        return self._signals.get("id_fullname")

    def read_dscl_realname(self) -> OwnerSignal | None:
        return self._signals.get("dscl")

    def read_git_config(self) -> OwnerSignal | None:
        return self._signals.get("git")

    def read_computer_name(self) -> OwnerSignal | None:
        return self._signals.get("computer")

    def read_ssh_key_comments(self) -> OwnerSignal | None:
        return self._signals.get("ssh")

    def read_contacts_me(self, seed_emails: list[str]) -> OwnerSignal | None:
        return self._signals.get("contacts_me")

    def drain_held(self) -> list[HeldOwnerSignal]:
        return list(self._held)

    def set_held(self, held: list[HeldOwnerSignal]) -> None:
        self._held = held


def _make_bootstrap(
    signal_reader=None,
    family_reader=None,
    me_reader=None,
    now: datetime = NOW,
) -> OwnerGroundTruthBootstrap:
    return OwnerGroundTruthBootstrap(
        signal_reader=signal_reader or _NullSignalReader(),
        family_reader=family_reader or _NullFamilyReader(),
        me_reader=me_reader or _NullMeReader(),
        now=now,
    )


# ── Task 2.8: migration idempotency -- family_anchor table dropped ─────────────


@pytest.mark.unit
def test_family_anchor_table_absent_after_create_tables() -> None:
    """create_tables() on a fresh DB -- family_anchor table must NOT exist."""
    conn = sqlite3.connect(":memory:")
    storage.create_tables(conn)
    tables = {
        r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    }
    assert "family_anchor" not in tables


@pytest.mark.unit
def test_family_anchor_table_dropped_on_migration() -> None:
    """DB with old schema (family_anchor present) → create_tables() drops it, no exception."""
    conn = sqlite3.connect(":memory:")
    # Manually create the old table to simulate legacy DB
    conn.execute("""
        CREATE TABLE family_anchor (
            id INTEGER PRIMARY KEY,
            name TEXT NOT NULL,
            inferred_relation TEXT NOT NULL,
            source TEXT NOT NULL,
            bootstrapped_at TEXT NOT NULL,
            confidence REAL NOT NULL DEFAULT 0.0,
            canonical_id TEXT
        )
    """)
    # Minimal persons table to satisfy the migration
    conn.execute("""
        CREATE TABLE IF NOT EXISTS persons (
            id TEXT PRIMARY KEY,
            preferred_name TEXT,
            is_owner INTEGER NOT NULL DEFAULT 0,
            is_active INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
    """)
    conn.commit()
    storage.create_tables(conn)
    tables = {
        r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    }
    assert "family_anchor" not in tables


# ── Task 3.9: read_accounts_db() ─────────────────────────────────────────────


@pytest.mark.unit
def test_read_accounts_db_apple_id_and_work_google(monkeypatch, tmp_path) -> None:
    """read_accounts_db() with Accounts4.sqlite containing Apple ID + work Google account."""
    import sqlite3 as _sqlite3

    fake_home = tmp_path
    accounts_dir = fake_home / "Library" / "Accounts"
    accounts_dir.mkdir(parents=True)
    db_path = accounts_dir / "Accounts4.sqlite"

    conn = _sqlite3.connect(str(db_path))
    conn.executescript("""
        CREATE TABLE ZACCOUNT
            (Z_PK, ZUSERNAME TEXT, ZACCOUNTTYPE INTEGER, ZACTIVE INTEGER DEFAULT 1);
        CREATE TABLE ZACCOUNTTYPE (Z_PK, ZIDENTIFIER TEXT);
        INSERT INTO ZACCOUNTTYPE VALUES (1, 'com.apple.account.AppleAccount');
        INSERT INTO ZACCOUNTTYPE VALUES (2, 'com.apple.account.Google');
        INSERT INTO ZACCOUNT VALUES (1, 'owner@icloud.com', 1, 1);
        INSERT INTO ZACCOUNT VALUES (2, 'owner@workcorp.example.com', 2, 1);
    """)
    conn.close()

    # Patch Path.home() to point to our temp dir, then call original method
    import pathlib

    monkeypatch.setattr(pathlib.Path, "home", classmethod(lambda cls: fake_home))

    reader = MacOSSignalReader()
    signal = _ORIG_READ_ACCOUNTS_DB(reader)

    assert signal is not None
    assert "owner@icloud.com" in signal.emails
    assert "owner@workcorp.example.com" in signal.emails
    assert signal.confidence >= 0.90
    assert "workcorp.example.com" in signal.work_domains


# ── Task 3.10: read_id_fullname() ────────────────────────────────────────────


@pytest.mark.unit
def test_read_id_fullname_returns_name_signal(monkeypatch) -> None:
    """id -F returning 'Alice Example' → OwnerSignal(name='Alice Example', confidence=0.75)."""
    reader = MacOSSignalReader()
    # Block the NSFullUserName fast path so the `id -F` fallback is what's under test.
    # (setitem, not patch.dict: the latter evicts pyobjc modules → fatal objc reload later.)
    monkeypatch.setitem(sys.modules, "Foundation", None)
    with patch("universal_contacts.bootstrap.macos_reader.subprocess.run") as mock_run:
        mock_run.return_value = MagicMock(returncode=0, stdout="Alice Example\n")
        signal = _ORIG_READ_ID_FULLNAME(reader)

    assert signal is not None
    assert signal.name == "Alice Example"
    assert signal.emails == []
    assert signal.confidence == 0.75
    assert signal.source == "id_fullname"


@pytest.mark.unit
def test_read_id_fullname_empty_output_returns_none(monkeypatch) -> None:
    """id -F returning empty string → None."""
    reader = MacOSSignalReader()
    monkeypatch.setitem(sys.modules, "Foundation", None)
    with patch("universal_contacts.bootstrap.macos_reader.subprocess.run") as mock_run:
        mock_run.return_value = MagicMock(returncode=0, stdout="   \n")
        signal = _ORIG_READ_ID_FULLNAME(reader)
    assert signal is None


# ── Tasks 3.11-3.12: git handle detection ────────────────────────────────────


@pytest.mark.unit
def test_git_handle_name_skipped(monkeypatch, tmp_path) -> None:
    """Git user.name 'coolcoder99' (handle pattern) → name=None in signal; email still taken."""
    gitconfig = tmp_path / ".gitconfig"
    gitconfig.write_text("[user]\n    name = coolcoder99\n    email = owner@example.com\n")

    import pathlib

    monkeypatch.setattr(pathlib.Path, "home", classmethod(lambda cls: tmp_path))

    reader = MacOSSignalReader()
    signal = _ORIG_READ_GIT_CONFIG(reader)

    assert signal is not None
    assert signal.name is None
    assert "owner@example.com" in signal.emails


@pytest.mark.unit
def test_git_real_name_taken(monkeypatch, tmp_path) -> None:
    """Git user.name 'Alice Example' (multi-word) → name='Alice Example' in signal."""
    gitconfig = tmp_path / ".gitconfig"
    gitconfig.write_text("[user]\n    name = Alice Example\n    email = alice@example.com\n")

    import pathlib

    monkeypatch.setattr(pathlib.Path, "home", classmethod(lambda cls: tmp_path))

    reader = MacOSSignalReader()
    signal = _ORIG_READ_GIT_CONFIG(reader)

    assert signal is not None
    assert signal.name == "Alice Example"
    assert "alice@example.com" in signal.emails


# ── Task 3.x: computer name parsing ──────────────────────────────────────────


def _parse_computer_name(raw: str) -> str | None:
    """Mirror of the parsing logic in MacOSSignalReader.read_computer_name."""
    name = raw.strip()
    match = _re.match(r"^([A-Za-z][A-Za-z-]*)'s?\s", name)
    if not match:
        return None
    candidate = match.group(1)
    if candidate.lower() in ("the", "my", "a", "an"):
        return None
    return candidate


@pytest.mark.unit
def test_read_computer_name_possessive() -> None:
    assert _parse_computer_name("Alice's MacBook Pro") == "Alice"


@pytest.mark.unit
def test_read_computer_name_no_possessive() -> None:
    assert _parse_computer_name("MacBook Pro") is None


# ── Task 4.7: bootstrap family stubs from FamilySharingReader ────────────────


@pytest.mark.unit
def test_bootstrap_family_stubs_from_family_sharing() -> None:
    """FamilySharingReader returning organizer + child → 2 BootstrapFamilyStubs."""

    class _MockFamily:
        def read(self) -> list[FamilySharingParticipant]:
            return [
                FamilySharingParticipant(
                    name="Spouse Example",
                    role="organizer",
                    age=None,
                    inferred_relation="spouse_or_partner",
                    confidence=0.80,
                ),
                FamilySharingParticipant(
                    name="Kid Example",
                    role=None,
                    age=8,
                    inferred_relation="child",
                    confidence=0.90,
                ),
            ]

    conn = _fresh_conn()
    bootstrap = _make_bootstrap(family_reader=_MockFamily())
    result = bootstrap.run(conn)

    assert result.family_stub_count == 2
    stubs = bootstrap.get_family_stubs()
    assert len(stubs) == 2
    relations = {s.inferred_relation for s in stubs}
    assert "spouse_or_partner" in relations
    assert "child" in relations

    # Persons stubs should exist in DB
    persons = conn.execute("SELECT preferred_name FROM persons WHERE is_owner = 0").fetchall()
    names = {row[0] for row in persons}
    assert "Spouse Example" in names
    assert "Kid Example" in names


# ── Task 4.8: work domains from read_accounts_db ─────────────────────────────


@pytest.mark.unit
def test_bootstrap_work_domains_from_accounts_db_signal() -> None:
    """Bootstrap with accounts_db work domain signal → get_bootstrap_work_domains() returns it."""
    signal_reader = _StaticSignalReader(
        {
            "accounts_db": OwnerSignal(
                name="Alice Example",
                emails=["alice@icloud.com", "alice@workcorp.example.com"],
                confidence=0.97,
                source="accounts_db",
                work_domains=["workcorp.example.com"],
            ),
        }
    )
    conn = _fresh_conn()
    bootstrap = _make_bootstrap(signal_reader=signal_reader)
    bootstrap.run(conn)

    domains = bootstrap.get_work_domains()
    assert "workcorp.example.com" in domains


# ── Task 4.9: bootstrap idempotency for family stubs ─────────────────────────


@pytest.mark.unit
def test_bootstrap_family_stubs_idempotent() -> None:
    """Run bootstrap twice with same family data → same stubs, no duplicate persons rows."""

    class _MockFamily:
        def read(self) -> list[FamilySharingParticipant]:
            return [
                FamilySharingParticipant(
                    name="Partner Example",
                    role="organizer",
                    age=None,
                    inferred_relation="spouse_or_partner",
                    confidence=0.80,
                ),
            ]

    conn = _fresh_conn()
    b1 = _make_bootstrap(family_reader=_MockFamily())
    b1.run(conn)

    b2 = _make_bootstrap(family_reader=_MockFamily())
    b2.run(conn)

    persons_count = conn.execute(
        "SELECT COUNT(*) FROM persons WHERE is_owner = 0",
    ).fetchone()[0]
    assert persons_count == 1  # not duplicated


# ── Task 5.x: FamilySharingReader role mapping ───────────────────────────────


@pytest.mark.unit
def test_family_sharing_infer_relation_role_mapping() -> None:
    assert _infer_relation("organizer", None) == ("spouse_or_partner", 0.80)
    assert _infer_relation("parent_guardian", None) == ("parent", 0.85)
    assert _infer_relation(None, 10) == ("child", 0.90)
    assert _infer_relation(None, 25) == ("unknown", 0.40)
    assert _infer_relation(None, None) == ("unknown", 0.30)


# ── Tasks 5.x: label mapping ──────────────────────────────────────────────────


@pytest.mark.unit
def test_label_map_wife_to_spouse_or_partner() -> None:
    assert _LABEL_TO_RELATION["wife"] == "spouse_or_partner"


@pytest.mark.unit
def test_label_map_son_marker_to_child() -> None:
    assert _LABEL_TO_RELATION["_$!<son>!$_"] == "child"


@pytest.mark.unit
def test_label_map_unknown_label_not_in_map() -> None:
    assert "co-founder" not in _LABEL_TO_RELATION


# ── Task 5.x: CNAuthorizationStatus denied ───────────────────────────────────


@pytest.mark.unit
def test_contacts_me_reader_denied_returns_empty() -> None:
    """CNAuthorizationStatusDenied → returns empty MeCardData, no exception."""
    reader = ContactsMeProactiveReader()
    with patch.dict(
        "sys.modules",
        {
            "Contacts": MagicMock(
                CNContactStore=MagicMock(
                    authorizationStatusForEntityType_=MagicMock(return_value=2)
                ),
            )
        },
    ):
        result = reader.read()
    assert isinstance(result, MeCardData)
    assert result.contact_relations == []
    assert result.emails == []


# ── Task 9.5: all signals fail → WARNING, no exception ────────────────────────


@pytest.mark.unit
def test_bootstrap_all_signals_fail_no_exception(caplog: pytest.LogCaptureFixture) -> None:
    """All signal sources fail → no exception, get_owner_id() returns None."""
    import logging

    conn = _fresh_conn()
    with caplog.at_level(logging.WARNING, logger="universal_contacts.bootstrap"):
        result = _make_bootstrap(signal_reader=_NullSignalReader()).run(conn)

    assert result.owner_stamped is False
    assert storage.get_owner_id(conn) is None
    assert "owner_bootstrap_no_signals" in caplog.text


# ── Task 9.6: determinism ─────────────────────────────────────────────────────


@pytest.mark.unit
def test_bootstrap_deterministic_same_candidates_no_stamp() -> None:
    """Same inputs → identical ranked candidates and NO owner stamped (inference never stamps)."""
    signal_reader = _StaticSignalReader(
        {
            "mobileme": OwnerSignal(
                name="Bob Example",
                emails=["bob@example.com"],
                confidence=0.95,
                source="mobileme_accounts",
            ),
        }
    )

    conn_a = _fresh_conn()
    conn_b = _fresh_conn()
    bootstrap_a = _make_bootstrap(signal_reader=signal_reader, now=NOW)
    bootstrap_b = _make_bootstrap(signal_reader=signal_reader, now=NOW)
    bootstrap_a.run(conn_a)
    bootstrap_b.run(conn_b)

    # explicit-owner-self-identification: inference produces candidates, never stamps the owner.
    assert storage.get_owner_id(conn_a) is None
    assert storage.get_owner_id(conn_b) is None
    count_a = conn_a.execute("SELECT COUNT(*) FROM persons WHERE is_owner = 1").fetchone()[0]
    count_b = conn_b.execute("SELECT COUNT(*) FROM persons WHERE is_owner = 1").fetchone()[0]
    assert count_a == count_b == 0
    cands_a = [(c.email, c.confidence) for c in bootstrap_a.get_owner_candidates()]
    cands_b = [(c.email, c.confidence) for c in bootstrap_b.get_owner_candidates()]
    assert cands_a == cands_b
    assert cands_a == [("bob@example.com", pytest.approx(0.95))]


# ── Bootstrap stamps owner + idempotency ─────────────────────────────────────


@pytest.mark.unit
def test_bootstrap_emits_candidate_no_stamp() -> None:
    """Bootstrap with Apple ID signal → ranked candidate emitted, NO owner stamped."""
    signal_reader = _StaticSignalReader(
        {
            "mobileme": OwnerSignal(
                name="Alice Example",
                emails=["alice@example.com"],
                confidence=0.95,
                source="mobileme_accounts",
            ),
        }
    )
    conn = _fresh_conn()
    bootstrap = _make_bootstrap(signal_reader=signal_reader)
    result = bootstrap.run(conn)

    # explicit-owner-self-identification: inference never stamps the owner.
    assert result.owner_stamped is False
    assert storage.get_owner_id(conn) is None
    candidates = bootstrap.get_owner_candidates()
    assert result.owner_candidate_count == len(candidates) == 1
    assert candidates[0].email == "alice@example.com"


@pytest.mark.unit
def test_bootstrap_idempotent_candidates_no_stamp() -> None:
    """Run bootstrap twice → stable candidates, still no owner stamped, no duplicate persons."""
    signal_reader = _StaticSignalReader(
        {
            "mobileme": OwnerSignal(
                name="Alice Example",
                emails=["alice@example.com"],
                confidence=0.95,
                source="mobileme_accounts",
            ),
        }
    )
    conn = _fresh_conn()
    bootstrap = _make_bootstrap(signal_reader=signal_reader)
    bootstrap.run(conn)
    cands_1 = [c.email for c in bootstrap.get_owner_candidates()]

    bootstrap.run(conn)
    cands_2 = [c.email for c in bootstrap.get_owner_candidates()]

    assert cands_1 == cands_2 == ["alice@example.com"]
    assert storage.get_owner_id(conn) is None
    count = conn.execute("SELECT COUNT(*) FROM persons WHERE is_owner = 1").fetchone()[0]
    assert count == 0


@pytest.mark.unit
def test_bootstrap_two_sources_agree_boosts_confidence() -> None:
    """Two sources agree on same email → candidate composite confidence = max + 0.05."""
    signal_reader = _StaticSignalReader(
        {
            "mobileme": OwnerSignal(
                name="Carol Example",
                emails=["carol@example.com"],
                confidence=0.95,
                source="mobileme_accounts",
            ),
            "git": OwnerSignal(
                name="Carol Example",
                emails=["carol@example.com"],
                confidence=0.75,
                source="git_config",
            ),
        }
    )
    conn = _fresh_conn()
    bootstrap = _make_bootstrap(signal_reader=signal_reader)
    signals = bootstrap._collect_owner_signals()
    candidates = bootstrap._build_owner_candidates(conn, signals)
    assert len(candidates) == 1
    assert candidates[0].confidence == pytest.approx(0.95 + 0.05, abs=1e-6)


# ── PeopleEngine integration ──────────────────────────────────────────────────


@pytest.mark.unit
def test_engine_initialize_with_mock_readers_emits_candidates_no_stamp() -> None:
    """PeopleEngine.initialize() → candidates exposed, NO owner stamped (must be confirmed)."""
    from universal_contacts.engine import PeopleEngine

    engine = PeopleEngine(
        db_path=":memory:",
        now=NOW,
        signal_reader=_StaticSignalReader(
            {
                "mobileme": OwnerSignal(
                    name="Dave Example",
                    emails=["dave@example.com"],
                    confidence=0.95,
                    source="mobileme_accounts",
                ),
            }
        ),
        family_reader=_NullFamilyReader(),
        me_reader=_NullMeReader(),
    )
    engine.initialize()
    assert engine.get_owner_id() is None
    assert engine.has_confirmed_owner() is False
    candidates = engine.get_owner_candidates()
    assert [c.email for c in candidates] == ["dave@example.com"]


@pytest.mark.unit
def test_engine_initialize_twice_same_owner() -> None:
    """initialize() twice (restart simulation) → same owner canonical_id, no error."""
    from universal_contacts.engine import PeopleEngine

    signal_reader = _StaticSignalReader(
        {
            "mobileme": OwnerSignal(
                name="Eve Example",
                emails=["eve@example.com"],
                confidence=0.95,
                source="mobileme_accounts",
            ),
        }
    )
    engine = PeopleEngine(
        db_path=":memory:",
        now=NOW,
        signal_reader=signal_reader,
        family_reader=_NullFamilyReader(),
        me_reader=_NullMeReader(),
    )
    engine.initialize()
    owner_id_1 = engine.get_owner_id()

    engine.initialize()
    owner_id_2 = engine.get_owner_id()
    assert owner_id_1 == owner_id_2


@pytest.mark.unit
def test_bootstrap_contacts_me_expands_owner_identities() -> None:
    """contacts_me co-membership (seeded by base account emails) surfaces the owner's additional
    emails as candidates — onboarding links all disparate identities to one owner."""
    signal_reader = _StaticSignalReader(
        {
            "accounts_db": OwnerSignal(
                name="Carol Example",
                emails=["carol@example.com"],
                confidence=0.97,
                source="accounts_db",
            ),
            "contacts_me": OwnerSignal(
                name="Carol L. Example",
                emails=["carol@example.com", "carol@work.example.org", "c.example@example.net"],
                confidence=0.90,
                source="contacts_me",
            ),
        }
    )
    conn = _fresh_conn()
    bootstrap = _make_bootstrap(signal_reader=signal_reader)
    signals = bootstrap._collect_owner_signals()
    # The base account email seeds the Contacts reader, which is appended as a contacts_me signal.
    assert any(s.source == "contacts_me" for s in signals)
    candidates = bootstrap._build_owner_candidates(conn, signals)
    assert {c.email for c in candidates} == {
        "carol@example.com",
        "carol@work.example.org",
        "c.example@example.net",
    }


@pytest.mark.unit
def test_bootstrap_no_base_emails_skips_contacts_expansion() -> None:
    """With no known owner email to seed from, the Contacts reader is not consulted (nothing to
    expand from) — no candidates fabricated."""
    signal_reader = _StaticSignalReader(
        {
            "contacts_me": OwnerSignal(
                name="Nobody",
                emails=["should-not@appear.example"],
                confidence=0.9,
                source="contacts_me",
            )
        }
    )
    bootstrap = _make_bootstrap(signal_reader=signal_reader)
    signals = bootstrap._collect_owner_signals()
    assert all(s.source != "contacts_me" for s in signals)
