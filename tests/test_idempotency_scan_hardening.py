"""Query-plan idempotency hardening (identity-idempotency-scan-hardening, E080).

The identity projection log and the merge-candidate table must enforce write idempotency /
pair-uniqueness through a deterministic key lookup — never a full-table existence preselect.
These tests prove the query PLANs never full-scan the (encrypted-in-prod) identity tables, that
the writes are idempotent, and that the migration deterministically dedupes duplicate pairs before
adding the UNIQUE index.
"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime

import pytest

from universal_contacts import storage
from universal_contacts.schemas.evidence import IdentitySignal
from universal_contacts.schemas.identity import IdentifierType, IdentityName, RawIdentifier

_NOW = datetime(2024, 6, 1, 12, 0, 0, tzinfo=UTC)
_NOW_STR = _NOW.isoformat()


def _db() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    storage.create_tables(conn)
    return conn


def _email_signal(name: str, email: str, source: str = "test") -> IdentitySignal:
    return IdentitySignal(
        source=source,
        is_self=False,
        identifiers=[
            RawIdentifier(
                identifier_type=IdentifierType.email, value=email, source=source, observed_at=_NOW
            ),
        ],
        co_occurrence_context=f"{source} identity",
        display_name=IdentityName(value=name, source=source, confidence=0.8),
        observed_at=_NOW,
    )


def _plan_text(conn: sqlite3.Connection, sql: str) -> str:
    params = (None,) * sql.count("?")
    rows = conn.execute("EXPLAIN QUERY PLAN " + sql, params).fetchall()
    return " ".join(str(row[-1]) for row in rows)


@pytest.mark.unit
def test_append_identity_finding_plan_has_no_scan() -> None:
    """Task 1.1 — the append idempotency statement must not SCAN identity_candidate_findings."""
    conn = _db()
    plan = _plan_text(conn, storage.APPEND_IDENTITY_FINDING_SQL)
    assert "SCAN identity_candidate_findings" not in plan, plan
    # The sanctioned pre-check probes the PRIMARY KEY, never content_hash.
    exists_plan = _plan_text(conn, storage.IDENTITY_FINDING_EXISTS_SQL)
    assert "SCAN identity_candidate_findings" not in exists_plan, exists_plan


@pytest.mark.unit
def test_merge_candidate_dedup_plan_has_no_scan() -> None:
    """Task 1.2 — the merge-candidate pair dedup statements must not SCAN merge_candidates."""
    conn = _db()
    insert_plan = _plan_text(conn, storage.INSERT_MERGE_CANDIDATE_SQL)
    assert "SCAN merge_candidates" not in insert_plan, insert_plan
    exists_plan = _plan_text(conn, storage.CANDIDATE_PAIR_EXISTS_SQL)
    assert "SCAN merge_candidates" not in exists_plan, exists_plan
    assert "idx_merge_candidates_pair" in exists_plan, exists_plan


@pytest.mark.unit
def test_append_identity_finding_is_idempotent() -> None:
    """Task 1.3 / 2.3 — appending the same content twice inserts exactly one row (PK dedup)."""
    conn = _db()
    signal = _email_signal("Alice Example", "alice@example.com")
    id1 = storage.append_identity_candidate_finding(conn, signal, _NOW_STR)
    id2 = storage.append_identity_candidate_finding(conn, signal, _NOW_STR)
    assert id1 == id2
    assert id1.startswith("identity-")
    assert storage.count_identity_candidates(conn) == 1
    # A PK collision is a true content duplicate by construction: the id is a pure function of the
    # content hash, so the ignored second insert cannot mask a distinct finding.
    content_hash = id1[len("identity-") :]
    assert content_hash  # non-empty
    row = conn.execute(
        "SELECT content_hash FROM identity_candidate_findings WHERE id = ?", (id1,)
    ).fetchone()
    assert row["content_hash"] == content_hash


@pytest.mark.unit
def test_merge_candidate_pair_deduped_either_order() -> None:
    """Task 1.3 — queueing {a,b} then {b,a} yields exactly one merge candidate."""
    conn = _db()
    a = "11111111-1111-4111-8111-111111111111"
    b = "22222222-2222-4222-8222-222222222222"
    # Pending counts only pairs whose two people are live rows (dead pairs are not askable).
    for cid in (a, b):
        conn.execute(
            "INSERT INTO persons (id, preferred_name, is_owner, created_at, updated_at) "
            "VALUES (?, 'Pat Example', 0, ?, ?)",
            (cid, _NOW_STR, _NOW_STR),
        )
    inserted_1 = storage.insert_merge_candidate(conn, "cand-1", a, b, 0.9, {"name": True}, _NOW_STR)
    inserted_2 = storage.insert_merge_candidate(conn, "cand-2", b, a, 0.8, {"name": True}, _NOW_STR)
    assert inserted_1 is True
    assert inserted_2 is False  # same unordered pair — INSERT OR IGNORE collided
    assert storage.count_pending_candidates(conn) == 1
    assert storage.candidate_pair_exists(conn, a, b) is True
    assert storage.candidate_pair_exists(conn, b, a) is True


@pytest.mark.unit
def test_canonical_pair_key_is_order_independent() -> None:
    a = "aaaa1111-1111-4111-8111-111111111111"
    b = "bbbb2222-2222-4222-8222-222222222222"
    assert storage.canonical_pair_key(a, b) == storage.canonical_pair_key(b, a)


@pytest.mark.unit
def test_migration_dedupes_duplicate_pairs_before_unique_index() -> None:
    """Task 6.2 — a seeded DB with duplicate pairs is deterministically deduped by the migration."""
    # Build a merge_candidates table WITHOUT the canonical_pair_key column/index (pre-migration
    # shape), seed two rows for the same unordered pair, then run the migration.
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        """CREATE TABLE merge_candidates (
            id TEXT PRIMARY KEY NOT NULL,
            a_canonical_id TEXT NOT NULL,
            b_canonical_id TEXT NOT NULL,
            score REAL NOT NULL,
            reasons TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL DEFAULT ''
        )"""
    )
    a = "11111111-1111-4111-8111-111111111111"
    b = "22222222-2222-4222-8222-222222222222"
    # Duplicate pair in opposite orders, different scores — the higher score must survive.
    conn.execute(
        "INSERT INTO merge_candidates "
        "(id, a_canonical_id, b_canonical_id, score, reasons, status, created_at) "
        "VALUES (?, ?, ?, ?, '{}', 'pending', ?)",
        ("low", a, b, 0.5, _NOW_STR),
    )
    conn.execute(
        "INSERT INTO merge_candidates "
        "(id, a_canonical_id, b_canonical_id, score, reasons, status, created_at) "
        "VALUES (?, ?, ?, ?, '{}', 'pending', ?)",
        ("high", b, a, 0.9, _NOW_STR),
    )
    conn.commit()

    storage._migrate_merge_candidate_canonical_pair_key(conn)

    rows = conn.execute("SELECT id FROM merge_candidates").fetchall()
    assert [r["id"] for r in rows] == ["high"]  # highest score survived, duplicate removed
    # The UNIQUE index now exists and is enforced.
    key = storage.canonical_pair_key(a, b)
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO merge_candidates "
            "(id, a_canonical_id, b_canonical_id, score, reasons, status, "
            "canonical_pair_key, created_at) VALUES (?, ?, ?, ?, '{}', 'pending', ?, ?)",
            ("dupe", a, b, 0.1, key, _NOW_STR),
        )


@pytest.mark.unit
def test_migration_is_idempotent() -> None:
    """Task 6.2 — running create_tables (with the migration) twice does not error."""
    conn = _db()
    storage.create_tables(conn)  # second run — must be a no-op, no error
    conn.commit()


@pytest.mark.unit
def test_trim_identity_candidate_findings_bounds_the_log() -> None:
    """Task 4.1 — the retention trim removes oldest-first beyond the bound (rebuildable log)."""
    conn = _db()
    for i in range(10):
        signal = _email_signal(f"Person {i}", f"person{i}@example.com")
        emitted = datetime(2024, 6, 1, 12, i, 0, tzinfo=UTC).isoformat()
        storage.append_identity_candidate_finding(conn, signal, emitted)
    assert storage.count_identity_candidates(conn) == 10
    removed = storage.trim_identity_candidate_findings(conn, max_rows=4)
    assert removed == 6
    assert storage.count_identity_candidates(conn) == 4
    # Oldest removed: the surviving rows are the most-recently emitted.
    survivors = conn.execute(
        "SELECT emitted_at FROM identity_candidate_findings ORDER BY emitted_at ASC"
    ).fetchall()
    assert survivors[0]["emitted_at"].endswith("12:06:00+00:00")


@pytest.mark.unit
def test_people_store_stats_reports_rows_without_pii() -> None:
    """Task 5.1 — stats reports per-table rowcounts + sizes, no content/PII."""
    conn = _db()
    for i in range(3):
        signal = _email_signal(f"Person {i}", f"person{i}@example.com")
        storage.append_identity_candidate_finding(conn, signal, _NOW_STR)
    report = storage.people_store_stats(conn)
    assert report["total_bytes"] > 0
    findings = next(t for t in report["tables"] if t["table"] == "identity_candidate_findings")
    assert findings["rows"] == 3
    # No table entry leaks row content — only table name / rows / size_bytes keys.
    for entry in report["tables"]:
        assert set(entry.keys()) == {"table", "rows", "size_bytes"}
