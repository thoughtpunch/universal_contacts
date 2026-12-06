"""Regression tests for the 2026-12 cross-model review findings."""

import asyncio
import json
from datetime import UTC, datetime

import pytest
from click.testing import CliRunner
from mcp.shared.memory import create_connected_server_and_client_session

from universal_contacts import storage
from universal_contacts.cli import cli
from universal_contacts.engine import PeopleEngine
from universal_contacts.errors import (
    CandidateNotFoundError,
    IdentifierConflictError,
    MergeConfirmationError,
    PersonNotFoundError,
)
from universal_contacts.file_contacts import ContactRecord, ingest_records
from universal_contacts.mcp_server import create_server
from universal_contacts.same_person import confirm_merge, preview_merge
from universal_contacts.schemas.identity import ForgetScope

NOW = datetime(2026, 1, 15, 12, tzinfo=UTC)


def _engine(db_path=":memory:"):
    engine = PeopleEngine(db_path=db_path, now=NOW, default_phone_region="US")
    engine.initialize()
    return engine


def _add(engine, name, emails=(), phones=()):
    record = ContactRecord(name=name, emails=list(emails), phones=list(phones))
    return ingest_records(engine, [record], source="test", now=NOW, default_phone_region="US")[
        "canonical_ids"
    ][0]


@pytest.mark.unit
def test_add_identifier_refuses_an_identifier_someone_else_holds():
    engine = _engine()
    a = _add(engine, "Ilse Varga", ["ilse@example.com"])
    b = _add(engine, "Odo Penn", ["odo@example.com"])
    before = len(engine.read_corrections())
    with pytest.raises(IdentifierConflictError) as caught:
        engine.add_identifier(b, "email", "ILSE@example.com", "test", "test")
    assert caught.value.details["holder_canonical_id"] == a
    assert len(engine.read_corrections()) == before  # no fake audit row
    # Re-adding your own identifier is still fine.
    engine.add_identifier(a, "email", "ilse@example.com", "test", "test")


@pytest.mark.unit
def test_removed_identifier_stops_matching_search():
    engine = _engine()
    cid = _add(engine, "Rune Ostby", ["rune@example.com"], ["+15550100444"])
    rows = engine.list_identifier_rows(cid)
    phone = next(r for r in rows if r["identifier_type"] == "phone_e164")
    assert engine.search("15550100444")
    engine.remove_identifier(cid, str(phone["id"]), "test", "test")
    assert not engine.search("15550100444")


@pytest.mark.unit
def test_unknown_email_or_phone_never_falls_back_to_a_name():
    engine = _engine()
    _add(engine, "ghost@example.com", ["real@example.com"])  # a junk name that looks like email
    with pytest.raises(PersonNotFoundError):
        engine.resolve_reference("ghost@example.com")
    _add(engine, "555 0100 999", ["digits@example.com"])
    with pytest.raises(PersonNotFoundError):
        engine.resolve_reference("555 0100 999")


@pytest.mark.unit
def test_names_match_with_unicode_case_folding_and_literal_wildcards():
    engine = _engine()
    cid = _add(engine, "Émile Ørsted", ["emile@example.com"])
    assert str(engine.resolve_reference("émile ørsted").canonical_id) == cid
    assert str(engine.resolve_reference("ÉMILE ØRSTED").canonical_id) == cid
    pct = _add(engine, "Odd%Name", ["odd@example.com"])
    engine.assert_fact("alias", pct, value="100% Kai")
    assert [str(p.canonical_id) for p in engine.search("0% K")] == [pct]
    assert engine.search("%") == [] or all(str(p.canonical_id) == pct for p in engine.search("%"))


@pytest.mark.unit
def test_confirm_rechecks_under_the_write_lock(monkeypatch):
    engine = _engine()
    a = _add(engine, "Lark Denby", ["lark@example.com"])
    b = _add(engine, "Lark Denbigh", ["denbigh@example.com"])
    token = preview_merge(engine, a, b)["confirmation_token"]
    original = engine.merge_persons

    def sneak_in_a_write(*args, **kwargs):
        # A change lands after the up-front check but before the merge takes its lock.
        engine.add_identifier(b, "email", "lark.d@example.net", "test", "test")
        return original(*args, **kwargs)

    monkeypatch.setattr(engine, "merge_persons", sneak_in_a_write)
    with pytest.raises(MergeConfirmationError):
        confirm_merge(engine, a, b, token, source="test")
    assert storage.is_live_person(engine._conn_or_raise(), b)


@pytest.mark.unit
def test_token_changes_when_names_or_vetoes_change():
    engine = _engine()
    a = _add(engine, "Fen Ashdown", ["fen@example.com"])
    b = _add(engine, "Fenwick Ashdown", ["fenwick@example.com"])
    c = _add(engine, "Unrelated Person", ["unrelated@example.com"])
    first = preview_merge(engine, a, b)["confirmation_token"]
    conn = engine._conn_or_raise()
    with conn:
        storage.upsert_name_variant(conn, b, "Fenny", "test")
    second = preview_merge(engine, a, b)["confirmation_token"]
    assert second != first
    engine.assert_fact("not_same", b, other_person_id=c)
    assert preview_merge(engine, a, b)["confirmation_token"] != second


@pytest.mark.unit
def test_survivor_is_oldest_by_instant_not_by_text():
    engine = _engine()
    a = _add(engine, "Tam Holt", ["tam@example.com"])
    b = _add(engine, "Tam Holte", ["holte@example.com"])
    conn = engine._conn_or_raise()
    with conn:
        # b is older as an instant (01:00Z) but sorts later as text ('+...' offset form).
        conn.execute(
            "UPDATE persons SET created_at = ? WHERE id = ?", ("2026-01-02T05:00:00+00:00", a)
        )
        conn.execute(
            "UPDATE persons SET created_at = ? WHERE id = ?", ("2026-01-02T03:00:00+02:00", b)
        )
    assert preview_merge(engine, a, b)["keep"]["canonical_id"] == b


@pytest.mark.unit
def test_duplicate_report_keeps_members_aligned_and_ignores_closed_tenures():
    engine = _engine()
    conn = engine._conn_or_raise()
    one = _add(engine, "Smith, Ana", ["shared@example.com"])
    two = _add(engine, "Smith, Ana", ["ana2@example.com"])
    old = _add(engine, "Former Holder", ["former@example.com"])
    stamp = "'2026-01-01T00:00:00Z'"
    with conn:
        # The same address held today by `two` as a calendar email (an open tenure) ...
        conn.execute(
            "INSERT INTO identifiers (canonical_id, identifier_type, value, normalized_value, "
            "source, observed_at, created_at, updated_at, ingested_at, valid_from) VALUES "
            f"(?, 'calendar_email', 'shared@example.com', 'shared@example.com', 'test', "
            f"{stamp}, {stamp}, {stamp}, {stamp}, {stamp})",
            (two,),
        )
        # ... and by `old` years ago (a closed tenure, which is not evidence today).
        conn.execute(
            "INSERT INTO identifiers (canonical_id, identifier_type, value, normalized_value, "
            "source, observed_at, created_at, updated_at, ingested_at, valid_from, valid_until) "
            "VALUES (?, 'zoom_email', 'shared@example.com', 'shared@example.com', 'test', "
            f"{stamp}, {stamp}, {stamp}, {stamp}, '2020-01-01T00:00:00Z', "
            "'2021-01-01T00:00:00Z')",
            (old,),
        )
    hits = storage.find_email_collisions(conn)
    assert len(hits) == 1
    assert dict(zip(hits[0]["canonical_ids"], hits[0]["preferred_names"], strict=True)) == {
        one: "Smith, Ana",
        two: "Smith, Ana",
    }
    assert storage.find_phone_collisions(conn) == []


@pytest.mark.unit
def test_duplicate_groups_skip_pairs_the_owner_vetoed():
    engine = _engine()
    a = _add(engine, "Bryn Cole", ["bryn1@example.com"])
    b = _add(engine, "Bryn Cole", ["bryn2@example.com"])
    assert any(g["facet"] == "exact_name" for g in engine.find_duplicate_groups())
    engine.assert_fact("not_same", a, other_person_id=b)
    assert not any(g["facet"] == "exact_name" for g in engine.find_duplicate_groups())


@pytest.mark.unit
def test_accepting_a_candidate_keeps_the_absorbed_name_searchable():
    engine = _engine()
    a = _add(engine, "Wynn Calder", ["wynn@example.com"])
    b = _add(engine, "Wynfrid Calder", ["wynfrid@example.org"])
    conn = engine._conn_or_raise()
    with conn:
        storage.insert_merge_candidate(conn, "c1", a, b, 0.8, {}, NOW.isoformat())
    (candidate_id,) = conn.execute(
        "SELECT id FROM merge_candidates WHERE canonical_pair_key = ?",
        (storage.canonical_pair_key(a, b),),
    ).fetchone()
    engine.accept_merge(candidate_id)
    assert str(engine.resolve_reference("Wynfrid Calder").canonical_id) == a


@pytest.mark.unit
def test_explain_match_hides_forgotten_people():
    engine = _engine()
    owner = _add(engine, "Owner Self", ["owner@example.com"])
    engine.confirm_owner(engine.resolve_reference(owner).canonical_id)
    a = _add(engine, "Nim Arlo", ["nim@example.com"])
    b = _add(engine, "Nim Arlow", ["arlow@example.com"])
    conn = engine._conn_or_raise()
    with conn:
        storage.insert_merge_candidate(conn, "c2", a, b, 0.8, {}, NOW.isoformat())
    (candidate_id,) = conn.execute(
        "SELECT id FROM merge_candidates WHERE canonical_pair_key = ?",
        (storage.canonical_pair_key(a, b),),
    ).fetchone()
    engine.forget_person(
        engine.resolve_reference(b).canonical_id,
        reason="test",
        scope=ForgetScope.whole_person,
        now=NOW,
    )
    with pytest.raises(CandidateNotFoundError):
        engine.explain_match(candidate_id)


@pytest.mark.unit
def test_cli_corrections_lists_the_audit_log(tmp_path):
    db = str(tmp_path / "people.db")
    engine = _engine(db)
    cid = _add(engine, "Pia Lund", ["pia@example.com"])
    engine.correct_person(cid, "preferred_name", "Pia Lundqvist", "test", "test")
    runner = CliRunner()
    table = runner.invoke(cli, ["corrections", "--db", db, "--entity-id", cid])
    assert table.exit_code == 0, table.output
    assert "Type" in table.output and cid in table.output
    as_json = runner.invoke(cli, ["corrections", "--db", db, "--json"])
    assert json.loads(as_json.output)[0]["entity_canonical_id"] == cid
    empty = runner.invoke(cli, ["corrections", "--db", db, "--entity-id", "nobody"])
    assert "No corrections found." in empty.output


@pytest.mark.unit
def test_mcp_errors_carry_type_message_and_details():
    async def exercise():
        engine = _engine()
        _add(engine, "Juno Reyes", ["juno1@example.com"])
        _add(engine, "Juno Reyes", ["juno2@example.com"])
        server = create_server(engine)
        async with create_connected_server_and_client_session(server._mcp_server) as session:
            result = await session.call_tool(
                "propose_merge", {"reference_a": "Juno Reyes", "reference_b": "juno1@example.com"}
            )
            assert result.isError
            payload = json.loads(result.content[0].text.split(": ", 1)[1])
            assert payload["error"] == "AmbiguousReferenceError"
            assert payload["code"] == "AMBIGUOUS_REFERENCE_ERROR"
            assert len(payload["details"]["candidates"]) == 2
            assert payload["details"]["user_action"]

    asyncio.run(exercise())
