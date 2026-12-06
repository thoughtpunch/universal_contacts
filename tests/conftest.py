"""Shared pytest configuration.

Default run = unit + fixture tests only. Three tiers stay opt-in:

- ``--real-data``  → ``@pytest.mark.real_data`` (reads the owner's private data)
- ``--llm``        → ``@pytest.mark.llm`` (calls a real LLM)
- ``--real-api``   → ``@pytest.mark.real`` (calls a paid/remote enrichment API)
"""

import logging
from datetime import datetime
from pathlib import Path

import pytest

from universal_contacts.bootstrap.contacts_me_proactive import MeCardData
from universal_contacts.testing.factories import FROZEN_NOW
from universal_contacts.testing.mocks import (
    FakeLLM,
    MockEvidenceSink,
    MockIdentitySink,
    MockLLMProvider,
    MockPersonResolver,
    MockSecretStore,
)

_OPT_IN = {
    "llm": ("--llm", "LLM tests opt-in: run with --llm"),
    "real_data": ("--real-data", "Real-data tests opt-in: run with --real-data"),
    "real": ("--real-api", "Paid/remote API tests opt-in: run with --real-api"),
}


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--llm",
        action="store_true",
        default=False,
        help="Run @pytest.mark.llm tests (calls real APIs, costs money).",
    )
    parser.addoption(
        "--real-data",
        action="store_true",
        default=False,
        help="Run @pytest.mark.real_data tests (reads the owner's private data).",
    )
    parser.addoption(
        "--real-api",
        action="store_true",
        default=False,
        help="Run @pytest.mark.real tests (paid/remote enrichment APIs; needs credentials).",
    )


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    for item in items:
        for marker, (flag, reason) in _OPT_IN.items():
            if marker in item.keywords and not config.getoption(flag, default=False):
                item.add_marker(pytest.mark.skip(reason=reason))


@pytest.fixture(autouse=True)
def isolated_data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Point the data root at a per-test temp dir and chdir into it.

    No test may ever create or open a database under the real ``~/.universal_contacts``
    (or drop junk files in the repo root when a mock is passed where a path is expected).
    """
    monkeypatch.setenv("UNIVERSAL_CONTACTS_HOME", str(tmp_path / "uc_home"))
    monkeypatch.chdir(tmp_path)


@pytest.fixture(autouse=True)
def _restore_logger_propagation():
    """Restore ``propagate=True`` on the package logger before each test.

    ``setup_logging()`` sets ``propagate=False`` on the process-global package logger.
    That is correct at runtime, but it leaks across tests: a test that runs
    ``setup_logging()`` silently breaks a later ``caplog`` assertion which relies on
    records propagating to the root handler pytest installs.
    """
    logging.getLogger("universal_contacts").propagate = True
    yield


@pytest.fixture(autouse=True)
def _mock_bootstrap_os_readers(monkeypatch):
    """Patch macOS-specific bootstrap readers to return empty data in all tests.

    This isolates tests from the real macOS environment (Family Sharing,
    MobileMeAccounts plist, dscl, the Contacts Me card, etc.). Tests that specifically
    test bootstrap behavior override individual reader functions as needed.
    """
    reader = "universal_contacts.bootstrap.macos_reader.MacOSSignalReader"
    for method in (
        "read_accounts_db",
        "read_mobileme_accounts",
        "read_id_fullname",
        "read_dscl_realname",
        "read_git_config",
        "read_computer_name",
        "read_ssh_key_comments",
    ):
        monkeypatch.setattr(f"{reader}.{method}", lambda self: None)
    # Contacts co-membership reader — stubbed so tests never touch the real macOS Contacts (PII).
    monkeypatch.setattr(f"{reader}.read_contacts_me", lambda self, seed_emails: None)
    monkeypatch.setattr(
        "universal_contacts.bootstrap.family_sharing.FamilySharingReader.read",
        lambda self: [],
    )
    monkeypatch.setattr(
        "universal_contacts.bootstrap.contacts_me_proactive.ContactsMeProactiveReader.read",
        lambda self: MeCardData(),
    )
    # Also patch legacy standalone functions for backwards compat
    monkeypatch.setattr(
        "universal_contacts.bootstrap.family_sharing.read_family_sharing",
        lambda: [],
    )
    monkeypatch.setattr(
        "universal_contacts.bootstrap.contacts_me_proactive.read_me_card_relations",
        lambda: [],
    )


@pytest.fixture
def mock_resolver() -> MockPersonResolver:
    """MockPersonResolver with 5 pre-seeded entries."""
    return MockPersonResolver()


@pytest.fixture
def mock_identity_sink() -> MockIdentitySink:
    return MockIdentitySink()


@pytest.fixture
def mock_evidence_sink() -> MockEvidenceSink:
    return MockEvidenceSink()


@pytest.fixture
def mock_llm() -> MockLLMProvider:
    """MockLLMProvider with empty response map (non-strict)."""
    return MockLLMProvider()


@pytest.fixture
def fake_llm() -> FakeLLM:
    """Async FakeLLM matching the LLMProvider protocol (no canned value configured)."""
    return FakeLLM()


@pytest.fixture
def mock_secrets() -> MockSecretStore:
    """MockSecretStore with common test keys pre-seeded."""
    return MockSecretStore()


@pytest.fixture
def now() -> datetime:
    """Fixed 'now' timestamp for determinism: 2026-05-11T09:00:00Z (== FROZEN_NOW)."""
    return FROZEN_NOW


@pytest.fixture
def tmp_db() -> str:
    """In-memory SQLite path for engine DB tests."""
    return ":memory:"
