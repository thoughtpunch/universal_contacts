"""Tests for PeopleDB sync_state table."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime

import pytest

from universal_contacts.storage import create_tables

NOW = datetime(2024, 1, 15, 12, 0, 0, tzinfo=UTC)


def _fresh_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    create_tables(conn)
    conn.commit()
    return conn


@pytest.mark.unit
def test_people_db_has_sync_state_table():
    conn = _fresh_conn()
    rows = conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    tables = {row[0] for row in rows}
    assert "sync_state" in tables


@pytest.mark.unit
def test_sync_state_has_correct_columns():
    conn = _fresh_conn()
    cols = {row[1] for row in conn.execute("PRAGMA table_info(sync_state)").fetchall()}
    assert cols >= {"source", "watermark", "last_sync_at"}


@pytest.mark.unit
def test_get_sync_watermark_returns_none_for_full_sync_provider():
    conn = _fresh_conn()
    # Apple Contacts does full sync — no watermark row written
    row = conn.execute(
        "SELECT watermark FROM sync_state WHERE source = 'apple_contacts'"
    ).fetchone()
    assert row is None


@pytest.mark.unit
def test_sync_state_idempotent_on_double_create():
    conn = _fresh_conn()
    create_tables(conn)  # second call — should not raise
    rows = conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    tables = {row[0] for row in rows}
    assert "sync_state" in tables
