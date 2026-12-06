"""CLI maintenance / diagnostics surfaces: sync, stats, replay, reclaim, health, coverage,
enrichment, repairs, review queue, rescore, rebuild, and the group/engine plumbing.

Synthetic data only (``*.example`` domains, ``+1555-01xx`` phones, invented names). macOS
providers are replaced by in-test fakes registered in the provider REGISTRY (the system boundary).
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import click
import pytest
from click.testing import CliRunner

from universal_contacts import storage
from universal_contacts.cli import _PEOPLE_REGISTRY, _format_bytes, cli
from universal_contacts.engine import PeopleEngine
from universal_contacts.schemas.errors import ProviderAuthError, ProviderUnavailableError
from universal_contacts.testing.factories import FROZEN_NOW, make_identifier, make_identity_signal

NOW_ISO = FROZEN_NOW.isoformat()
ID_A = "aaaaaaaa-1111-4111-8111-aaaaaaaaaaaa"
ID_B = "bbbbbbbb-2222-4222-8222-bbbbbbbbbbbb"


def _store(tmp_path: Path) -> tuple[str, Any]:
    db = str(tmp_path / "people.db")
    engine = PeopleEngine(db_path=db, now=FROZEN_NOW)
    engine.initialize()
    return db, engine._conn_or_raise()


def _p(conn: Any, cid: str, name: str) -> None:
    conn.execute(
        "INSERT INTO persons (id, preferred_name, created_at, updated_at) VALUES (?, ?, ?, ?)",
        (cid, name, NOW_ISO, NOW_ISO),
    )


def _i(conn: Any, cid: str, id_type: str, value: str, normalized: str | None = None) -> None:
    conn.execute(
        """INSERT INTO identifiers
           (canonical_id, identifier_type, value, normalized_value, source, observed_at)
           VALUES (?, ?, ?, ?, ?, ?)""",
        (cid, id_type, value, normalized or value.lower(), "test", NOW_ISO),
    )


def _run(args: list[str], obj: dict[str, Any] | None = None, input: str | None = None) -> Any:
    return CliRunner().invoke(cli, args, obj=obj, input=input)


# ── group + engine plumbing ─────────────────────────────────────────────────


@pytest.mark.unit
def test_unopenable_store_is_a_clean_click_error(tmp_path: Path) -> None:
    bogus = tmp_path / "not-a-db.db"
    bogus.write_bytes(b"this is definitely not sqlite" * 100)
    result = _run(["--db", str(bogus), "list", "--json"])
    assert result.exit_code == 1
    assert "Error:" in result.output
    assert result.exception is None or isinstance(result.exception, SystemExit)


@pytest.mark.unit
def test_cli_mounted_as_subgroup_skips_logging_setup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[object] = []
    monkeypatch.setattr(
        "universal_contacts.schemas.observability.setup_logging", lambda cfg: calls.append(cfg)
    )

    @click.group()
    def host() -> None:
        """A host app that mounts the people CLI."""

    host.add_command(cli, "people")
    db = str(tmp_path / "people.db")
    mounted = CliRunner().invoke(host, ["people", "--db", db, "list", "--json"])
    assert mounted.exit_code == 0, mounted.output
    assert json.loads(mounted.output) == []
    assert calls == []

    standalone = _run(["--db", db, "list", "--json"])
    assert standalone.exit_code == 0
    assert len(calls) == 1


# ── sync ────────────────────────────────────────────────────────────────────


class _OkProvider:
    def __init__(self, identity_sink: PeopleEngine, now: Any, default_phone_region: str) -> None:
        self._sink = identity_sink
        assert default_phone_region == "US"

    def sync(self) -> Any:
        self._sink.assert_identities(
            [
                make_identity_signal([make_identifier("syncee.one@corp.example")]),
                make_identity_signal([make_identifier("syncee.two@corp.example")]),
            ]
        )
        return SimpleNamespace(records_available=2)


def _failing(exc: Exception) -> type:
    class _Failing:
        def __init__(self, **_: Any) -> None:
            pass

        def sync(self) -> Any:
            raise exc

    return _Failing


@pytest.mark.unit
def test_sync_all_reports_partial_failures(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(_PEOPLE_REGISTRY, "apple_contacts", _OkProvider)
    monkeypatch.setitem(
        _PEOPLE_REGISTRY,
        "zz_auth_details",
        _failing(ProviderAuthError("denied", details={"user_action": "Grant Contacts access"})),
    )
    monkeypatch.setitem(_PEOPLE_REGISTRY, "zz_auth_plain", _failing(ProviderAuthError("no token")))
    monkeypatch.setitem(
        _PEOPLE_REGISTRY, "zz_down", _failing(ProviderUnavailableError("service offline"))
    )
    db = str(tmp_path / "people.db")

    text = _run(["--db", db, "sync", "--source", "all"])
    assert text.exit_code == 0, text.output
    assert "[zz_auth_details] Auth error: Grant Contacts access" in text.output
    assert "[zz_auth_plain] Auth error: no token" in text.output
    assert "[zz_down] Unavailable: service offline" in text.output
    assert "Synced 2 contacts → 2 persons (0 pending review)" in text.output
    assert f"DB: {db}" in text.output

    js = _run(["--db", db, "sync", "--json"])
    assert js.exit_code == 0, js.output
    data = json.loads(js.output)
    assert data["status"] == "ok"
    assert data["source"] == "apple_contacts"
    assert data["contacts_synced"] == 2
    assert data["person_count"] == 2
    assert data["db_path"] == db


@pytest.mark.unit
def test_sync_exits_1_when_every_provider_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(
        _PEOPLE_REGISTRY, "apple_contacts", _failing(ProviderUnavailableError("no framework"))
    )
    result = _run(["--db", str(tmp_path / "people.db"), "sync"])
    assert result.exit_code == 1
    assert "[apple_contacts] Unavailable: no framework" in result.output
    assert "Synced" not in result.output


# ── reclassify / stats / assert-replay / reclaim ────────────────────────────


@pytest.mark.unit
def test_reclassify_text(tmp_path: Path) -> None:
    db, conn = _store(tmp_path)
    _p(conn, ID_A, "Noreply Robot")
    _i(conn, ID_A, "email", "noreply@corp.example")
    conn.commit()
    result = _run(["reclassify", "--db", db])
    assert result.exit_code == 0, result.output
    assert result.output.startswith("Reclassified 1 people — ")
    assert "1 service" in result.output


@pytest.mark.unit
def test_format_bytes_units() -> None:
    assert _format_bytes(None) == "n/a"
    assert _format_bytes(512) == "512 B"
    assert _format_bytes(2048) == "2.0 KB"
    assert _format_bytes(3 * 1024 * 1024) == "3.0 MB"
    assert _format_bytes(5 * 1024**3) == "5.0 GB"
    assert _format_bytes(5 * 1024**4) == "5120.0 GB"


def _replay_some(db: str) -> None:
    engine = PeopleEngine(db_path=db, now=FROZEN_NOW)
    engine.initialize()
    engine.assert_identities([make_identity_signal([make_identifier("replay@corp.example")])])
    engine._conn_or_raise().commit()
    # second assertion of the same signal replays through the projection cache
    engine.assert_identities([make_identity_signal([make_identifier("replay@corp.example")])])
    engine._conn_or_raise().commit()


@pytest.mark.unit
def test_stats_text_with_dbstat_and_replay(tmp_path: Path) -> None:
    db, _ = _store(tmp_path)
    _replay_some(db)
    result = _run(["stats", "--db", db])
    assert result.exit_code == 0, result.output
    out = result.output
    assert out.startswith("people.db — ")
    assert "dbstat unavailable" not in out
    assert "persons" in out
    assert "projection replay (identity-projection-replay-contract, version" in out
    assert "  hits " in out
    assert "  last replayed at " in out
    assert "exceeds its retention bound" not in out


@pytest.mark.unit
def test_stats_text_degraded_build_and_over_bound(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A SQLite build without dbstat (host capability) + an over-bound findings log."""
    db, _ = _store(tmp_path)
    real = storage.people_store_stats

    def no_dbstat(conn: Any) -> dict[str, Any]:
        report = real(conn)
        report["dbstat_available"] = False
        report["identity_candidate_findings_over_bound"] = True
        for row in report["tables"]:
            row["size_bytes"] = None
        return report

    monkeypatch.setattr(storage, "people_store_stats", no_dbstat)
    result = _run(["stats", "--db", db])
    assert result.exit_code == 0, result.output
    out = result.output
    assert "(dbstat unavailable — per-table sizes reported as n/a)" in out
    assert "n/a" in out
    assert "exceeds its retention bound (50000 rows)" in out
    assert "Run `universal-contacts reclaim`" in out
    assert "last replayed at" not in out  # fresh store, never replayed


@pytest.mark.unit
def test_assert_replay_since_filter_and_text(tmp_path: Path) -> None:
    db, _ = _store(tmp_path)
    _replay_some(db)

    future = _run(["assert-replay", "--db", db, "--since", "2999-01-01T00:00:00+00:00", "--json"])
    assert future.exit_code == 0, future.output
    assert json.loads(future.output)["reasserted"] == 0

    text = _run(["assert-replay", "--db", db, "--since", "2000-01-01T00:00:00+00:00"])
    assert text.exit_code == 0, text.output
    assert text.output.startswith("Re-asserted ")
    assert "findings in" in text.output and "resolver invocations" in text.output
    reasserted = int(text.output.split()[1])
    assert reasserted >= 1


@pytest.mark.unit
def test_reclaim_text_and_json(tmp_path: Path) -> None:
    db, _ = _store(tmp_path)
    _replay_some(db)
    js = _run(["reclaim", "--db", db, "--max-rows", "0", "--json"])
    assert js.exit_code == 0, js.output
    data = json.loads(js.output)
    assert data["trimmed_findings"] >= 1
    assert data["vacuumed"] is True
    assert data["bytes_reclaimed"] == data["bytes_before"] - data["bytes_after"]
    conn = PeopleEngine(db_path=db, now=FROZEN_NOW)
    conn.initialize()
    assert (
        conn._conn_or_raise()
        .execute("SELECT COUNT(*) FROM identity_candidate_findings")
        .fetchone()[0]
        == 0
    )

    text = _run(["reclaim", "--db", db])
    assert text.exit_code == 0, text.output
    assert text.output.startswith("Trimmed 0 findings; VACUUM ok. ")
    assert "reclaimed" in text.output


@pytest.mark.unit
def test_reclaim_reports_skipped_vacuum(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db, _ = _store(tmp_path)
    monkeypatch.setattr(storage, "vacuum_store", lambda conn: False)
    text = _run(["reclaim", "--db", db])
    assert text.exit_code == 0, text.output
    assert "VACUUM skipped" in text.output


# ── health / coverage / name-poor ───────────────────────────────────────────


@pytest.mark.unit
def test_health_text_with_fts(tmp_path: Path) -> None:
    db, conn = _store(tmp_path)
    _p(conn, ID_A, "Healthy Person")
    conn.commit()
    result = _run(["--db", db, "health"])
    assert result.exit_code == 0, result.output
    out = result.output
    assert "people engine: " in out
    assert "  persons:        1" in out
    assert "  pending review: 0" in out
    assert f"  db:             {db}" in out
    assert "  FTS: " in out and "missing" in out
    assert "apple_contacts        never synced" in out


@pytest.mark.unit
def test_health_text_without_fts5(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A SQLite build without the FTS5 module (host capability) renders FTS as unavailable."""
    db, _ = _store(tmp_path)
    original = PeopleEngine.initialize

    def no_fts(self: PeopleEngine) -> None:
        original(self)
        self._fts_available = False

    monkeypatch.setattr(PeopleEngine, "initialize", no_fts)
    result = _run(["--db", db, "health"])
    assert result.exit_code == 0, result.output
    assert "  FTS: unavailable" in result.output


class _CoverageBackplane:
    def identity_residuals(self) -> dict[str, int]:
        return {"group_as_speaker_count": 7, "slack_raw_uid_name_count": 3}


@pytest.mark.unit
def test_coverage_text_and_backplane_residuals(tmp_path: Path) -> None:
    db, conn = _store(tmp_path)
    _p(conn, ID_A, "Named Person")
    _i(conn, ID_A, "email", "named@corp.example")
    conn.commit()

    text = _run(["--db", db, "coverage"])
    assert text.exit_code == 0, text.output
    out = text.output
    assert "identity coverage:" in out
    assert "  total:       1" in out
    assert "named ratio:" in out
    assert "identity review:" in out
    assert "identity residuals:" in out
    assert "group chat recorded as a speaker: None" in out

    js = _run(["--db", db, "coverage", "--json"], obj={"backplane": _CoverageBackplane()})
    assert js.exit_code == 0, js.output
    data = json.loads(js.output)
    assert data["residuals"]["group_as_speaker_count"] == 7
    assert data["residuals"]["slack_raw_uid_name_count"] == 3
    assert "worklist" not in data

    # A backplane without the residuals hook is ignored.
    plain = _run(["--db", db, "coverage", "--json"], obj={"backplane": object()})
    assert json.loads(plain.output)["residuals"]["group_as_speaker_count"] is None


@pytest.mark.unit
def test_name_poor_text_empty_and_rows(tmp_path: Path) -> None:
    db, conn = _store(tmp_path)
    empty = _run(["--db", db, "name-poor"])
    assert empty.exit_code == 0
    assert "No name-poor identity rows." in empty.output

    _p(conn, ID_A, "+15555550108")
    _i(conn, ID_A, "phone_e164", "+15555550108")
    _p(conn, ID_B, "")
    conn.commit()
    result = _run(["--db", db, "name-poor"])
    assert result.exit_code == 0, result.output
    assert "identity-label worklist rows:" in result.output
    assert f"[{ID_A}]" in result.output
    assert "source=" in result.output and "types=" in result.output


# ── re-enrich / renormalize / repair ────────────────────────────────────────


@pytest.mark.unit
def test_re_enrich_text_and_json(tmp_path: Path) -> None:
    db, conn = _store(tmp_path)
    _p(conn, ID_A, "Phone Keyed")
    _i(conn, ID_A, "phone_e164", "+15555550109")
    conn.commit()
    text = _run(["--db", db, "re-enrich"])
    assert text.exit_code == 0, text.output
    assert text.output.strip() == "processed 1 phone-keyed identities"
    js = json.loads(_run(["--db", db, "re-enrich", "--limit", "5", "--json"]).output)
    assert js == {"processed": 1, "limit": 5}


@pytest.mark.unit
def test_renormalize_phones_text_reports_cross_person_conflicts(tmp_path: Path) -> None:
    db, conn = _store(tmp_path)
    _p(conn, ID_A, "Phone One")
    _i(conn, ID_A, "phone_e164", "+15555550110")
    _p(conn, ID_B, "Phone Two")
    _i(conn, ID_B, "phone_e164", "(555) 555-0110", "5555550110")
    conn.commit()
    result = _run(["--db", db, "renormalize-phones"])
    assert result.exit_code == 0, result.output
    out = result.output
    assert "phone re-normalization — dry-run (use --yes to apply):" in out
    assert "Tip: snapshot first with: sqlite3 " in out and ".backup " in out
    assert "  scanned:              2" in out
    assert "  cross-person splits:  1" in out
    assert "note: cross-person splits share one number across two canonicals" in out

    applied = _run(["--db", db, "renormalize-phones", "--yes"])
    assert "phone re-normalization — applied:" in applied.output
    assert "Tip: snapshot" not in applied.output


@pytest.mark.unit
def test_renormalize_phones_text_no_conflicts(tmp_path: Path) -> None:
    db, conn = _store(tmp_path)
    _p(conn, ID_A, "Phone One")
    _i(conn, ID_A, "phone_e164", "+15555550111")
    conn.commit()
    result = _run(["--db", db, "renormalize-phones"])
    assert result.exit_code == 0, result.output
    assert "  already canonical:    1" in result.output
    assert "note:" not in result.output


@pytest.mark.unit
def test_repair_title_names_text(tmp_path: Path) -> None:
    db, _ = _store(tmp_path)
    dry = _run(["--db", db, "repair-title-names"])
    assert dry.exit_code == 0, dry.output
    assert "title-name pollution repair — dry-run (use --yes to apply):" in dry.output
    assert "Tip: snapshot first with: sqlite3 " in dry.output
    assert "  title variants found:       0" in dry.output
    assert "  merge candidates rejected:  0" in dry.output
    applied = _run(["--db", db, "repair-title-names", "--confirm"])
    assert "title-name pollution repair — applied:" in applied.output


# ── candidates / review-queue / rescore / rebuild ───────────────────────────


def _candidate(conn: Any, evidence: list[dict[str, Any]] | None = None) -> str:
    _p(conn, ID_A, "Calloway Fenn")
    _p(conn, ID_B, "Calloway Fen")
    cand = str(uuid4())
    storage.insert_merge_candidate(conn, cand, ID_A, ID_B, 0.7, {"name": 0.7}, NOW_ISO)
    if evidence is not None:
        conn.execute(
            "UPDATE merge_candidates SET evidence_log = ? WHERE id = ?",
            (json.dumps(evidence), cand),
        )
    conn.commit()
    return cand


@pytest.mark.unit
def test_candidates_json(tmp_path: Path) -> None:
    db, conn = _store(tmp_path)
    cand = _candidate(conn)
    rows = json.loads(_run(["candidates", "--db", db, "--json"]).output)
    assert [r["id"] for r in rows] == [cand]


class _SphereBackplane:
    def sphere_uncertain_items(self) -> list[Any]:
        return [
            SimpleNamespace(
                source_id=ID_B,
                subject_description="Edge With Calloway",
                engine_confidence=0.42,
                evidence_summary="mixed work/family signal",
            )
        ]


@pytest.mark.unit
def test_review_queue_merge_rows_with_fm_verdicts_and_bad_timestamp(tmp_path: Path) -> None:
    db, conn = _store(tmp_path)
    cand = _candidate(conn, evidence=[{"kind": "fm_verdict"}, {"kind": "other"}])
    conn.execute("UPDATE merge_candidates SET created_at = 'not-a-date' WHERE id = ?", (cand,))
    conn.commit()
    rows = json.loads(_run(["review-queue", "--db", db, "--type", "merge", "--json"]).output)
    assert rows == [
        {
            "queue": "merge",
            "id": cand,
            "a_canonical_id": ID_A,
            "b_canonical_id": ID_B,
            "score": 0.7,
            "evidence_count": 2,
            "days_pending": 0,
            "fm_summary": "1 FM verdict(s)",
        }
    ]


@pytest.mark.unit
def test_review_queue_sphere_only_with_and_without_backplane(tmp_path: Path) -> None:
    db, conn = _store(tmp_path)
    _candidate(conn)  # must NOT appear in a sphere-only view

    missing = _run(["review-queue", "--db", db, "--type", "sphere"])
    assert missing.exit_code == 0
    assert "Sphere review needs the relationship graph." in missing.output
    assert "No items pending review." in missing.output

    text = _run(["review-queue", "--db", db, "--type", "sphere"], obj={"backplane": _SphereBackplane()})
    assert text.exit_code == 0, text.output
    assert "Merge candidates" not in text.output
    assert "Sphere-uncertain edges (1):" in text.output
    assert "Edge With Calloway" in text.output
    assert "0.42   mixed work/family signal" in text.output

    both = _run(["review-queue", "--db", db], obj={"backplane": _SphereBackplane()})
    assert "Merge candidates (1):" in both.output
    assert "Sphere-uncertain edges (1):" in both.output
    # 'all' without a backplane stays quiet about the sphere queue
    quiet = _run(["review-queue", "--db", db])
    assert "Sphere review needs" not in quiet.output


@pytest.mark.unit
def test_rescore_json(tmp_path: Path) -> None:
    db, conn = _store(tmp_path)
    _p(conn, ID_A, "Dorrin Vale")
    _i(conn, ID_A, "email", "dorrin@corp.example")
    _p(conn, ID_B, "Dorrin Vale")
    _i(conn, ID_B, "email", "d.vale@corp.example")
    conn.commit()
    data = json.loads(_run(["rescore", "--db", db, "--json"]).output)
    assert data["persons_evaluated"] == 2
    assert data["merged"] == 0
    assert data["queued"] == data["candidate_generation"]["inserted"]


@pytest.mark.unit
def test_rebuild_prompt_yes_flushes_and_no_aborts(tmp_path: Path) -> None:
    db, conn = _store(tmp_path)
    _p(conn, ID_A, "Flush Me")
    _i(conn, ID_A, "email", "flush@corp.example")
    conn.commit()

    aborted = _run(["rebuild", "--db", db], input="no\n")
    assert aborted.exit_code == 0
    assert (
        "This will delete 1 persons and 1 identifiers. "
        "Merge history, vetoes and corrections are kept."
    ) in aborted.output
    assert "Aborted." in aborted.output

    done = _run(["rebuild", "--db", db], input="YES\n")
    assert done.exit_code == 0, done.output
    assert "Flushed 1 persons, 1 identifiers. Merge history" in done.output
    fresh = PeopleEngine(db_path=db, now=FROZEN_NOW)
    fresh.initialize()
    assert storage.count_persons(fresh._conn_or_raise()) == 0


@pytest.mark.unit
def test_rescore_text(tmp_path: Path) -> None:
    db, conn = _store(tmp_path)
    _p(conn, ID_A, "Solo Person")
    conn.commit()
    result = _run(["rescore", "--db", db])
    assert result.exit_code == 0, result.output
    assert "Rescored 1 persons (0 pairs above threshold) — 0 queued, 0 merged" in result.output


@pytest.mark.unit
def test_name_poor_and_repair_json(tmp_path: Path) -> None:
    db, conn = _store(tmp_path)
    _p(conn, ID_A, "+15555550112")
    _i(conn, ID_A, "phone_e164", "+15555550112")
    conn.commit()
    poor = json.loads(_run(["--db", db, "name-poor", "--json"]).output)
    assert poor["total"] == len(poor["worklist"]) >= 1
    assert poor["worklist"][0]["canonical_id"] == ID_A

    repair = json.loads(_run(["--db", db, "repair-title-names", "--json"]).output)
    assert repair["applied"] is False
    assert repair["title_variants"] == 0
