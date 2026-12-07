"""Identity projection replay contract (identity-projection-replay-contract, RZI-037 adopter).

`assert_identities` is a projection cache: an unchanged source finding (same semantic content +
projection version, already projected to a canonical id) returns the stored canonical id WITHOUT
re-running the resolver, merge-candidate generation, merge scoring, name extraction, or any
LLM-adjacent enrichment. Only missing, corrupt, or stale-version projection rows enter the
resolver path. Enforcement is the resolver-call-COUNT tests below plus the existing E079/E080
gates — no new gate.
"""

from __future__ import annotations

import logging
import sqlite3
from datetime import UTC, datetime, timedelta

import pytest

from universal_contacts import resolution, storage
from universal_contacts.engine import PeopleEngine
from universal_contacts.errors import IdentityProjectionVersionError
from universal_contacts.schemas.evidence import IdentitySignal
from universal_contacts.schemas.identity import IdentifierType, IdentityName, RawIdentifier

NOW = datetime(2024, 1, 15, 12, 0, 0, tzinfo=UTC)
LATER = NOW + timedelta(hours=3)


def make_engine(now: datetime = NOW) -> PeopleEngine:
    engine = PeopleEngine(db_path=":memory:", now=now)
    engine.initialize()
    return engine


def email_signal(
    name: str,
    email: str,
    *,
    source: str = "test",
    observed_at: datetime = NOW,
    is_self: bool = False,
) -> IdentitySignal:
    return IdentitySignal(
        source=source,
        is_self=is_self,
        identifiers=[
            RawIdentifier(
                identifier_type=IdentifierType.email,
                value=email,
                source=source,
                observed_at=observed_at,
            ),
        ],
        co_occurrence_context=f"{source} identity",
        display_name=IdentityName(value=name, source=source, confidence=0.8),
        observed_at=observed_at,
    )


class ResolverSpy:
    """Counts resolver invocations without changing resolver behavior (domain logic untouched)."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.calls = 0
        real = resolution.process_signal

        def counting(*args: object, **kwargs: object) -> str:
            self.calls += 1
            return real(*args, **kwargs)  # type: ignore[arg-type]  # passthrough spy

        monkeypatch.setattr(resolution, "process_signal", counting)


def merge_candidate_rows(conn: sqlite3.Connection) -> int:
    return int(conn.execute("SELECT COUNT(*) FROM merge_candidates").fetchone()[0])


def name_candidate_rows(conn: sqlite3.Connection) -> int:
    return int(conn.execute("SELECT COUNT(*) FROM name_candidates").fetchone()[0])


# ---------------------------------------------------------------------------
# The change's proof: resolver-call-count determinism
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_unchanged_finding_reassertion_is_a_cache_hit_with_zero_resolver_calls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two identical assertion passes: same canonical id, resolver call count stays at one."""
    engine = make_engine()
    spy = ResolverSpy(monkeypatch)
    signal = email_signal("Alice Example", "alice@example.com")

    first = engine.assert_identities([signal])
    assert spy.calls == 1
    conn = engine._conn_or_raise()
    merge_rows_after_first = merge_candidate_rows(conn)
    name_rows_after_first = name_candidate_rows(conn)

    second = engine.assert_identities([signal])
    assert second == first
    assert spy.calls == 1, "re-asserting an unchanged finding must not re-run the resolver"
    assert merge_candidate_rows(conn) == merge_rows_after_first
    assert name_candidate_rows(conn) == name_rows_after_first


@pytest.mark.unit
def test_semantically_unchanged_finding_with_new_observed_at_is_still_a_hit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The digest excludes the volatile observation stamp — a re-sync re-emitting the same
    semantic content at a later observed_at replays the stored projection."""
    engine = make_engine()
    spy = ResolverSpy(monkeypatch)

    first = engine.assert_identities([email_signal("Alice Example", "alice@example.com")])
    assert spy.calls == 1

    resynced = email_signal("Alice Example", "alice@example.com", observed_at=LATER)
    second = engine.assert_identities([resynced])
    assert second == first
    assert spy.calls == 1


@pytest.mark.unit
def test_name_extraction_is_skipped_on_a_replay_hit(monkeypatch: pytest.MonkeyPatch) -> None:
    """LLM-adjacent enrichment (the name-extractor organ) never runs for a cache hit."""
    engine = make_engine()
    signal = email_signal("Alice Example", "alice@example.com")
    engine.assert_identities([signal])

    calls = {"n": 0}
    real = engine._trigger_name_extraction

    def counting(sig: IdentitySignal) -> IdentitySignal:
        calls["n"] += 1
        return real(sig)

    monkeypatch.setattr(engine, "_trigger_name_extraction", counting)
    engine.assert_identities([signal])
    assert calls["n"] == 0


@pytest.mark.unit
def test_changed_content_is_a_miss_and_resolves(monkeypatch: pytest.MonkeyPatch) -> None:
    engine = make_engine()
    spy = ResolverSpy(monkeypatch)
    engine.assert_identities([email_signal("Alice Example", "alice@example.com")])
    engine.assert_identities([email_signal("Bob Example", "bob@example.org")])
    assert spy.calls == 2


@pytest.mark.unit
def test_mixed_batch_only_resolves_the_missing_findings(monkeypatch: pytest.MonkeyPatch) -> None:
    """A batch of one known + one new finding runs the resolver exactly once more, and the
    result order matches the input order."""
    engine = make_engine()
    spy = ResolverSpy(monkeypatch)
    known = email_signal("Alice Example", "alice@example.com")
    [alice_id] = engine.assert_identities([known])
    assert spy.calls == 1

    new = email_signal("Bob Example", "bob@example.org")
    results = engine.assert_identities([known, new])
    assert spy.calls == 2
    assert results[0] == alice_id
    assert results[1] != alice_id


@pytest.mark.unit
def test_owner_signals_bypass_the_replay_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    """is_self signals always run the owner-projection path — the owner anchor is stamped by
    the resolver beat, never assumed from a cache row (owner-centric INVIOLABLE)."""
    engine = make_engine()
    spy = ResolverSpy(monkeypatch)
    me = email_signal("Owner Example", "owner@example.com", is_self=True)
    first = engine.assert_identities([me])
    second = engine.assert_identities([me])
    assert second == first
    assert spy.calls == 2


# ---------------------------------------------------------------------------
# Versioning: stale-version rows are the explicit reprocess trigger
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_stale_projection_version_reprocesses_and_restamps(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = make_engine()
    spy = ResolverSpy(monkeypatch)
    signal = email_signal("Alice Example", "alice@example.com")
    [first] = engine.assert_identities([signal])
    assert spy.calls == 1

    conn = engine._conn_or_raise()
    with conn:
        conn.execute(
            "UPDATE identity_projection_state SET projection_version = projection_version - 1"
        )
    stats = storage.identity_projection_replay_stats(conn)
    assert stats["projection_stale_version"] == 1

    [second] = engine.assert_identities([signal])
    assert second == first
    assert spy.calls == 2, "a stale-version row is the explicit reprocess trigger"
    stats = storage.identity_projection_replay_stats(conn)
    assert stats["projection_stale_version"] == 0
    row = conn.execute(
        "SELECT projection_version FROM identity_projection_state LIMIT 1"
    ).fetchone()
    assert int(row[0]) == storage.IDENTITY_PROJECTION_VERSION


@pytest.mark.unit
def test_legacy_row_without_digest_is_stale_then_stamped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A pre-contract projection row (NULL input_digest/version) is stale — never a fresh hit."""
    engine = make_engine()
    spy = ResolverSpy(monkeypatch)
    signal = email_signal("Alice Example", "alice@example.com")
    [first] = engine.assert_identities([signal])
    conn = engine._conn_or_raise()
    with conn:
        conn.execute(
            "UPDATE identity_projection_state SET input_digest = NULL, projection_version = NULL"
        )

    [second] = engine.assert_identities([signal])
    assert second == first
    assert spy.calls == 2
    row = conn.execute(
        "SELECT input_digest, projection_version FROM identity_projection_state LIMIT 1"
    ).fetchone()
    assert row[0] is not None
    assert int(row[1]) == storage.IDENTITY_PROJECTION_VERSION


@pytest.mark.unit
def test_future_projection_version_fails_closed_with_typed_error() -> None:
    """A row stamped by NEWER code than this build is an unknown version — typed halt with a
    repair command, never a silent full re-resolution."""
    engine = make_engine()
    signal = email_signal("Alice Example", "alice@example.com")
    engine.assert_identities([signal])
    conn = engine._conn_or_raise()
    with conn:
        conn.execute(
            "UPDATE identity_projection_state SET projection_version = ?",
            (storage.IDENTITY_PROJECTION_VERSION + 1,),
        )
    with pytest.raises(IdentityProjectionVersionError):
        engine.assert_identities([signal])


# ---------------------------------------------------------------------------
# Corrupt projection state: quarantined, bounded, observable
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_corrupt_projection_row_is_quarantined_and_reresolved(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A projection row pointing at a nonexistent canonical is quarantined (typed, counted) and
    the incoming finding re-resolves through the bounded miss path — never an unbounded replay."""
    engine = make_engine()
    spy = ResolverSpy(monkeypatch)
    signal = email_signal("Alice Example", "alice@example.com")
    engine.assert_identities([signal])
    conn = engine._conn_or_raise()
    with conn:
        conn.execute("PRAGMA foreign_keys = OFF")
        conn.execute("UPDATE identity_projection_state SET canonical_id = 'ghost-id'")
        conn.execute("DELETE FROM identifiers")
        conn.execute("DELETE FROM persons")
        conn.execute("PRAGMA foreign_keys = ON")

    [resolved] = engine.assert_identities([signal])
    assert resolved is not None
    assert spy.calls == 2
    counters = engine.last_replay_counters
    assert counters is not None
    assert counters["quarantined"] == 1
    # The corrupt row healed through the bounded reprocess (same deterministic finding PK, so the
    # recovery re-projection upserts it back to 'projected') — no lingering quarantine debt.
    stats = storage.identity_projection_replay_stats(conn)
    assert stats["projection_quarantined"] == 0
    assert stats["resolver_invocations"] == 2


# ---------------------------------------------------------------------------
# Bulk load: indexed, never a full scan of the encrypted store
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_bulk_projection_lookup_plan_uses_the_digest_index() -> None:
    conn = sqlite3.connect(":memory:")
    storage.create_tables(conn)
    params = (None,) * storage.IDENTITY_PROJECTION_DIGEST_PROBE_SQL.count("?")
    rows = conn.execute(
        "EXPLAIN QUERY PLAN " + storage.IDENTITY_PROJECTION_DIGEST_PROBE_SQL, params
    ).fetchall()
    plan = " ".join(str(r[-1]) for r in rows)
    assert "SCAN identity_projection_state" not in plan, plan
    assert "idx_identity_projection_input_digest" in plan, plan


@pytest.mark.unit
def test_large_unchanged_batch_runs_zero_resolver_calls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = make_engine()
    signals = [email_signal(f"Person {i} Example", f"person{i}@example.com") for i in range(50)]
    engine.assert_identities(signals)
    spy = ResolverSpy(monkeypatch)
    results = engine.assert_identities(signals)
    assert len(results) == 50
    assert spy.calls == 0


# ---------------------------------------------------------------------------
# Replay counters: durable, aggregate-only observability
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_replay_stats_report_hits_misses_and_resolver_invocations() -> None:
    engine = make_engine()
    signal = email_signal("Alice Example", "alice@example.com")
    engine.assert_identities([signal])
    engine.assert_identities([signal])
    engine.assert_identities([signal])
    conn = engine._conn_or_raise()
    stats = storage.identity_projection_replay_stats(conn)
    assert stats["projection_hits"] == 2
    assert stats["projection_misses"] == 1
    assert stats["resolver_invocations"] == 1
    assert stats["projection_quarantined"] == 0
    assert stats["projection_stale_version"] == 0
    assert stats["projection_version"] == storage.IDENTITY_PROJECTION_VERSION
    # and the store-stats surface carries the block for `universal-contacts stats`
    report = storage.people_store_stats(conn)
    assert report["projection_replay"]["projection_hits"] == 2


@pytest.mark.unit
def test_last_run_replay_counters_are_exposed_for_operators() -> None:
    engine = make_engine()
    signal = email_signal("Alice Example", "alice@example.com")
    engine.assert_identities([signal])
    counters = engine.last_replay_counters
    assert counters is not None
    assert counters["misses"] == 1
    engine.assert_identities([signal])
    counters = engine.last_replay_counters
    assert counters["hits"] == 1
    assert counters["misses"] == 0
    assert counters["resolver_invocations"] == 0


@pytest.mark.unit
def test_all_hit_replay_is_debug_while_resolver_work_stays_info(
    caplog: pytest.LogCaptureFixture,
) -> None:
    engine = make_engine()
    signal = email_signal("Alice Example", "alice@example.com")

    with caplog.at_level(logging.DEBUG, logger="universal_contacts"):
        engine.assert_identities([signal])
    first = [r for r in caplog.records if r.message == "identity_projection_replay"]
    assert first and first[-1].levelno == logging.INFO

    caplog.clear()
    with caplog.at_level(logging.DEBUG, logger="universal_contacts"):
        engine.assert_identities([signal])
    replay = [r for r in caplog.records if r.message == "identity_projection_replay"]
    assert replay and replay[-1].levelno == logging.DEBUG


# ---------------------------------------------------------------------------
# Correction mutations keep the cache truthful
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_merge_repoints_stored_projections_to_the_winner(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """After an owner merge (B into A), a replayed unchanged finding for B returns A — from the
    repointed cache row, without a resolver call."""
    engine = make_engine()
    alice = email_signal("Alice Example", "alice@example.com")
    alias = email_signal("Alice E", "alice.alias@example.org")
    [alice_id] = engine.assert_identities([alice])
    [alias_id] = engine.assert_identities([alias])
    assert alice_id != alias_id

    engine.merge_persons(str(alice_id.value), str(alias_id.value), "same person", "owner")

    spy = ResolverSpy(monkeypatch)
    [replayed] = engine.assert_identities([alias])
    assert replayed == alice_id
    assert spy.calls == 0


@pytest.mark.unit
def test_split_invalidates_projections_so_replay_reresolves(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A split rebinds identifiers — affected cache rows are invalidated, so the next assert of
    the same content re-resolves instead of replaying a stale outcome."""
    engine = make_engine()
    signal = email_signal("Alice Example", "alice@example.com")
    [canonical] = engine.assert_identities([signal])
    conn = engine._conn_or_raise()
    row = conn.execute(
        "SELECT seq FROM identifiers WHERE canonical_id = ?", (str(canonical.value),)
    ).fetchone()
    # add a second identifier so the split leaves the original non-empty
    engine.add_identifier(
        str(canonical.value), "email", "alice.work@example.com", "test setup", "owner"
    )
    engine.merge_persons_split_person(str(canonical.value), [str(row[0])], "wrong person", "owner")

    spy = ResolverSpy(monkeypatch)
    engine.assert_identities([signal])
    assert spy.calls == 1, "post-split replay must re-resolve, not serve the stale cache row"


# ---------------------------------------------------------------------------
# Migration idempotency
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_replay_column_migration_is_idempotent_and_upgrades_old_schema() -> None:
    conn = sqlite3.connect(":memory:")
    # simulate a pre-contract DB: projection table without the replay columns
    conn.executescript(
        """
        CREATE TABLE identity_candidate_findings (
            id TEXT PRIMARY KEY NOT NULL CHECK (id <> ''),
            content_hash TEXT NOT NULL CHECK (content_hash <> ''),
            signal_json TEXT NOT NULL CHECK (signal_json <> ''),
            source TEXT NOT NULL CHECK (source <> ''),
            observed_at TEXT NOT NULL,
            emitted_at TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL DEFAULT ''
        );
        CREATE TABLE identity_projection_state (
            finding_id TEXT PRIMARY KEY NOT NULL REFERENCES identity_candidate_findings(id)
                CHECK (finding_id <> ''),
            canonical_id TEXT,
            status TEXT NOT NULL CHECK (status <> ''),
            projected_at TEXT NOT NULL,
            error TEXT,
            created_at TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL DEFAULT ''
        );
        """
    )
    storage.create_tables(conn)
    storage.create_tables(conn)  # idempotent
    cols = {r[1] for r in conn.execute("PRAGMA table_info(identity_projection_state)")}
    assert {
        "input_digest",
        "projection_version",
        "replay_hits",
        "resolve_count",
        "last_replayed_at",
    } <= cols
    indexes = {
        r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='index'").fetchall()
    }
    assert "idx_identity_projection_input_digest" in indexes
    assert "idx_identity_projection_canonical" in indexes


@pytest.mark.unit
def test_projection_digest_is_deterministic_across_processes() -> None:
    """Same semantic input twice → identical digest (determinism contract)."""
    a = storage.identity_signal_input_digest(email_signal("Alice Example", "alice@example.com"))
    b = storage.identity_signal_input_digest(
        email_signal("Alice Example", "alice@example.com", observed_at=LATER)
    )
    c = storage.identity_signal_input_digest(email_signal("Alice Other", "alice@example.com"))
    assert a == b, "the volatile observation stamp must not shape the semantic digest"
    assert a != c


# ---------------------------------------------------------------------------
# CLI surface: `universal-contacts stats` + the bounded `universal-contacts assert` smoke
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_cli_stats_reports_projection_replay_aggregates(tmp_path) -> None:
    import json

    from click.testing import CliRunner

    from universal_contacts.cli import cli

    db_path = str(tmp_path / "people.db")
    engine = PeopleEngine(db_path=db_path, now=NOW)
    engine.initialize()
    signal = email_signal("Alice Example", "alice@example.com")
    engine.assert_identities([signal])
    engine.assert_identities([signal])
    assert engine._conn is not None
    engine._conn.commit()
    engine._conn.close()

    runner = CliRunner()
    result = runner.invoke(cli, ["stats", "--db", db_path, "--json"])
    assert result.exit_code == 0, result.output
    report = json.loads(result.output)
    replay = report["projection_replay"]
    assert replay["projection_hits"] == 1
    assert replay["projection_misses"] == 1
    assert replay["projection_version"] == storage.IDENTITY_PROJECTION_VERSION
    # aggregates only — no identifier values leak
    assert "alice@example.com" not in result.output


@pytest.mark.unit
def test_cli_assert_replays_recent_findings_without_pii(tmp_path) -> None:
    import json

    from click.testing import CliRunner

    from universal_contacts.cli import cli

    db_path = str(tmp_path / "people.db")
    engine = PeopleEngine(db_path=db_path, now=NOW)
    engine.initialize()
    engine.assert_identities(
        [
            email_signal("Alice Example", "alice@example.com"),
            email_signal("Bob Example", "bob@example.org"),
        ]
    )
    assert engine._conn is not None
    engine._conn.commit()
    engine._conn.close()

    runner = CliRunner()
    result = runner.invoke(cli, ["assert-replay", "--db", db_path, "--limit", "10", "--json"])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["reasserted"] == 2
    assert payload["hits"] == 2
    assert payload["resolver_invocations"] == 0
    assert "alice@example.com" not in result.output
    assert "Alice" not in result.output
