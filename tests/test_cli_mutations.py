"""CLI write / owner surfaces: review decisions, split/history, corrections, owner, file I/O.

Synthetic data only (``*.example`` domains, ``+1555-01xx`` phones, invented names).
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from click.testing import CliRunner
from mcp.server.fastmcp import FastMCP

from universal_contacts import storage
from universal_contacts.bootstrap.signals import OwnerSignal
from universal_contacts.cli import cli
from universal_contacts.engine import PeopleEngine
from universal_contacts.schemas.data_dir import DataDir
from universal_contacts.testing.factories import FROZEN_NOW

NOW_ISO = FROZEN_NOW.isoformat()
ID_A = "aaaaaaaa-1111-4111-8111-aaaaaaaaaaaa"
ID_B = "abbbbbbb-2222-4222-8222-bbbbbbbbbbbb"
ID_C = "cccccccc-3333-4333-8333-cccccccccccc"


def _store(db: str | None = None) -> tuple[str, Any]:
    if db is None:
        data_dir = DataDir.default()
        data_dir.ensure()
        db = data_dir.for_engine("people")
    engine = PeopleEngine(db_path=db, now=FROZEN_NOW)
    engine.initialize()
    return db, engine._conn_or_raise()


def _p(conn: Any, cid: str, name: str, *, active: bool = True) -> None:
    conn.execute(
        "INSERT INTO persons (id, preferred_name, created_at, updated_at, is_active)"
        " VALUES (?, ?, ?, ?, ?)",
        (cid, name, NOW_ISO, NOW_ISO, 1 if active else 0),
    )


def _i(conn: Any, cid: str, id_type: str, value: str, source: str = "test") -> int:
    cur = conn.execute(
        """INSERT INTO identifiers
           (canonical_id, identifier_type, value, normalized_value, source, observed_at)
           VALUES (?, ?, ?, ?, ?, ?)""",
        (cid, id_type, value, value.lower(), source, NOW_ISO),
    )
    return int(cur.lastrowid)


def _run(args: list[str], input: str | None = None) -> Any:
    return CliRunner().invoke(cli, args, input=input)


def _two_people_with_candidate(tmp_path: Path) -> tuple[str, str]:
    db, conn = _store(str(tmp_path / "people.db"))
    _p(conn, ID_A, "Morwen Ashby")
    _i(conn, ID_A, "email", "morwen@corp.example")
    _p(conn, ID_C, "Morwen Ashbey")
    _i(conn, ID_C, "email", "m.ashbey@corp.example")
    cand = str(uuid4())
    storage.insert_merge_candidate(conn, cand, ID_A, ID_C, 0.81, {"name": 0.81}, NOW_ISO)
    conn.commit()
    return db, cand


# ── accept / merge / reject ─────────────────────────────────────────────────


@pytest.mark.unit
@pytest.mark.parametrize(("command", "status"), [("accept", "accepted"), ("merge", "merged")])
def test_accept_and_merge_text_json_and_errors(tmp_path: Path, command: str, status: str) -> None:
    db, cand = _two_people_with_candidate(tmp_path)

    yes = ["--yes"] if command == "merge" else []  # `accept` never asks

    text = _run([command, cand[:8], "--db", db, *yes])  # a short ID is enough
    assert text.exit_code == 0, text.output
    assert f"Merged into Morwen Ashby [{ID_A[:8]}]." in text.output
    assert "To undo: universal-contacts undo-merge " in text.output
    event_id = text.output.strip().rsplit(" ", 1)[1]
    assert _run(["undo-merge", event_id, "--yes", "--db", db]).exit_code == 0

    (tmp_path / "again").mkdir()
    db, cand = _two_people_with_candidate(tmp_path / "again")
    assert _run([command, cand, "--db", db, *yes]).exit_code == 0
    again = _run([command, cand, "--db", db, *yes])
    assert again.exit_code == 1
    assert "already decided (status: accepted)" in again.output
    assert "Next step: List the open suggestions." in again.output

    missing = _run([command, "no-such-candidate", "--db", db, *yes])
    assert missing.exit_code == 1
    assert "No merge candidate matches this ID." in missing.output

    (tmp_path / "j").mkdir()
    db2, cand2 = _two_people_with_candidate(tmp_path / "j")
    js = json.loads(_run([command, cand2, "--db", db2, "--json", *yes]).output)
    assert js["status"] == status
    assert js["winner_canonical_id"] == js["canonical_id"] == ID_A
    assert js["merged_canonical_id"] == ID_C and js["merge_event_id"]
    assert js["candidate_id"] == cand2


@pytest.mark.unit
def test_reject_text_json_and_errors(tmp_path: Path) -> None:
    db, cand = _two_people_with_candidate(tmp_path)
    text = _run(["reject", cand, "--db", db])
    assert text.exit_code == 0, text.output
    assert f"  Morwen Ashby ↔ Morwen Ashbey  [{cand[:8]}]  81% likely" in text.output
    assert "Marked 1 pair(s) as different people." in text.output
    conn = _store(db)[1]
    assert storage.get_merge_candidate(conn, cand)["status"] == "rejected"

    again = _run(["veto", cand, "--db", db])  # alias
    assert again.exit_code == 1
    assert "not actionable (status=rejected)" in again.output

    missing = _run(["reject", "nope", "--db", db])
    assert missing.exit_code == 1
    assert "No merge candidate matches this ID." in missing.output
    assert "Next step: List merge candidates." in missing.output
    assert _run(["veto", "--db", db]).exit_code == 2  # nothing named

    (tmp_path / "j").mkdir()
    db2, cand2 = _two_people_with_candidate(tmp_path / "j")
    js = json.loads(_run(["reject", cand2, "--db", db2, "--json"]).output)
    assert js == {"status": "rejected", "candidate_ids": [cand2], "candidate_id": cand2}


@pytest.mark.unit
def test_candidates_text_and_empty(tmp_path: Path) -> None:
    (tmp_path / "e").mkdir()
    db_empty, _ = _store(str(tmp_path / "e" / "people.db"))
    empty = _run(["candidates", "--db", db_empty])
    assert empty.exit_code == 0
    assert "No suggested duplicates." in empty.output

    db, cand = _two_people_with_candidate(tmp_path)
    result = _run(["candidates", "--db", db])
    assert result.exit_code == 0, result.output
    assert f"[{cand[:8]}]  81% likely  Morwen Ashby ↔ Morwen Ashbey  — " in result.output
    assert "1 of 1 shown. Decide them one by one: universal-contacts review" in result.output


# ── history / split / prefix resolution ─────────────────────────────────────


def _merge_log(conn: Any, from_id: str, into_id: str, **kw: Any) -> None:
    conn.execute(
        """INSERT INTO merge_log
           (merged_from_canonical_id, merged_into_canonical_id, reason, merged_at,
            merge_type, confidence, source_identifiers_snapshot)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (
            from_id,
            into_id,
            kw.get("reason", "test merge"),
            NOW_ISO,
            kw.get("merge_type"),
            kw.get("confidence"),
            json.dumps(kw.get("snapshot", [])),
        ),
    )


@pytest.mark.unit
def test_history_text_both_directions_and_missing_fields(tmp_path: Path) -> None:
    db, conn = _store(str(tmp_path / "people.db"))
    _p(conn, ID_A, "Hollis Tarn")
    _p(conn, ID_B, "Absorbed One", active=False)
    _p(conn, ID_C, "Bigger Fish")
    _merge_log(
        conn, ID_B, ID_A, merge_type="hard_id", confidence=0.987, snapshot=["apple:1", "apple:2"]
    )
    _merge_log(conn, ID_A, ID_C, merge_type=None, confidence=None, snapshot=[])
    conn.commit()

    result = _run(["history", ID_A[:8], "--db", db])
    assert result.exit_code == 0, result.output
    out = result.output
    assert "Merge history for [aaaaaaaa…] Hollis Tarn" in out
    assert "hard_id     score=0.987  absorbed [abbbbbbb…]" in out
    assert "contact_ids: apple:1, apple:2" in out
    assert "unknown     score=—      absorbed into [cccccccc…]" in out
    assert out.count("reason: test merge") == 2
    assert out.count("contact_ids:") == 1


@pytest.mark.unit
def test_ambiguous_prefix_exits_1(tmp_path: Path) -> None:
    db, conn = _store(str(tmp_path / "people.db"))
    _p(conn, ID_A, "First A")
    _p(conn, ID_B, "Second A")
    conn.commit()
    result = _run(["history", "a", "--db", db])
    assert result.exit_code == 1
    assert "Ambiguous prefix 'a' matches 2+ records" in result.output


@pytest.mark.unit
def test_split_by_identifier_rows_text(tmp_path: Path) -> None:
    db, conn = _store(str(tmp_path / "people.db"))
    _p(conn, ID_A, "Sundra Pell")
    _i(conn, ID_A, "email", "sundra@corp.example")
    row = _i(conn, ID_A, "email", "sundra.work@corp.example")
    conn.commit()

    args = ["split", "Sundra Pell", str(row), "--identifier-rows", "--db", db]  # by name
    preview = _run([*args, "--dry-run"])
    assert preview.exit_code == 0, preview.output
    assert preview.output.strip() == (
        "Dry run. Split 1 identifier(s) off 'Sundra Pell' into a new person: "
        "email:sundra.work@corp.example."
    )
    assert json.loads(_run([*args, "--dry-run", "--json"]).output) == {
        "dry_run": True,
        "original_id": ID_A,
        "moving": ["email:sundra.work@corp.example"],
    }
    declined = _run(args, input="n\n")
    assert declined.exit_code == 1 and "Not split." in declined.output
    unconfirmed = _run([*args, "--json"])  # a script is never left at a prompt
    assert unconfirmed.exit_code == 1
    assert json.loads(unconfirmed.output)["code"] == "CONFIRMATION_REQUIRED"

    result = _run(args, input="y\n")
    assert result.exit_code == 0, result.output
    assert "Split 1 identifier(s) off 'Sundra Pell'" in result.output
    assert "Split off → new person [" in result.output
    assert "The two are kept apart" in result.output
    conn = _store(db)[1]
    owners = conn.execute(
        "SELECT canonical_id FROM identifiers WHERE value = 'sundra.work@corp.example'"
        " AND valid_until IS NULL"
    ).fetchall()
    assert owners and owners[0][0] != ID_A


@pytest.mark.unit
def test_split_inactive_person_reports_not_found(tmp_path: Path) -> None:
    db, conn = _store(str(tmp_path / "people.db"))
    _p(conn, ID_A, "Gone Person", active=False)
    _i(conn, ID_A, "email", "gone@corp.example")
    conn.commit()
    result = _run(["split", ID_A, "apple:x", "--db", db])
    assert result.exit_code == 1, result.output
    assert "No active person matches this reference." in result.output


# ── correct / add-identifier / name-variants / corrections ──────────────────


@pytest.mark.unit
def test_correct_text_json_and_inactive_person(tmp_path: Path) -> None:
    db, conn = _store(str(tmp_path / "people.db"))
    _p(conn, ID_A, "Wrong Name")
    _p(conn, ID_C, "Retired", active=False)
    conn.commit()

    text = _run(
        ["correct", ID_A[:8], "preferred_name", "Right Name", "--reason", "typo", "--db", db]
    )
    assert text.exit_code == 0, text.output
    assert text.output.startswith("Corrected: ")
    js = json.loads(
        _run(
            ["correct", ID_A, "preferred_name", "Righter", "--reason", "r", "--db", db, "--json"]
        ).output
    )
    assert js["correction_id"]
    assert storage.get_person(_store(db)[1], ID_A)["preferred_name"] == "Righter"

    bad = _run(["correct", ID_C, "preferred_name", "X Y", "--reason", "r", "--db", db])
    assert bad.exit_code == 1
    assert "Error:" in bad.output


@pytest.mark.unit
def test_add_identifier_text_json_and_rejection(tmp_path: Path) -> None:
    db, conn = _store(str(tmp_path / "people.db"))
    _p(conn, ID_A, "Ident Owner")
    conn.commit()

    text = _run(["add-identifier", ID_A, "email", "io@corp.example", "--reason", "r", "--db", db])
    assert text.exit_code == 0, text.output
    assert text.output.startswith("Added: ")
    js = _run(
        ["add-identifier", ID_A, "github_handle", "io-gh", "--reason", "r", "--db", db, "--json"]
    )
    assert js.exit_code == 0, js.output
    assert json.loads(js.output)["correction_id"]

    bad = _run(["add-identifier", ID_A, "phone_e164", "not a phone", "--reason", "r", "--db", db])
    assert bad.exit_code == 1
    assert "Error:" in bad.output


@pytest.mark.unit
def test_name_variants_json_empty_and_table(tmp_path: Path) -> None:
    db, conn = _store(str(tmp_path / "people.db"))
    _p(conn, ID_A, "Variant Holder")
    conn.commit()
    empty = _run(["name-variants", ID_A, "--db", db])
    assert empty.exit_code == 0
    assert "No name variants found." in empty.output

    storage.upsert_name_variant(conn, ID_A, "V. Holder", "gmail")
    storage.upsert_name_variant(conn, ID_A, "V. Holder", "gmail")
    conn.commit()
    table = _run(["name-variants", ID_A, "--db", db])
    assert table.exit_code == 0, table.output
    assert "Name" in table.output and "-" * 60 in table.output
    assert "V. Holder" in table.output and "    2" in table.output
    js = json.loads(_run(["name-variants", ID_A, "--db", db, "--json"]).output)
    assert js == [{"name": "V. Holder", "source": "gmail", "count": 2}]


@pytest.mark.unit
def test_corrections_log_text_json_and_entity_filter(tmp_path: Path) -> None:
    """Regression: ``--entity-id`` was bound to a param name the function did not accept,
    so every ``corrections`` invocation crashed with a TypeError."""
    db, conn = _store(str(tmp_path / "people.db"))
    _p(conn, ID_A, "Corr One")
    _p(conn, ID_C, "Corr Two")
    conn.commit()

    empty = _run(["corrections", "--db", db])
    assert empty.exit_code == 0, repr(empty.exception)
    assert "No corrections found." in empty.output

    for cid, name in ((ID_A, "Corr Uno"), (ID_C, "Corr Dos")):
        r = _run(["correct", cid, "preferred_name", name, "--reason", "r", "--db", db])
        assert r.exit_code == 0, r.output

    table = _run(["corrections", "--db", db])
    assert table.exit_code == 0, repr(table.exception)
    assert "-" * 100 in table.output
    assert "Corr Uno" in table.output and "Corr Dos" in table.output

    filtered = json.loads(_run(["corrections", "--db", db, "--entity-id", ID_A, "--json"]).output)
    assert [r["entity_canonical_id"] for r in filtered] == [ID_A]
    assert filtered[0]["new_value"] == "Corr Uno"


# ── owner surfaces ──────────────────────────────────────────────────────────


@pytest.mark.unit
def test_set_owner_requires_confirm_and_reports_unknown_reference() -> None:
    unknown = _run(["set-owner", "ghost@corp.example", "--yes"])
    assert unknown.exit_code == 1
    assert "Error: No active person matches this reference." in unknown.output

    _, conn = _store()
    _p(conn, ID_A, "Owner Person")
    _i(conn, ID_A, "email", "owner@corp.example")
    conn.commit()
    declined = _run(["set-owner", "Owner Person"], input="n\n")
    assert declined.exit_code == 1 and "Owner not changed." in declined.output
    assert f"Owner Person [{ID_A}] becomes the owner (you)." in declined.output
    unconfirmed = _run(["set-owner", ID_A, "--json"])
    assert json.loads(unconfirmed.output)["code"] == "CONFIRMATION_REQUIRED"
    assert json.loads(_run(["whoami", "--json"]).output)["canonical_id"] is None
    asked = _run(["set-owner", "Owner Person"], input="y\n")
    assert asked.exit_code == 0, asked.output
    scripted = _run(["set-owner", "owner@corp.example", "--yes", "--json"])
    assert json.loads(scripted.output) == {"canonical_id": ID_A}


@pytest.mark.unit
def test_whoami_text_confirmed_owner() -> None:
    _, conn = _store()
    _p(conn, ID_A, "Owner Person")
    _i(conn, ID_A, "email", "owner@corp.example")
    conn.commit()
    assert _run(["set-owner", ID_A, "--confirm"]).exit_code == 0
    result = _run(["whoami"])
    assert result.exit_code == 0, result.output
    assert result.output.strip() == ID_A


@pytest.mark.unit
def test_whoami_text_lists_discovered_candidates(monkeypatch: pytest.MonkeyPatch) -> None:
    signal = OwnerSignal(
        name="Ysolde Marrick",
        emails=["ysolde@corp.example"],
        confidence=0.75,
        source="git_config",
    )
    monkeypatch.setattr(
        "universal_contacts.bootstrap.macos_reader.MacOSSignalReader.read_git_config",
        lambda self: signal,
    )
    result = _run(["--scan-macos-identity", "whoami"])
    assert result.exit_code == 0, result.output
    lines = result.output.splitlines()
    assert lines[0] == "No confirmed owner."
    assert any(line.startswith("  Ysolde Marrick [") for line in lines[1:]), result.output


@pytest.mark.unit
def test_assert_requires_kind_and_reference_and_surfaces_errors() -> None:
    _, conn = _store()
    _p(conn, ID_A, "Fact Person")
    conn.commit()

    partial = _run(["assert", "alias"])
    assert partial.exit_code == 2
    assert "Specify the person." in partial.output
    bare = _run(["assert"])  # shows how to use it; never runs something else
    assert bare.exit_code == 0
    assert "assert not_same REF --other REF" in bare.output

    bad = _run(["assert", "alias", ID_A])  # alias with no value
    assert bad.exit_code == 1
    assert "An alias requires a value and one person." in bad.output

    ok = _run(["assert", "alias", ID_A, "--value", "Facty"])
    assert ok.exit_code == 0, ok.output
    assert ok.output.strip()


# ── reindex / mcp / import / export ─────────────────────────────────────────


@pytest.mark.unit
def test_reindex_text_and_no_fts5_error(monkeypatch: pytest.MonkeyPatch) -> None:
    _, conn = _store()
    _p(conn, ID_A, "Index Me")
    conn.commit()
    ok = _run(["reindex"])
    assert ok.exit_code == 0, ok.output
    assert ok.output.strip() == "Indexed 1 people."

    # Simulate a SQLite build without the FTS5 module (a host-environment boundary).
    original = PeopleEngine.initialize

    def no_fts(self: PeopleEngine) -> None:
        original(self)
        self._fts_available = False

    monkeypatch.setattr(PeopleEngine, "initialize", no_fts)
    bad = _run(["reindex"])
    assert bad.exit_code == 1
    assert "does not support FTS5" in bad.output


@pytest.mark.unit
@pytest.mark.parametrize("read_only", [False, True])
def test_mcp_starts_stdio_server(monkeypatch: pytest.MonkeyPatch, read_only: bool) -> None:
    calls: list[tuple[str, set[str]]] = []

    def run(server: FastMCP, *, transport: str) -> None:
        calls.append((transport, {tool.name for tool in asyncio.run(server.list_tools())}))

    monkeypatch.setattr(FastMCP, "run", run)
    result = _run(["mcp", "--read-only"] if read_only else ["mcp"])
    assert result.exit_code == 0, result.output or repr(result.exception)
    [(transport, tools)] = calls
    assert transport == "stdio"
    assert "whois" in tools
    assert ("merge" in tools) == (not read_only)


@pytest.mark.unit
def test_import_format_resolution_and_errors(tmp_path: Path) -> None:
    unknown = tmp_path / "contacts.txt"
    unknown.write_text("[]", encoding="utf-8")
    no_fmt = _run(["import", str(unknown)])
    assert no_fmt.exit_code == 2
    assert "Supply --format json, csv, or vcard" in no_fmt.output

    explicit = _run(
        ["import", str(unknown), "--format", "json", "--json"],
    )
    assert explicit.exit_code == 0, explicit.output
    assert json.loads(explicit.output) == {"records_imported": 0, "canonical_ids": []}

    broken = tmp_path / "broken.json"
    broken.write_text("{not json", encoding="utf-8")
    err = _run(["import", str(broken)])
    assert err.exit_code == 1
    assert "Could not parse the contact data." in err.output


@pytest.mark.unit
def test_export_vcard_without_optional_dependency(monkeypatch: pytest.MonkeyPatch) -> None:
    _, conn = _store()
    _p(conn, ID_A, "Card Person")
    _i(conn, ID_A, "email", "card@corp.example")
    conn.commit()
    monkeypatch.setitem(sys.modules, "vobject", None)  # optional extra not installed
    result = _run(["export", "--format", "vcard"])
    assert result.exit_code == 1
    assert "vCard support requires the vobject package." in result.output
