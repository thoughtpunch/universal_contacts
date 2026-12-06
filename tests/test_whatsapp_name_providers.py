"""Tests for free WhatsApp-local phone-enrichment name providers."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from pathlib import Path

import pytest

from universal_contacts.providers.phone_enrichment.whatsapp_names import (
    GroupMemberNameProvider,
    WhatsAppPushNameProvider,
)

pytestmark = pytest.mark.unit

NOW = datetime(2026, 6, 27, 9, 0, tzinfo=UTC)


def _db(path: Path) -> Path:
    with sqlite3.connect(path) as conn:
        conn.executescript(
            """
            CREATE TABLE ZWAPROFILEPUSHNAME (
                Z_PK INTEGER PRIMARY KEY,
                ZJID TEXT,
                ZPUSHNAME TEXT
            );
            CREATE TABLE ZWAGROUPMEMBER (
                Z_PK INTEGER PRIMARY KEY,
                ZMEMBERJID TEXT,
                ZCONTACTNAME TEXT,
                ZFIRSTNAME TEXT
            );
            INSERT INTO ZWAPROFILEPUSHNAME
            VALUES (1, '15550101234@s.whatsapp.net', '~Alice Push');
            INSERT INTO ZWAGROUPMEMBER
            VALUES (1, '15550101235@s.whatsapp.net', 'Bob Member', 'Bob');
            """
        )
    return path


def test_whatsapp_push_name_provider_reads_pushname_table(tmp_path: Path) -> None:
    provider = WhatsAppPushNameProvider(_db(tmp_path / "ChatStorage.sqlite"))

    result = provider.enrich("+15550101234", [], NOW)

    assert result is not None
    assert result.display_name == "Alice Push"
    assert result.name_source == "whatsapp_pushname"
    assert result.providers_used == ["WhatsAppPushNameProvider"]


def test_group_member_name_provider_reads_groupmember_table(tmp_path: Path) -> None:
    provider = GroupMemberNameProvider(_db(tmp_path / "ChatStorage.sqlite"))

    result = provider.enrich("+15550101235", [], NOW)

    assert result is not None
    assert result.display_name == "Bob Member"
    assert result.name_source == "whatsapp_group_member"
    assert result.providers_used == ["GroupMemberNameProvider"]


def test_whatsapp_name_providers_self_disable_without_db(tmp_path: Path) -> None:
    missing = tmp_path / "missing.sqlite"

    assert WhatsAppPushNameProvider(missing).enrich("+15550101234", [], NOW) is None
    assert GroupMemberNameProvider(missing).enrich("+15550101234", [], NOW) is None
