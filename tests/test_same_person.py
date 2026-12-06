"""Owner-confirmed "these two are the same person" merges, over every front end."""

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
    AmbiguousReferenceError,
    MergeConfirmationError,
    MergeError,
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


def _live(engine, cid):
    return storage.is_live_person(engine._conn_or_raise(), cid)


@pytest.mark.unit
def test_names_resolve_and_merge_after_confirmation():
    engine = _engine()
    short = _add(engine, "Tov Brindle", ["tov@example.com"])
    full = _add(engine, "Tovias Brindle", ["tovias@example.org"], ["+15550100123"])

    preview = preview_merge(engine, "tov brindle", "Tovias Brindle")
    assert preview["blocked"] is None
    assert preview["keep"]["canonical_id"] == short  # oldest record survives
    assert preview["identifiers_moving"] == [
        "email:tovias@example.org",
        "phone_e164:+15550100123",
    ]
    assert _live(engine, full)  # preview writes nothing

    result = confirm_merge(
        engine, "Tov Brindle", "Tovias Brindle", preview["confirmation_token"], source="test"
    )
    assert result["canonical_id"] == short
    assert not _live(engine, full)
    survivor = engine.resolve_reference("tovias@example.org")
    assert str(survivor.canonical_id) == short
    # The old name still finds the merged person.
    assert str(engine.resolve_reference("Tovias Brindle").canonical_id) == short


@pytest.mark.unit
def test_preview_is_deterministic():
    engine = _engine()
    _add(engine, "Ysolde Marrow", ["ysolde@example.com"])
    _add(engine, "Ysa Marrow", ["ysa@example.com"])
    first = preview_merge(engine, "Ysolde Marrow", "Ysa Marrow")
    assert preview_merge(engine, "Ysolde Marrow", "Ysa Marrow") == first
    # Argument order does not change who survives or the token.
    assert preview_merge(engine, "Ysa Marrow", "Ysolde Marrow") == first


@pytest.mark.unit
def test_stale_or_wrong_token_merges_nothing():
    engine = _engine()
    a = _add(engine, "Orrin Vale", ["orrin@example.com"])
    b = _add(engine, "Orrin Valewood", ["valewood@example.com"])
    token = preview_merge(engine, a, b)["confirmation_token"]
    engine.add_identifier(b, "email", "orrin.v@example.net", "test", "test")
    with pytest.raises(MergeConfirmationError):
        confirm_merge(engine, a, b, token, source="test")
    with pytest.raises(MergeConfirmationError):
        confirm_merge(engine, a, b, "not-a-token", source="test")
    assert _live(engine, a) and _live(engine, b)


@pytest.mark.unit
def test_owner_veto_blocks_merge_and_owner_always_survives():
    engine = _engine()
    a = _add(engine, "Quenby Hollis", ["quenby@example.com"])
    b = _add(engine, "Quenby Hollister", ["hollister@example.com"])
    engine.assert_fact("not_same", a, other_person_id=b)
    preview = preview_merge(engine, a, b)
    assert preview["blocked"] and preview["confirmation_token"] is None
    with pytest.raises(MergeError):
        confirm_merge(engine, a, b, "x", source="test")

    older = _add(engine, "Pell Arden", ["pell@example.com"])
    owner = _add(engine, "Pell Ardenne", ["ardenne@example.com"])
    engine.confirm_owner(engine.resolve_reference(owner).canonical_id)
    assert preview_merge(engine, older, owner)["keep"]["canonical_id"] == owner


@pytest.mark.unit
def test_same_person_twice_is_blocked():
    engine = _engine()
    a = _add(engine, "Wenna Corle", ["wenna@example.com"])
    preview = preview_merge(engine, a, "wenna@example.com")
    assert preview["blocked"] and preview["confirmation_token"] is None


@pytest.mark.unit
def test_ambiguous_and_unknown_names_are_never_guessed():
    engine = _engine()
    first = _add(engine, "Daro Finch", ["daro1@example.com"])
    second = _add(engine, "Daro Finch", ["daro2@example.com"])
    with pytest.raises(AmbiguousReferenceError) as caught:
        engine.resolve_reference("daro finch")
    ids = {c["canonical_id"] for c in caught.value.details["candidates"]}
    assert ids == {first, second}
    with pytest.raises(PersonNotFoundError):
        engine.resolve_reference("Nobody Here")
    with pytest.raises(PersonNotFoundError):
        engine.resolve_reference("   ")


@pytest.mark.unit
def test_alias_resolves_and_short_hex_words_are_not_id_prefixes():
    engine = _engine()
    cid = _add(engine, "Abelard Strand", ["abelard@example.com"])
    engine.assert_fact("alias", cid, value="Abe")
    assert str(engine.resolve_reference("abe").canonical_id) == cid
    assert storage.find_live_person_id(engine._conn_or_raise(), cid[:7]) is None
    assert storage.find_live_person_id(engine._conn_or_raise(), cid[:8]) == cid


@pytest.mark.unit
def test_forgotten_person_is_not_resolved_by_name():
    engine = _engine()
    cid = _add(engine, "Merrit Lowe", ["merrit@example.com"])
    _add(engine, "Owner Person", ["owner@example.com"])
    engine.confirm_owner(engine.resolve_reference("owner@example.com").canonical_id)
    engine.forget_person(
        engine.resolve_reference(cid).canonical_id,
        reason="test",
        scope=ForgetScope.whole_person,
        now=NOW,
    )
    with pytest.raises(PersonNotFoundError):
        engine.resolve_reference("Merrit Lowe")


@pytest.mark.unit
def test_direct_merge_retires_open_candidates():
    engine = _engine()
    a = _add(engine, "Calla Pryce", ["calla@example.com"])
    b = _add(engine, "Calla Price", ["callap@example.org"])
    conn = engine._conn_or_raise()
    engine.generate_merge_candidates()
    c = _add(engine, "Calla Pryse", ["pryse@example.net"])
    storage.insert_merge_candidate(conn, "cand-1", a, b, 0.8, {}, "2026-01-15T12:00:00Z")
    storage.insert_merge_candidate(conn, "cand-2", b, c, 0.8, {}, "2026-01-15T12:00:00Z")
    conn.commit()
    engine.merge_persons(a, b, "test", "test")
    def status(x, y):
        key = storage.canonical_pair_key(x, y)
        row = conn.execute(
            "SELECT status FROM merge_candidates WHERE canonical_pair_key = ?", (key,)
        ).fetchone()
        return row[0]

    assert status(a, b) == "merged"
    assert status(b, c) == "superseded"


@pytest.mark.unit
def test_cli_same_person_confirms_and_respects_no(tmp_path):
    db = str(tmp_path / "people.db")
    engine = _engine(db)
    a = _add(engine, "Sorrel Wynn", ["sorrel@example.com"])
    b = _add(engine, "Sorrel Wynne", ["wynne@example.com"])
    runner = CliRunner()

    declined = runner.invoke(cli, ["--db", db, "same-person", a, b], input="n\n")
    assert declined.exit_code != 0 and "Not merged" in declined.output
    accepted = runner.invoke(cli, ["--db", db, "same-person", a, b], input="y\n")
    assert accepted.exit_code == 0, accepted.output
    assert "moves: email:wynne@example.com" in accepted.output

    c = _add(_engine(db), "Teo Ashby", ["teo@example.com"])
    d = _add(_engine(db), "Teo Ashbey", ["ashbey@example.com"])
    scripted = runner.invoke(cli, ["--db", db, "same-person", c, d, "--yes", "--json"])
    assert scripted.exit_code == 0, scripted.output
    assert json.loads(scripted.output)["merged_canonical_id"] == d
    vetoed = runner.invoke(cli, ["--db", db, "assert", "not_same", c, "--other", a])
    assert vetoed.exit_code == 0, vetoed.output
    blocked = runner.invoke(cli, ["--db", db, "same-person", c, a, "--yes"])
    assert blocked.exit_code != 0 and "different people" in blocked.output
    missing = runner.invoke(cli, ["--db", db, "same-person", "Ghost", a, "--yes"])
    assert missing.exit_code != 0


@pytest.mark.unit
def test_mcp_propose_then_merge_people_and_the_other_new_tools():
    async def exercise():
        engine = _engine()
        server = create_server(engine)
        async with create_connected_server_and_client_session(server._mcp_server) as session:

            async def call(tool, **arguments):
                result = await session.call_tool(tool, arguments)
                assert not result.isError, result.content
                return result.structuredContent

            async def fails(tool, **arguments):
                result = await session.call_tool(tool, arguments)
                assert result.isError
                return result.content[0].text

            dan = await call("add_contact", name="Dav Orlen", emails=["dav@example.com"])
            daniel = await call("add_contact", name="Davin Orlen", emails=["davin@example.org"])
            assert dan["canonical_id"] != daniel["canonical_id"]

            dupes = (await call("find_duplicates", include_similar_names=True))["result"]
            assert any(g["facet"] == "name_similarity" for g in dupes)

            preview = await call(
                "propose_merge", reference_a="Dav Orlen", reference_b="Davin Orlen"
            )
            assert "into 'Dav Orlen'" in preview["summary"]
            assert "changed since the preview" in await fails(
                "merge_people",
                reference_a="Dav Orlen",
                reference_b="Davin Orlen",
                confirmation_token="wrong",
            )
            merged = await call(
                "merge_people",
                reference_a="Dav Orlen",
                reference_b="Davin Orlen",
                confirmation_token=preview["confirmation_token"],
            )
            assert merged["canonical_id"] == dan["canonical_id"]
            person = (await call("get_person", reference="davin@example.org"))["person"]
            assert person["canonical_id"]["value"] == dan["canonical_id"]
            missing = await fails("get_person", reference="Nobody")
            assert '"code": "PERSON_NOT_FOUND_ERROR"' in missing

            added = await call(
                "add_identifier",
                reference="Dav Orlen",
                identifier_type="phone_e164",
                value="+15550100777",
            )
            assert added["correction_id"]
            rows = (await call("list_identifiers", reference="Dav Orlen"))["result"]
            phone = next(r for r in rows if r["identifier_type"] == "phone_e164")
            await call(
                "remove_identifier", reference="Dav Orlen", identifier_row_id=phone["row_id"]
            )
            await call("rename_person", reference="Dav Orlen", name="Davin Orlen")
            exported = json.loads((await call("export", format="json"))["result"])
            assert exported == [
                {
                    "name": "Davin Orlen",
                    "emails": ["dav@example.com", "davin@example.org"],
                    "phones": [],
                }
            ]
            assert "invalid email" in await fails("add_contact", emails=["nope"])

    asyncio.run(exercise())
