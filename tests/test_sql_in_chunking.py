"""Variable-length SQL ``IN`` lists are bounded: no call can exceed SQLite's variable limit.

The connection's variable limit is lowered below the id count, so an unbatched statement
fails with "too many SQL variables". Synthetic data only.
"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta

import pytest

from universal_contacts import storage
from universal_contacts.engine import PeopleEngine, _split_seed_name
from universal_contacts.testing.factories import make_identifier, make_identity_signal

pytestmark = pytest.mark.unit

NOW = datetime(2026, 3, 1, 12, tzinfo=UTC)
LIMIT = storage.SQL_IN_CHUNK + 50
MANY = storage.SQL_IN_CHUNK * 2 + 7


def _conn() -> sqlite3.Connection:
    engine = PeopleEngine(db_path=":memory:", now=NOW)
    engine.initialize()
    conn = engine._conn_or_raise()
    conn.setlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER, LIMIT)
    return conn


def _people(conn: sqlite3.Connection, count: int) -> list[str]:
    ids = [f"00000000-0000-4000-8000-{n:012d}" for n in range(count)]
    for n, person_id in enumerate(ids):
        stamp = (NOW + timedelta(seconds=count - n)).isoformat()
        storage.create_person(conn, person_id, f"person{n}@example.com", stamp)
        storage.insert_identifier(
            conn, person_id, "email", f"person{n}@example.com", f"person{n}@example.com",
            "test", stamp,
        )
    return ids


def test_in_chunks_bounds_every_batch_and_keeps_order() -> None:
    values = list(range(MANY))
    batches = list(storage.in_chunks(values))
    assert [v for batch in batches for v in batch] == values
    assert max(len(batch) for batch in batches) == storage.SQL_IN_CHUNK
    assert list(storage.in_chunks([])) == []


def test_findings_by_id_are_batched_in_global_append_order() -> None:
    conn = _conn()
    finding_ids = []
    for n in range(MANY):
        signal = make_identity_signal(
            [make_identifier(f"finding{n}@example.com", observed_at=NOW)], source="test"
        )
        # Later findings get EARLIER emitted_at, so id order and append order disagree.
        emitted = (NOW + timedelta(seconds=MANY - n)).isoformat()
        finding_ids.append(storage.append_identity_candidate_finding(conn, signal, emitted))
    rows = storage.list_identity_candidate_findings(
        conn, finding_ids=finding_ids, unprojected_only=False
    )
    assert len(rows) == MANY
    keys = [(row["emitted_at"], row["id"]) for row in rows]
    assert keys == sorted(keys)


def test_finding_retention_trims_more_rows_than_the_variable_limit() -> None:
    conn = _conn()
    (person_id,) = _people(conn, 1)
    kept: list[str] = []
    for n in range(MANY + 3):
        signal = make_identity_signal(
            [make_identifier(f"trim{n}@example.com", observed_at=NOW)], source="test"
        )
        emitted = (NOW + timedelta(seconds=n)).isoformat()
        finding_id = storage.append_identity_candidate_finding(conn, signal, emitted)
        storage.mark_identity_projected(conn, finding_id, person_id, emitted, input_digest=f"d{n}")
        if n >= MANY:
            kept.append(finding_id)
    assert storage.trim_identity_candidate_findings(conn, max_rows=3) == MANY
    remaining = [r[0] for r in conn.execute("SELECT id FROM identity_candidate_findings")]
    assert sorted(remaining) == sorted(kept)
    assert conn.execute("SELECT COUNT(*) FROM identity_projection_state").fetchone()[0] == 3
    assert storage.trim_identity_candidate_findings(conn, max_rows=3) == 0


def test_person_reads_and_projection_invalidation_are_batched() -> None:
    conn = _conn()
    ids = _people(conn, MANY)
    names = storage.person_names(conn, ids)
    assert len(names) == MANY and names[ids[5]] == "person5@example.com"

    picked = storage.select_name_poor_candidates(conn, limit=MANY, canonical_ids=ids)
    assert [item.canonical_id for item in picked] == list(reversed(ids))  # created_at, id

    statuses = storage.candidate_statuses_naming(conn, ids)
    assert statuses == {}

    for n, person_id in enumerate(ids):
        conn.execute(
            "INSERT INTO identity_candidate_findings (id, signal_json, source, observed_at, "
            "emitted_at, content_hash) VALUES (?, '{}', 'test', ?, ?, ?)",
            (f"f{n}", NOW.isoformat(), NOW.isoformat(), f"h{n}"),
        )
        storage.mark_identity_projected(
            conn, f"f{n}", person_id, NOW.isoformat(), input_digest=f"d{n}"
        )
    assert storage.invalidate_identity_projections_for_canonicals(conn, ids) == MANY
    assert storage.invalidate_identity_projections_for_canonicals(conn, []) == 0


def test_candidate_statuses_cover_every_batch() -> None:
    conn = _conn()
    ids = _people(conn, MANY)
    for n in (0, MANY - 1):
        storage.insert_merge_candidate(
            conn, candidate_id=f"cand{n}", a_canonical_id=ids[n], b_canonical_id=ids[1],
            score=0.5, reasons={}, now=NOW.isoformat(),
        )
    assert storage.candidate_statuses_naming(conn, ids) == {
        "cand0": "pending",
        f"cand{MANY - 1}": "pending",
    }


def test_restoring_name_variants_removes_only_rows_outside_the_snapshot() -> None:
    conn = _conn()
    (person_id,) = _people(conn, 1)
    for n in range(MANY):
        storage.upsert_name_variant(conn, person_id, f"Variant {n}", "test")
    storage.upsert_name_variant(conn, person_id, "Added After Merge", "test")
    snapshot = storage.name_variant_rows(conn, person_id)
    snapshot = [row for row in snapshot if row["variant"] != "Added After Merge"]
    storage.restore_name_variants(conn, person_id, snapshot)
    after = {row["variant"] for row in storage.name_variant_rows(conn, person_id)}
    assert after == {f"Variant {n}" for n in range(MANY)}


def test_title_name_repair_handles_more_bad_variants_than_the_variable_limit() -> None:
    conn = _conn()
    ids = _people(conn, MANY)
    for n, person_id in enumerate(ids):
        blob = f"c3ludGhldGlj{n}="
        storage.upsert_name_variant(conn, person_id, blob, "whatsapp")
        storage.update_preferred_name(conn, person_id, blob)
        storage.insert_merge_candidate(
            conn, candidate_id=f"cand{n}", a_canonical_id=person_id,
            b_canonical_id=ids[(n + 1) % MANY], score=0.5,
            reasons={"normalized_name": blob.upper()}, now=NOW.isoformat(),
        )
    dry = storage.repair_title_name_pollution(conn, now=NOW.isoformat(), apply=False)
    assert dry["blob_variants"] == dry["persons_renamed"] == dry["variant_rows_deleted"] == MANY
    assert dry["merge_candidates_rejected"] == MANY
    applied = storage.repair_title_name_pollution(conn, now=NOW.isoformat(), apply=True)
    assert applied["persons_renamed"] == applied["merge_candidates_rejected"] == MANY
    assert conn.execute("SELECT COUNT(*) FROM name_variants").fetchone()[0] == 0
    assert (
        conn.execute("SELECT COUNT(*) FROM merge_candidates WHERE status = 'rejected'").fetchone()[0]
        == MANY
    )


def test_split_seed_name_reads_any_number_of_identifier_rows() -> None:
    conn = _conn()
    (person_id,) = _people(conn, 1)
    for n in range(MANY):
        storage.insert_identifier(
            conn, person_id, "phone_e164", f"+1555010{n:04d}", f"+1555010{n:04d}", "test",
            NOW.isoformat(),
        )
    seqs = [int(r[0]) for r in conn.execute("SELECT seq FROM identifiers ORDER BY seq")]
    assert _split_seed_name(conn, person_id, [str(s) for s in seqs]) == "person0@example.com"
    assert _split_seed_name(conn, person_id, []) is None
