"""Tests for the title-name pollution repair (calendar titles / encoded blobs as names)."""

from __future__ import annotations

import sqlite3

import pytest

from universal_contacts import storage

NOW = "2026-07-02T00:00:00+00:00"


def _make_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    storage.create_tables(conn)
    return conn


def _add_person(conn: sqlite3.Connection, pid: str, name: str, email: str | None = None) -> None:
    conn.execute(
        "INSERT INTO persons (id, preferred_name, created_at, updated_at) VALUES (?, ?, ?, ?)",
        (pid, name, NOW, NOW),
    )
    if email:
        conn.execute(
            "INSERT INTO identifiers (canonical_id, identifier_type, value, normalized_value,"
            " source, observed_at) VALUES (?, 'email', ?, ?, 'apple_mail', ?)",
            (pid, email, email, NOW),
        )


def _add_variant(
    conn: sqlite3.Connection, pid: str, variant: str, source: str, count: int = 1
) -> None:
    conn.execute(
        "INSERT INTO name_variants (canonical_id, variant, source, observed_count,"
        " created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
        (pid, variant, source, count, NOW, NOW),
    )


@pytest.mark.unit
def test_title_variant_shared_by_three_people_is_removed_and_persons_renamed() -> None:
    conn = _make_conn()
    title = "Review voting items"
    for i in range(3):
        pid = f"p{i}"
        _add_person(conn, pid, title, email=f"person{i}@example.com")
        _add_variant(conn, pid, title, "apple_calendar", count=10)
    # One of them also has a real observed name — it must win the rename.
    _add_variant(conn, "p0", "Alice Example", "apple_mail", count=3)

    counts = storage.repair_title_name_pollution(conn, now=NOW, apply=True)

    assert counts["title_variants"] == 1
    assert counts["persons_renamed"] == 3
    rows = dict(conn.execute("SELECT id, preferred_name FROM persons").fetchall())
    assert rows["p0"] == "Alice Example"
    # No remaining variant → renamed from the email evidence, never the title.
    assert rows["p1"] != title
    assert rows["p2"] != title
    left = conn.execute(
        "SELECT COUNT(*) FROM name_variants WHERE variant = ?", (title,)
    ).fetchone()[0]
    assert left == 0


@pytest.mark.unit
def test_real_name_from_non_calendar_source_is_kept() -> None:
    conn = _make_conn()
    # Same string observed for 3 people via calendar — but ALSO via mail, so it
    # is a real (common) name, not a title.
    for i in range(3):
        pid = f"q{i}"
        _add_person(conn, pid, "David", email=f"david{i}@example.com")
        _add_variant(conn, pid, "David", "apple_calendar", count=5)
    # A 4th person observed the same string via MAIL → it is a real common name.
    _add_person(conn, "q3", "David", email="david3@example.com")
    _add_variant(conn, "q3", "David", "apple_mail", count=2)

    counts = storage.repair_title_name_pollution(conn, now=NOW, apply=True)

    assert counts["title_variants"] == 0
    assert counts["persons_renamed"] == 0
    rows = dict(conn.execute("SELECT id, preferred_name FROM persons").fetchall())
    assert all(v == "David" for v in rows.values())


@pytest.mark.unit
def test_encoded_blob_variant_is_removed_regardless_of_source() -> None:
    conn = _make_conn()
    _add_person(conn, "b0", "+EAA=")
    conn.execute(
        "INSERT INTO identifiers (canonical_id, identifier_type, value, normalized_value,"
        " source, observed_at) VALUES ('b0', 'whatsapp_user_jid', '123@lid', '123@lid',"
        " 'whatsapp_local', ?)",
        (NOW,),
    )
    _add_variant(conn, "b0", "+EAA=", "whatsapp_local")

    counts = storage.repair_title_name_pollution(conn, now=NOW, apply=True)

    assert counts["blob_variants"] == 1
    name = conn.execute("SELECT preferred_name FROM persons WHERE id='b0'").fetchone()[0]
    assert name == "123@lid"  # falls back to the identifier value, never the blob


@pytest.mark.unit
def test_dry_run_writes_nothing() -> None:
    conn = _make_conn()
    title = "Weekly Standup"
    for i in range(3):
        pid = f"d{i}"
        _add_person(conn, pid, title, email=f"d{i}@example.com")
        _add_variant(conn, pid, title, "apple_calendar")

    counts = storage.repair_title_name_pollution(conn, now=NOW, apply=False)

    assert counts["title_variants"] == 1
    assert counts["persons_renamed"] == 3  # what a real run WOULD rename
    rows = dict(conn.execute("SELECT id, preferred_name FROM persons").fetchall())
    assert all(v == title for v in rows.values())
    left = conn.execute(
        "SELECT COUNT(*) FROM name_variants WHERE variant = ?", (title,)
    ).fetchone()[0]
    assert left == 3


@pytest.mark.unit
def test_idempotent_second_run_is_noop() -> None:
    conn = _make_conn()
    title = "Design Sync"
    for i in range(3):
        pid = f"r{i}"
        _add_person(conn, pid, title, email=f"r{i}@example.com")
        _add_variant(conn, pid, title, "apple_calendar")

    storage.repair_title_name_pollution(conn, now=NOW, apply=True)
    second = storage.repair_title_name_pollution(conn, now=NOW, apply=True)

    assert second["title_variants"] == 0
    assert second["persons_renamed"] == 0
