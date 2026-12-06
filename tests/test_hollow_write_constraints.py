"""Proof tests for hard DB constraints (task 5, pre-launch-hard-db-constraints).

Proves the people store *bites*: a hollow write (NULL or ``''``) to a REQUIRED column
raises ``sqlite3.IntegrityError``, a genuinely-sparse column still accepts NULL, and
``create_tables()`` is idempotent with deterministic rows.

Unlike the other engines, ``PeopleEngine`` manages its own ``sqlite3.Connection`` and
writes through the free functions in ``universal_contacts.storage`` — it does NOT go through
``BaseDB.connection()``, so there is no ``StorageError`` boundary to assert here. The
constraint is proven at the raw ``sqlite3.IntegrityError`` level (the hard backstop).
"""

from __future__ import annotations

import sqlite3

import pytest

from universal_contacts.storage import create_tables

# A representative REQUIRED column: persons.id is NOT NULL + CHECK (id <> '').
_REQUIRED_INSERT = (
    "INSERT INTO persons (id, preferred_name, created_at, updated_at) VALUES (?, ?, ?, ?)"
)
# A genuinely-sparse column: persons.owner_source is nullable (no owner provenance yet).
_SPARSE_INSERT = (
    "INSERT INTO persons (id, preferred_name, created_at, updated_at, owner_source) "
    "VALUES (?, ?, ?, ?, ?)"
)


def _conn() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.execute("PRAGMA foreign_keys=ON")
    create_tables(conn)
    return conn


@pytest.mark.unit
def test_valid_row_inserts() -> None:
    conn = _conn()
    conn.execute(
        _REQUIRED_INSERT, ("p1", "Placeholder", "2026-01-01T00:00:00Z", "2026-01-01T00:00:00Z")
    )
    # no error — a fully-populated row is accepted


@pytest.mark.unit
@pytest.mark.parametrize("bad", ["", None])
def test_hollow_write_required_column_raises_integrity_error(bad: object) -> None:
    conn = _conn()
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            _REQUIRED_INSERT,
            (bad, "Placeholder", "2026-01-01T00:00:00Z", "2026-01-01T00:00:00Z"),
        )


@pytest.mark.unit
def test_sparse_column_accepts_null() -> None:
    conn = _conn()
    conn.execute(
        _SPARSE_INSERT,
        ("p1", "Placeholder", "2026-01-01T00:00:00Z", "2026-01-01T00:00:00Z", None),
    )  # absence on a sparse column is valid


@pytest.mark.unit
def test_create_tables_is_idempotent() -> None:
    conn = _conn()
    before = sorted(
        r[0] for r in conn.execute("SELECT sql FROM sqlite_master WHERE sql IS NOT NULL")
    )
    create_tables(conn)
    after = sorted(
        r[0] for r in conn.execute("SELECT sql FROM sqlite_master WHERE sql IS NOT NULL")
    )
    assert before == after


@pytest.mark.unit
def test_same_input_twice_identical_rows() -> None:
    results: list[list[tuple[object, ...]]] = []
    for _ in range(2):
        conn = _conn()
        conn.execute(
            _REQUIRED_INSERT,
            ("p1", "Placeholder", "2026-01-01T00:00:00Z", "2026-01-01T00:00:00Z"),
        )
        results.append(
            [
                tuple(r)
                for r in conn.execute(
                    "SELECT id, preferred_name, created_at, updated_at FROM persons"
                )
            ]
        )
    assert results[0] == results[1]
