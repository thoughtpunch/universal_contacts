"""SQLite helpers for the people store (trimmed from Roselyn's ``universal_contacts.schemas.db``).

What survived the extraction:

- read-only connection helpers for *foreign* databases (``connect_readonly`` …) and the
  ``ReaderTrace`` declaration every such reader carries,
- ``connect_user_store`` — the ONE read-write connection factory for our own store,
- ``BaseDB`` — schema-migration statics, audit-column stamping, the table-category
  self-check, and ``sync_state`` accessors.

What did NOT survive: Roselyn's SQLCipher encrypted-store seam, key custody, cold-tier
archival, ingest revisions and analyzer windows. The store is plain SQLite today;
``connect_user_store`` is the seam where at-rest encryption would be re-introduced.
"""

from __future__ import annotations

import enum
import logging
import sqlite3
from collections.abc import Generator, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, fields
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, ClassVar

from universal_contacts.schemas.errors import StorageError
from universal_contacts.schemas.timestamps import iso_utc

# ── Read-only access to foreign SQLite databases ─────────────────────────────
#
# NOTE: read-only is NOT read-authorization. These helpers prevent writes; they do
# not decide which rows may be surfaced. Readers declare a `ReaderTrace` (below).


def readonly_uri(path: str | Path) -> str:
    """Canonical read-only SQLite URI for ``path`` (pass with ``uri=True`` / ATTACH)."""
    return f"file:{path}?mode=ro"


def set_query_only(conn: sqlite3.Connection) -> None:
    """Set ``PRAGMA query_only`` so every write on ``conn`` raises."""
    conn.execute("PRAGMA query_only = ON")


def readonly_connection(path: str | Path) -> sqlite3.Connection:
    """Open ``path`` strictly read-only and return the connection (caller closes).

    Raises:
        StorageError: if ``path`` does not exist — loud and typed instead of
            sqlite3's opaque "unable to open database file".
    """
    db_path = Path(path)
    if not db_path.exists():
        raise StorageError(
            f"Cannot open database read-only: {db_path} does not exist",
            details={
                "step": "connect_readonly",
                "db_path": str(db_path),
                "user_action": "The database has not been created yet.",
            },
        )
    conn = sqlite3.connect(readonly_uri(db_path), uri=True)
    try:
        set_query_only(conn)
        conn.row_factory = sqlite3.Row
    except BaseException:
        conn.close()
        raise
    return conn


@contextmanager
def connect_readonly(path: str | Path) -> Iterator[sqlite3.Connection]:
    """Open the SQLite database at ``path`` strictly read-only.

    Opens ``file:{path}?mode=ro`` (URI), sets ``PRAGMA query_only`` (any write
    raises ``sqlite3.OperationalError``), installs ``sqlite3.Row`` as the row
    factory, yields the connection, and closes it in a ``finally``.

    Raises:
        StorageError: if ``path`` does not exist.
    """
    conn = readonly_connection(path)
    try:
        yield conn
    finally:
        conn.close()


@dataclass(frozen=True)
class ReaderTrace:
    """Traceability declaration for one direct reader of a foreign database.

    ``connect_readonly`` guarantees no mutation; it does not authorize surfacing
    rows. Every module that reads a foreign database directly declares a
    module-level ``READER_TRACES: dict[str, ReaderTrace]`` (one entry per reader
    surface) so the read is traceable to its owning read model, its inclusion
    predicate, and its degraded-state behavior.
    """

    read_model_owner: str
    """The engine / read model / capability that owns this read shape."""

    read_shape: str
    """The canonical shape this reader returns (tables/columns/aggregates)."""

    inclusion_predicate: str
    """How owner/source effective-inclusion is applied — or why it does not apply."""

    degraded_state: str
    """Behavior when the DB is missing or the inclusion predicate cannot be evaluated."""

    def __post_init__(self) -> None:
        for f in fields(self):
            value = getattr(self, f.name)
            if not isinstance(value, str) or not value.strip():
                raise StorageError(
                    f"ReaderTrace.{f.name} must be a non-empty declaration",
                    details={"step": "reader_trace_validation", "field": f.name},
                )


# ── Our own store ────────────────────────────────────────────────────────────


def connect_user_store(
    path: str | Path,
    *,
    timeout: float = 15.0,
    check_same_thread: bool = True,
) -> sqlite3.Connection:
    """THE read-write connection factory for the people store.

    Plain SQLite today. This is the single seam where at-rest encryption
    (SQLCipher in Roselyn) would be re-introduced — callers keep writing
    ordinary ``sqlite3`` code either way.
    """
    return sqlite3.connect(str(path), timeout=timeout, check_same_thread=check_same_thread)


class TableCategory(enum.Enum):
    """Category of a table for the timestamp-column-naming contract.

    Drives which timestamp columns a table must declare:

    - ``INGESTED_RAW`` — rows vacuumed in from an external datasource. Require the
      universal ``created_at``/``updated_at`` PLUS ``ingested_at``; may carry
      ``source_created_at``/``source_updated_at``.
    - ``DERIVED`` — computed/projected from ingested data. Require ``created_at``/``updated_at``.
    - ``LOG_APPEND`` — append-only audit/log rows. Require ``created_at``/``updated_at``
      (``updated_at`` carried for uniformity; it equals ``created_at`` and never changes).
    - ``STATE_META`` — watermark/cache/config metadata. Require ``created_at``/``updated_at``
      for uniform legibility; the table's domain watermark/TTL column remains its functional field.
    - ``STRUCTURAL_EXCEPTION`` — a table that structurally cannot take the extra columns
      (e.g. an FTS5 virtual table); explicitly exempt from the column requirements.
    """

    INGESTED_RAW = "ingested_raw"
    DERIVED = "derived"
    LOG_APPEND = "log_append"
    STATE_META = "state_meta"
    STRUCTURAL_EXCEPTION = "structural_exception"


# Contract-owned timestamp column names.
TS_CREATED_AT = "created_at"
TS_UPDATED_AT = "updated_at"
TS_INGESTED_AT = "ingested_at"
TS_SOURCE_CREATED_AT = "source_created_at"
TS_SOURCE_UPDATED_AT = "source_updated_at"


class BaseDB:
    """Base class for a SQLite store's schema contract and helpers.

    Subclasses declare ``engine_name`` and ``TABLE_CATEGORIES``.
    """

    engine_name: ClassVar[str] = "base"

    # Per-table category declaration (timestamp-column-naming contract). Maps every table
    # this DB creates to its TableCategory. Subclasses MUST declare every table.
    TABLE_CATEGORIES: ClassVar[dict[str, TableCategory]] = {}

    def __init__(self, db_path: str) -> None:
        self._db_path = db_path
        self._logger = logging.getLogger(f"universal_contacts.db.{self.engine_name}")
        # For :memory: databases, maintain a single persistent connection so that
        # successive connection() calls share the same in-memory database.
        if db_path == ":memory:":
            self._mem_conn: sqlite3.Connection | None = sqlite3.connect(
                ":memory:", check_same_thread=False
            )
            self._mem_conn.row_factory = sqlite3.Row
            self._mem_conn.execute("PRAGMA foreign_keys=ON")
        else:
            self._mem_conn = None

    @property
    def db_path(self) -> str:
        """The on-disk path this database opens (``:memory:`` for in-memory)."""
        return self._db_path

    @contextmanager
    def connection(self) -> Generator[sqlite3.Connection, None, None]:
        """Yield a configured sqlite3.Connection (WAL + foreign keys + Row factory).

        Commits on success, rolls back on error. For ``:memory:`` databases a single
        persistent connection is reused.
        """
        if self._mem_conn is not None:
            conn = self._mem_conn
            try:
                yield conn
                conn.commit()
            except sqlite3.Error as exc:
                conn.rollback()
                raise StorageError(f"DB error in {self.engine_name}: {exc}") from exc
            except Exception:
                conn.rollback()
                raise
            return

        try:
            conn = connect_user_store(self._db_path, timeout=15)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA busy_timeout=15000")
            conn.execute("PRAGMA synchronous=NORMAL")  # safe with WAL; faster than FULL
            conn.execute("PRAGMA foreign_keys=ON")
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()
        except sqlite3.Error as exc:
            raise StorageError(f"DB error in {self.engine_name}: {exc}") from exc

    @staticmethod
    def add_column_if_missing(
        conn: sqlite3.Connection,
        table: str,
        name: str,
        ddl: str,
    ) -> None:
        """Add ``name`` to ``table`` with column definition ``ddl`` if it is absent.

        The canonical replacement for the hand-rolled ``PRAGMA table_info`` →
        conditional ``ALTER TABLE … ADD COLUMN`` migration idiom. Idempotent: a
        second call when the column already exists is a no-op.
        """
        cols = {row[1] for row in conn.execute(f'PRAGMA table_info("{table}")')}
        if name in cols:
            return
        try:
            conn.execute(f'ALTER TABLE "{table}" ADD COLUMN "{name}" {ddl}')
        except sqlite3.OperationalError as exc:
            if "duplicate column name" in str(exc).lower():
                return
            raise

    @staticmethod
    def rename_column_if_exists(
        conn: sqlite3.Connection,
        table: str,
        old_name: str,
        new_name: str,
    ) -> None:
        """Rename one column when an existing DB still uses the old schema vocabulary.

        This is intentionally strict: if both names exist, the migration is ambiguous and fails
        instead of leaving an alias/fallback shape in place.
        """
        cols = {row[1] for row in conn.execute(f'PRAGMA table_info("{table}")')}
        if old_name not in cols:
            return
        if new_name in cols:
            raise StorageError(
                f"Cannot rename {table}.{old_name} to {new_name}: both columns exist",
            )
        conn.execute(f'ALTER TABLE "{table}" RENAME COLUMN "{old_name}" TO "{new_name}"')

    @staticmethod
    def rename_table_if_exists(
        conn: sqlite3.Connection,
        old_name: str,
        new_name: str,
    ) -> None:
        """Rename one table when an existing DB still uses the old schema vocabulary."""
        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'",
            )
        }
        if old_name not in tables:
            return
        if new_name in tables:
            raise StorageError(f"Cannot rename {old_name} to {new_name}: both tables exist")
        conn.execute(f'ALTER TABLE "{old_name}" RENAME TO "{new_name}"')


    def now_stamp(self, now: datetime | None = None) -> str:
        """Return the canonical UTC ISO-8601 string for a write boundary.

        Defaults to a wall-clock read at the DB-write boundary (audit/provenance, exempt from
        the injected-now rule). Pass ``now`` only to pin it in a test/replay.
        """
        return iso_utc(now if now is not None else datetime.now(tz=UTC))

    def with_audit_columns(
        self,
        row: dict[str, Any],
        *,
        now: datetime | None = None,
        is_update: bool = False,
    ) -> dict[str, Any]:
        """Return ``row`` with ``created_at``/``updated_at`` set from one boundary stamp.

        ``created_at`` is only set when absent (so an update/upsert never rewrites it);
        ``updated_at`` is always set. Use from an engine's own INSERT/UPSERT builder.
        """
        stamp = self.now_stamp(now)
        out = dict(row)
        if not is_update and out.get(TS_CREATED_AT) is None:
            out[TS_CREATED_AT] = stamp
        out[TS_UPDATED_AT] = stamp
        return out

    def assert_table_categories(self, conn: sqlite3.Connection) -> list[str]:
        """Self-check: every created table has a declared category + its required columns.

        Returns a list of human-readable problems (empty = clean). Intended for a per-DB
        migration test. Mirrors the static conformance gate but runs against the live schema,
        so a table added without a TABLE_CATEGORIES entry (or missing created_at/updated_at/
        ingested_at) is caught even if its DDL is built dynamically.
        """
        problems: list[str] = []
        tables = {
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'",
            )
            if not str(r[0]).startswith("_")
            and not str(r[0]).endswith("_cold")
            and str(r[0]) != "analyzer_windows"
        }
        for table in sorted(tables):
            category = self.TABLE_CATEGORIES.get(table)
            if category is None:
                problems.append(f"{self.engine_name}.{table}: no TABLE_CATEGORIES entry")
                continue
            if category is TableCategory.STRUCTURAL_EXCEPTION:
                continue
            cols = {str(r[1]) for r in conn.execute(f"PRAGMA table_info({table})")}
            for required in (TS_CREATED_AT, TS_UPDATED_AT):
                if required not in cols:
                    problems.append(f"{self.engine_name}.{table}: missing {required}")
            if category is TableCategory.INGESTED_RAW and TS_INGESTED_AT not in cols:
                problems.append(
                    f"{self.engine_name}.{table}: INGESTED_RAW missing {TS_INGESTED_AT}",
                )
            if category is not TableCategory.INGESTED_RAW:
                for owned in (TS_INGESTED_AT, TS_SOURCE_CREATED_AT, TS_SOURCE_UPDATED_AT):
                    if owned in cols:
                        problems.append(
                            f"{self.engine_name}.{table}: {owned} only allowed on INGESTED_RAW",
                        )
        return problems

    # ── Multi-source sync state ───────────────────────────────────────────────
    # These methods require a sync_state table in the subclass migrations:
    #   CREATE TABLE IF NOT EXISTS sync_state (
    #       source       TEXT PRIMARY KEY,
    #       watermark    TEXT,
    #       last_sync_at TEXT NOT NULL
    #   )

    def get_sync_watermark(self, conn: sqlite3.Connection, source: str) -> str | None:
        """Return the stored watermark string for *source*, or None."""
        row = conn.execute(
            "SELECT watermark FROM sync_state WHERE source = ?",
            (source,),
        ).fetchone()
        return row[0] if row else None

    def get_last_sync_at(
        self,
        conn: sqlite3.Connection,
        source: str | None = None,
    ) -> datetime | None:
        """Return last successful sync timestamp for *source*.

        If source is None, returns the most recent timestamp across all sources.
        """
        if source is not None:
            row = conn.execute(
                "SELECT last_sync_at FROM sync_state WHERE source = ?",
                (source,),
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT last_sync_at FROM sync_state ORDER BY last_sync_at DESC LIMIT 1",
            ).fetchone()
        if row is None or row[0] is None:
            return None
        dt = datetime.fromisoformat(row[0])
        return dt if dt.tzinfo else dt.replace(tzinfo=UTC)

    def set_sync_state(
        self,
        conn: sqlite3.Connection,
        source: str,
        watermark: str | None,
        ts: datetime,
    ) -> None:
        """Upsert sync watermark and timestamp for *source*.

        Stamps the universal ``created_at`` (insert only) / ``updated_at`` (every write) audit
        columns from the write boundary, so every engine's ``sync_state`` satisfies the
        timestamp-column-naming contract without per-engine code.
        """
        stamp = self.now_stamp()
        conn.execute(
            """
            INSERT INTO sync_state (source, watermark, last_sync_at, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(source) DO UPDATE SET
                watermark    = excluded.watermark,
                last_sync_at = excluded.last_sync_at,
                updated_at   = excluded.updated_at
            """,
            (source, watermark, iso_utc(ts), stamp, stamp),
        )
