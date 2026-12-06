"""Unit tests for universal-cli conventions in universal-contacts CLI."""

from __future__ import annotations

from datetime import UTC

import pytest
from click.testing import CliRunner

from universal_contacts.cli import cli


@pytest.mark.unit
def test_list_pretty_option_removed() -> None:
    """'universal-contacts list --pretty' exits with 'No such option' error."""
    runner = CliRunner()
    result = runner.invoke(cli, ["list", "--pretty"])
    assert result.exit_code != 0
    assert "No such option" in result.output


@pytest.mark.unit
def test_group_level_db_used_by_list(tmp_path) -> None:
    """'universal-contacts --db <path> list' uses the group-level --db path."""
    db_path = str(tmp_path / "people.db")

    runner = CliRunner()
    result = runner.invoke(cli, ["--db", db_path, "list", "--json"])
    assert result.exit_code == 0, result.output
    # Should return a list (possibly empty) without error
    import json

    data = json.loads(result.output)
    assert isinstance(data, list)


def test_reclassify_command_stamps_service_entity_kind(tmp_path) -> None:
    """'universal-contacts reclassify' runs the classifier standalone and persists org/service facets."""
    import json
    from datetime import datetime

    from universal_contacts.engine import PeopleEngine
    from universal_contacts.testing.factories import make_identifier, make_identity_signal

    db_path = str(tmp_path / "people.db")
    engine = PeopleEngine(db_path=db_path, now=datetime.now(tz=UTC))
    engine.initialize()
    # A no-reply role mailbox — a near-certain automated sender.
    engine.assert_identities(
        [make_identity_signal(identifiers=[make_identifier("noreply@example.com")])]
    )
    assert engine._conn is not None
    engine._conn.commit()
    engine._conn.close()

    runner = CliRunner()
    result = runner.invoke(cli, ["reclassify", "--db", db_path, "--json"])
    assert result.exit_code == 0, result.output
    counts = json.loads(result.output)
    assert counts["service"] >= 1
