"""``schemas.db``: read-only helpers, ``BaseDB`` connections, migrations, contract self-check."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import ClassVar

import pytest

from universal_contacts.schemas import db as db_mod
from universal_contacts.schemas.db import (
    BaseDB,
    ReaderTrace,
    TableCategory,
    connect_readonly,
    readonly_connection,
)
from universal_contacts.schemas.errors import StorageError

NOW = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)


def _make_db(path: Path) -> None:
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, name TEXT)")
    conn.execute("INSERT INTO t (name) VALUES ('Zorvex')")
    conn.commit()
    conn.close()


class _DemoDB(BaseDB):
    engine_name: ClassVar[str] = "demo"
    TABLE_CATEGORIES: ClassVar[dict[str, TableCategory]] = {
        "raw_items": TableCategory.INGESTED_RAW,
        "derived_items": TableCategory.DERIVED,
        "fts_like": TableCategory.STRUCTURAL_EXCEPTION,
    }


# ── read-only helpers ────────────────────────────────────────────────────────


@pytest.mark.unit
def test_readonly_connection_missing_file_raises_typed(tmp_path: Path) -> None:
    with pytest.raises(StorageError, match="does not exist") as info:
        readonly_connection(tmp_path / "absent.db")
    assert info.value.details["step"] == "connect_readonly"


@pytest.mark.unit
def test_connect_readonly_reads_rows_and_rejects_writes(tmp_path: Path) -> None:
    path = tmp_path / "foreign.db"
    _make_db(path)
    with connect_readonly(path) as conn:
        assert conn.execute("SELECT name FROM t").fetchone()["name"] == "Zorvex"
        with pytest.raises(sqlite3.OperationalError):
            conn.execute("INSERT INTO t (name) VALUES ('x')")


@pytest.mark.unit
def test_readonly_connection_closes_when_setup_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "foreign.db"
    _make_db(path)
    opened: list[sqlite3.Connection] = []
    real_connect = sqlite3.connect

    def spy_connect(*args: object, **kwargs: object) -> sqlite3.Connection:
        conn = real_connect(*args, **kwargs)  # type: ignore[arg-type]
        opened.append(conn)
        return conn

    def boom(conn: sqlite3.Connection) -> None:
        raise sqlite3.OperationalError("pragma refused")

    monkeypatch.setattr(db_mod.sqlite3, "connect", spy_connect)
    monkeypatch.setattr(db_mod, "set_query_only", boom)
    with pytest.raises(sqlite3.OperationalError, match="pragma refused"):
        readonly_connection(path)
    with pytest.raises(sqlite3.ProgrammingError):  # closed
        opened[0].execute("SELECT 1")


@pytest.mark.unit
def test_reader_trace_rejects_blank_declaration() -> None:
    ReaderTrace("owner", "shape", "predicate", "degraded")
    with pytest.raises(StorageError, match="degraded_state"):
        ReaderTrace("owner", "shape", "predicate", "   ")


# ── BaseDB.connection ────────────────────────────────────────────────────────


@pytest.mark.unit
def test_memory_connection_is_shared_and_commits() -> None:
    db = _DemoDB(":memory:")
    with db.connection() as conn:
        conn.execute("CREATE TABLE x (v TEXT)")
        conn.execute("INSERT INTO x VALUES ('kept')")
    with db.connection() as conn:
        assert conn.execute("SELECT v FROM x").fetchone()[0] == "kept"


@pytest.mark.unit
def test_memory_connection_sqlite_error_rolls_back_as_storage_error() -> None:
    db = _DemoDB(":memory:")
    with db.connection() as conn:
        conn.execute("CREATE TABLE x (v TEXT)")
    with pytest.raises(StorageError, match="DB error in demo"), db.connection() as conn:
        conn.execute("INSERT INTO x VALUES ('lost')")
        conn.execute("SELECT * FROM no_such_table")
    with db.connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM x").fetchone()[0] == 0


@pytest.mark.unit
def test_memory_connection_other_error_rolls_back_and_propagates() -> None:
    db = _DemoDB(":memory:")
    with db.connection() as conn:
        conn.execute("CREATE TABLE x (v TEXT)")
    with pytest.raises(KeyError), db.connection() as conn:
        conn.execute("INSERT INTO x VALUES ('lost')")
        raise KeyError("boom")
    with db.connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM x").fetchone()[0] == 0


@pytest.mark.unit
def test_file_connection_commits_rolls_back_and_wraps_sqlite_errors(tmp_path: Path) -> None:
    db = _DemoDB(str(tmp_path / "store.db"))
    with db.connection() as conn:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        conn.execute("CREATE TABLE x (v TEXT)")
        conn.execute("INSERT INTO x VALUES ('kept')")
    with pytest.raises(KeyError), db.connection() as conn:
        conn.execute("INSERT INTO x VALUES ('lost')")
        raise KeyError("boom")
    with pytest.raises(StorageError, match="DB error in demo"), db.connection() as conn:
        conn.execute("SELECT * FROM no_such_table")
    with db.connection() as conn:
        assert [r[0] for r in conn.execute("SELECT v FROM x")] == ["kept"]


# ── migrations ───────────────────────────────────────────────────────────────


@pytest.mark.unit
def test_add_column_if_missing_is_idempotent_and_tolerates_duplicate_race() -> None:
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE t (id INTEGER)")
    BaseDB.add_column_if_missing(conn, "t", "note", "TEXT")
    BaseDB.add_column_if_missing(conn, "t", "note", "TEXT")  # already present → no-op
    assert [r[1] for r in conn.execute("PRAGMA table_info(t)")] == ["id", "note"]


class _RacyConn:
    """Reports no columns, then fails the ALTER — models a concurrent migration."""

    def __init__(self, message: str) -> None:
        self.message = message

    def execute(self, sql: str) -> list[tuple[object, ...]]:
        if sql.startswith("PRAGMA"):
            return []
        raise sqlite3.OperationalError(self.message)


@pytest.mark.unit
def test_add_column_if_missing_swallows_only_duplicate_column() -> None:
    BaseDB.add_column_if_missing(_RacyConn("duplicate column name: note"), "t", "note", "TEXT")  # type: ignore[arg-type]
    with pytest.raises(sqlite3.OperationalError, match="disk I/O"):
        BaseDB.add_column_if_missing(_RacyConn("disk I/O error"), "t", "note", "TEXT")  # type: ignore[arg-type]


@pytest.mark.unit
def test_rename_column_if_exists() -> None:
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE t (old_name TEXT)")
    BaseDB.rename_column_if_exists(conn, "t", "absent", "whatever")  # no-op
    BaseDB.rename_column_if_exists(conn, "t", "old_name", "new_name")
    assert [r[1] for r in conn.execute("PRAGMA table_info(t)")] == ["new_name"]
    conn.execute("ALTER TABLE t ADD COLUMN old_name TEXT")
    with pytest.raises(StorageError, match="both columns exist"):
        BaseDB.rename_column_if_exists(conn, "t", "old_name", "new_name")


# ── audit columns + contract self-check ──────────────────────────────────────


@pytest.mark.unit
def test_now_stamp_and_with_audit_columns() -> None:
    db = _DemoDB(":memory:")
    assert db.now_stamp(NOW) == "2026-01-02T03:04:05.000000+00:00"
    assert db.now_stamp().endswith("+00:00")
    fresh = db.with_audit_columns({"a": 1}, now=NOW)
    assert fresh == {"a": 1, "created_at": db.now_stamp(NOW), "updated_at": db.now_stamp(NOW)}
    kept = db.with_audit_columns({"created_at": "earlier"}, now=NOW)
    assert kept["created_at"] == "earlier"
    update = db.with_audit_columns({}, now=NOW, is_update=True)
    assert update == {"updated_at": db.now_stamp(NOW)}


@pytest.mark.unit
def test_assert_table_categories_reports_every_contract_problem() -> None:
    db = _DemoDB(":memory:")
    with db.connection() as conn:
        conn.executescript(
            """
            CREATE TABLE raw_items (id INTEGER, created_at TEXT, updated_at TEXT);
            CREATE TABLE derived_items (id INTEGER, created_at TEXT, ingested_at TEXT);
            CREATE TABLE fts_like (id INTEGER);
            CREATE TABLE undeclared (id INTEGER);
            CREATE TABLE _private (id INTEGER);
            CREATE TABLE archive_cold (id INTEGER);
            CREATE TABLE analyzer_windows (id INTEGER);
            """
        )
        problems = db.assert_table_categories(conn)
    assert problems == [
        "demo.derived_items: missing updated_at",
        "demo.derived_items: ingested_at only allowed on INGESTED_RAW",
        "demo.raw_items: INGESTED_RAW missing ingested_at",
        "demo.undeclared: no TABLE_CATEGORIES entry",
    ]


@pytest.mark.unit
def test_sync_state_round_trip() -> None:
    db = _DemoDB(":memory:")
    with db.connection() as conn:
        conn.execute(
            "CREATE TABLE sync_state (source TEXT PRIMARY KEY, watermark TEXT, "
            "last_sync_at TEXT, created_at TEXT, updated_at TEXT)"
        )
        assert db.get_sync_watermark(conn, "contacts") is None
        assert db.get_last_sync_at(conn) is None
        db.set_sync_state(conn, "contacts", "w1", NOW)
        conn.execute(
            "INSERT INTO sync_state VALUES ('naive', NULL, '2025-01-01T00:00:00', 'x', 'x')"
        )
        assert db.get_sync_watermark(conn, "contacts") == "w1"
        assert db.get_last_sync_at(conn, "contacts") == NOW
        assert db.get_last_sync_at(conn, "naive") == datetime(2025, 1, 1, tzinfo=UTC)
        assert db.get_last_sync_at(conn) == NOW
        assert db.get_last_sync_at(conn, "absent") is None
