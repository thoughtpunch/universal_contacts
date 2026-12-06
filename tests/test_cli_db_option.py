"""The group-level ``universal-contacts --db PATH`` must reach every subcommand.

Regression: 23 subcommands declare their own ``--db`` option and ignored the group-level one,
silently opening the DEFAULT store — so ``universal-contacts --db X merge …`` mutated the wrong
database with no error.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from click.testing import CliRunner

from universal_contacts.cli import cli
from universal_contacts.engine import PeopleEngine

NOW = datetime(2024, 1, 15, 12, 0, 0, tzinfo=UTC)
NOW_ISO = NOW.isoformat()


def _seed(db_path: Path, cid: str, name: str) -> None:
    engine = PeopleEngine(db_path=str(db_path), now=NOW)
    engine.initialize()
    conn = engine._conn_or_raise()
    conn.execute(
        "INSERT INTO persons (id, preferred_name, created_at, updated_at) VALUES (?, ?, ?, ?)",
        (cid, name, NOW_ISO, NOW_ISO),
    )
    conn.commit()


def _ids(result_output: str) -> set[str]:
    return {row["canonical_id"] for row in json.loads(result_output)}


@pytest.mark.unit
def test_group_db_option_reaches_subcommand(tmp_path: Path) -> None:
    target = tmp_path / "target.db"
    _seed(target, "target-person", "42")  # numeric name → junk_name quality issue
    result = CliRunner().invoke(cli, ["--db", str(target), "quality", "--json"])
    assert result.exit_code == 0, result.output
    assert "target-person" in _ids(result.output)


@pytest.mark.unit
def test_group_db_option_never_falls_back_to_default_store(tmp_path: Path) -> None:
    target = tmp_path / "target.db"
    _seed(target, "target-person", "42")
    CliRunner().invoke(cli, ["--db", str(target), "stats", "--json"])
    default_store = tmp_path / "uc_home" / "db" / "people.db"
    assert not default_store.exists(), "group --db was ignored; the default store was opened"


@pytest.mark.unit
def test_subcommand_db_option_wins_over_group_option(tmp_path: Path) -> None:
    group_db, sub_db = tmp_path / "group.db", tmp_path / "sub.db"
    _seed(group_db, "group-person", "42")
    _seed(sub_db, "sub-person", "43")
    result = CliRunner().invoke(
        cli, ["--db", str(group_db), "quality", "--json", "--db", str(sub_db)]
    )
    assert result.exit_code == 0, result.output
    ids = _ids(result.output)
    assert "sub-person" in ids and "group-person" not in ids
