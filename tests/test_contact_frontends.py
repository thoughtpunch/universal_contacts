"""End-to-end CLI and MCP coverage against isolated contact stores."""

import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from click.testing import CliRunner
from mcp.shared.memory import create_connected_server_and_client_session

from universal_contacts import storage
from universal_contacts.cli import cli
from universal_contacts.engine import PeopleEngine
from universal_contacts.errors import PersonNotFoundError
from universal_contacts.mcp_server import create_server
from universal_contacts.schemas.identity import IdentifierType

NOW = datetime(2026, 1, 1, tzinfo=UTC)


def test_cli_files_lookup_and_owner_facts(tmp_path):
    db = tmp_path / "people.db"
    contacts = tmp_path / "contacts.csv"
    contacts.write_text(
        "name,email,phone\n"
        "Liora Quillmere,liora@example.com,2222 0147\n"
        "Nerel Plumwick,nerel@example.com,\n",
        encoding="utf-8",
    )
    runner = CliRunner()

    def invoke(*args):
        result = runner.invoke(cli, ["--db", str(db), "--phone-region", "CR", *args])
        assert result.exit_code == 0, result.output or repr(result.exception)
        return result.output

    preview = json.loads(invoke("import", str(contacts), "--dry-run", "--json"))
    assert preview == {"dry_run": True, "records": 2, "would_match_existing": 0, "would_create": 2}
    assert json.loads(invoke("list", "--json")) == []  # a dry run writes nothing
    imported = json.loads(invoke("import", str(contacts), "--source", "sample", "--json"))
    liora, nerel = imported["canonical_ids"]
    assert json.loads(invoke("import", str(contacts), "--source", "sample", "--json")) == imported
    again = invoke("import", str(contacts), "--dry-run")
    assert "2 contact(s) are valid. 2 share an email or phone with someone already here" in again
    assert "Nothing was written." in again and "Tip: snapshot first with: sqlite3 " in again
    summary = invoke("import", str(contacts), "--source", "sample")
    assert "Imported 2 contact(s): 0 new people, 2 in all." in summary
    assert "0 suggested duplicate(s) to review: universal-contacts review" in summary
    assert json.loads(invoke("whois", "2222 0147", "--json"))["canonical_id"] == liora
    invoke("set-owner", nerel, "--confirm")
    assert json.loads(invoke("whoami", "--json"))["canonical_id"] == nerel
    invoke("assert", "alias", liora, "--value", "Lio")
    invoke("assert", "relationship", liora, "--value", "colleague")
    invoke("assert", "not_same", liora, "--other", nerel)
    found = json.loads(invoke("search", "Lio", "--json"))
    assert [item["canonical_id"]["value"] for item in found] == [liora]
    facts = json.loads(invoke("show", liora[:8], "--json"))["owner_facts"]
    assert [entry["kind"] for entry in facts] == ["alias", "relationship", "not_same"]
    exported = json.loads(invoke("export"))
    assert exported[0] == {
        "name": "Liora Quillmere",
        "emails": ["liora@example.com"],
        "phones": ["+50622220147"],
    }
    assert "Liora Quillmere,liora@example.com,+50622220147" in invoke("export", "--format", "csv")
    assert json.loads(invoke("health", "--json"))["fts"] == {"missing": 0, "surplus": 0, "stale": 0}

    roundtrip = tmp_path / "contacts.json"
    roundtrip.write_text(json.dumps(exported), encoding="utf-8")
    restored = runner.invoke(
        cli, ["import", str(roundtrip), "--json", "--db", str(tmp_path / "restored.db")]
    )
    assert restored.exit_code == 0
    assert json.loads(restored.output)["records_imported"] == 2


def test_cli_reindex_repairs_fts_without_touching_canonical_rows(tmp_path):
    db = tmp_path / "people.db"
    engine = PeopleEngine(db_path=str(db), now=NOW)
    engine.initialize()
    timestamp = NOW.isoformat()
    conn = engine._conn_or_raise()
    with conn:
        storage.create_person(conn, "stale", "Liora Quillmere", timestamp)
        storage.create_person(conn, "missing", "Nerel Plumwick", timestamp)
        storage.create_person(conn, "forgotten", "Silvi Marshfern", timestamp)
        conn.execute("UPDATE persons SET forgotten_at = ? WHERE id = 'forgotten'", (timestamp,))
        storage.update_fts(conn, "stale", "Old Name", "old", True)
        storage.update_fts(conn, "orphan", "Orphan", "", True)
        storage.update_fts(conn, "forgotten", "Silvi Marshfern", "", True)
        conn.execute("INSERT INTO persons_fts VALUES ('stale', 'Old Name', 'old')")
    before = conn.execute("SELECT * FROM persons ORDER BY id").fetchall()

    runner = CliRunner()
    health = runner.invoke(cli, ["--db", str(db), "health", "--json"])
    assert health.exit_code == 0, health.output
    assert json.loads(health.output)["fts"] == {"missing": 1, "surplus": 3, "stale": 1}
    for _ in range(2):
        repair = runner.invoke(cli, ["--db", str(db), "reindex", "--json"])
        assert repair.exit_code == 0, repair.output
        assert json.loads(repair.output) == {"indexed": 2}
    assert conn.execute("SELECT * FROM persons ORDER BY id").fetchall() == before
    assert engine.health(check_fts=True)["fts"] == {"missing": 0, "surplus": 0, "stale": 0}


def test_macos_owner_scan_requires_opt_in(monkeypatch):
    from universal_contacts.bootstrap.macos_reader import MacOSSignalReader

    reads = []

    def read(reader):
        reads.append(reader)

    monkeypatch.setattr(MacOSSignalReader, "read_accounts_db", read)
    PeopleEngine(now=NOW).initialize()
    assert not reads
    PeopleEngine(now=NOW, scan_macos_identity=True).initialize()
    assert len(reads) == 1


def test_mcp_session_tools():
    async def exercise():
        engine = PeopleEngine(now=NOW, default_phone_region="CR")
        engine.initialize()
        server = create_server(engine)
        async with create_connected_server_and_client_session(server._mcp_server) as session:
            tools = {tool.name: tool.annotations for tool in (await session.list_tools()).tools}
            read = {
                "get_status",
                "search_people",
                "get_person",
                "whois",  # earlier name of get_person
                "list_identifiers",
                "list_candidates",
                "explain_match",
                "find_duplicates",
                "propose_merge",
                "list_merges",
                "preview_undo",
                "export",
            }
            # Adds something; undoes or overwrites no earlier decision.
            additive = {
                "reject_candidate",
                "veto",  # earlier name of reject_candidate
                "assert_fact",
                "add_contact",
                "add_identifier",
                "rename_person",
            }
            destructive = {
                "accept_candidate",
                "merge",  # earlier name of accept_candidate
                "split",
                "set_owner",
                "import",
                "merge_people",
                "undo_merge",
                "remove_identifier",
            }
            assert set(tools) == read | additive | destructive
            for name, annotations in tools.items():
                assert annotations.readOnlyHint == (name in read)
                assert annotations.destructiveHint == (name in destructive)
                assert annotations.idempotentHint == (name in read)
            described = {tool.name: tool for tool in (await session.list_tools()).tools}
            assert described["merge"].description.startswith("Deprecated name of accept_candidate")
            for name, tool in described.items():  # one name for a person argument, everywhere
                assert not {"person", "person_a", "identifier_id"} & set(
                    tool.inputSchema.get("properties", {})
                ), name

            async def call(name, **arguments):
                result = await session.call_tool(name, arguments)
                assert not result.isError, result.content
                return result.structuredContent

            imported = await call(
                "import",
                format="json",
                content=json.dumps(
                    [
                        {
                            "name": "Liora Quillmere",
                            "emails": ["liora@example.com"],
                            "phones": ["2222 0147"],
                        },
                        {"name": "Nerel Plumwick", "emails": ["nerel@example.com"]},
                        {"name": "Silvi Marshfern", "emails": ["silvi@example.com"]},
                    ]
                ),
            )
            liora, nerel, silvi = imported["canonical_ids"]
            assert (await call("whois", reference="2222 0147"))["person"]["canonical_id"][
                "value"
            ] == liora
            assert await call("get_status") == {
                "person_count": 3,
                "pending_candidates": 0,
                "deferred_candidates": 0,
                "owner": None,
            }
            assert engine.resolve_value("2222 0147", IdentifierType.phone_e164) is not None
            await call("set_owner", reference=nerel)
            assert (await call("get_status"))["owner"] == {
                "canonical_id": nerel,
                "preferred_name": "Nerel Plumwick",
            }
            await call("assert_fact", kind="alias", reference=liora, value="Lio")
            await call("assert_fact", kind="relationship", reference=liora, value="colleague")
            found = await call("get_person", reference=liora)
            assert [fact["kind"] for fact in found["owner_facts"]] == ["alias", "relationship"]
            assert len((await call("search_people", query="Lio"))["result"]) == 1

            identifiers = (await call("list_identifiers", reference=liora))["result"]
            phone = next(item for item in identifiers if item["identifier_type"] == "phone_e164")
            assert set(phone) == {"row_id", "identifier_type", "value"}
            split = await call("split", reference=liora, identifier_row_ids=[phone["row_id"]])
            assert split["identifiers_moved"] == 1
            split_id = split["canonical_id"]
            assert storage.is_pair_vetoed(engine._conn_or_raise(), split_id, liora)

            conn = engine._conn_or_raise()
            with conn:
                storage.insert_merge_candidate(
                    conn, "reject", liora, silvi, 0.74, {}, NOW.isoformat()
                )
                storage.insert_merge_candidate(
                    conn, "accept", liora, nerel, 0.77, {}, NOW.isoformat()
                )
            listing = await call("list_candidates")
            assert (listing["total"], listing["offset"], listing["returned"]) == (2, 0, 2)
            first, second = listing["candidates"]
            # Most confident first; each names both people, so no lookup per candidate.
            assert (first["candidate_id"], second["candidate_id"]) == ("accept", "reject")
            assert first["person_a"]["preferred_name"] == "Liora Quillmere"
            assert first["person_b"] == {
                "canonical_id": nerel,
                "preferred_name": "Nerel Plumwick",
                "is_owner": True,
                "emails": ["nerel@example.com"],
                "phones": [],
                "identifiers": [
                    {"type": "email", "value": "nerel@example.com", "source": "file_import"}
                ],
                "sources": ["file_import"],
            }
            assert (first["confidence_percent"], first["confidence_label"]) == (77, "likely")
            assert first["headline"] and "reasons" not in first
            page = await call("list_candidates", limit=1, offset=1)
            assert [c["candidate_id"] for c in page["candidates"]] == ["reject"]
            assert (await call("list_candidates", min_score=0.75))["total"] == 1
            assert (await call("list_candidates", owner_only=True))["total"] == 0

            explained = await call("explain_match", candidate_id="reject")
            assert explained["score"] == 0.74 and explained["status"] == "pending"
            assert explained["owner_explanation"]["confidence_label"] == "likely"
            assert explained["reasons"] == {}  # the scorer's structured evidence stays beside it
            assert (await call("veto", candidate_id="reject"))["status"] == "rejected"
            preview = (await call("explain_match", candidate_id="accept"))["merge_preview"]
            refused = await session.call_tool(
                "accept_candidate", {"candidate_id": "accept", "confirmation_token": "wrong"}
            )
            assert refused.isError
            error = json.loads(refused.content[0].text.split(": ", 1)[1])
            assert error["error"] == "MergeConfirmationError"
            assert "explain_match" in error["details"]["user_action"]
            merged = await call(
                "merge",  # the earlier name still works
                candidate_id="accept",
                confirmation_token=preview["confirmation_token"],
                preferred_name="Nerel Q. Plumwick",
            )
            assert merged["canonical_id"] == nerel and merged["merge_event_id"]
            assert engine.resolve_reference(nerel).preferred_name == "Nerel Q. Plumwick"
            decided = await call("explain_match", candidate_id="accept")
            assert decided["merge_preview"] is None
            assert storage.is_pair_vetoed(conn, nerel, silvi)
            assert (await call("explain_match", candidate_id="accept"))["status"] == "accepted"
            assert (await call("search_people", query="Lio"))["result"][0]["canonical_id"][
                "value"
            ] == nerel
            assert any(
                f["kind"] == "alias"
                for f in (await call("get_person", reference=nerel))["owner_facts"]
            )

            replay = await call(
                "import",
                format="json",
                content='[{"name":"Liora Quillmere","emails":["liora@example.com"],"phones":["2222 0147"]}]',
            )
            assert replay["canonical_ids"]
            dry = await call(
                "import",
                format="json",
                dry_run=True,
                content='[{"emails":["liora@example.com"]},{"emails":["new@example.com"]}]',
            )
            assert dry == {
                "dry_run": True, "records": 2, "would_match_existing": 1, "would_create": 1
            }
            assert engine.resolve_reference("liora@example.com")
            everyone = json.loads((await call("export"))["result"])
            assert json.loads((await call("export", limit=1, offset=1))["result"]) == everyone[1:2]
            assert (
                engine.resolve_value("2222 0147", IdentifierType.phone_e164)
                != engine.get_confirmed_owner()
            )

    asyncio.run(exercise())


@pytest.fixture
def whois_store(tmp_path):
    db = tmp_path / "people.db"
    engine = PeopleEngine(db_path=str(db), now=NOW, default_phone_region="CR")
    engine.initialize()
    person = "06666666-0000-4000-8000-000000000001"
    other = "06666666-0000-4000-8000-000000000002"
    conn = engine._conn_or_raise()
    with conn:
        storage.create_person(conn, person, "Liórava Quillmere", NOW.isoformat())
        storage.create_person(conn, other, "Nerel Quillmere", NOW.isoformat())
        storage.upsert_name_variant(conn, person, "Lióra Ashmere", "sample")
        storage.upsert_name_variant(conn, person, "Fernbriar, Zírella", "sample")
        storage.insert_merge_candidate(conn, "review", person, other, 0.75, {}, NOW.isoformat())
    for kind, value in (
        ("email", "Liórava@EXAMPLE.COM"),
        ("phone_e164", "2222 0147"),
        ("whatsapp_jid", "15550100123@LID"),
        ("slack_uid", "USAMPLE01"),
    ):
        engine.add_identifier(person, kind, value, "Synthetic lookup fixture", "sample")
    engine.assert_fact("alias", person, value="Lívy")
    engine.assert_fact("alias", person, value="Quill")
    engine.assert_fact("alias", other, value="Quíll")
    return db, engine, person, other


def test_read_only_mcp_tools_and_whois(whois_store):
    _, engine, person, other = whois_store

    async def exercise():
        server = create_server(engine, read_only=True)
        conn = engine._conn_or_raise()
        before = tuple(conn.iterdump())
        async with create_connected_server_and_client_session(server._mcp_server) as session:
            tools = (await session.list_tools()).tools
            assert {tool.name for tool in tools} == {
                "get_status", "search_people", "get_person", "whois", "list_identifiers",
                "list_candidates", "explain_match",
            }
            assert all(tool.annotations.readOnlyHint for tool in tools)
            preview = await session.call_tool("explain_match", {"candidate_id": "review"})
            assert not preview.isError
            token = preview.structuredContent["merge_preview"]["confirmation_token"]
            assert token
            refused = await session.call_tool(
                "merge", {"candidate_id": "review", "confirmation_token": token}
            )
            assert refused.isError
            assert "unknown tool" in refused.content[0].text.lower()

            found = []
            for reference in (
                "LIVY", "LIORAVA", "liorava quillmere", "Liora Ashmere", "Liora", "2222 0147",
                "LIORAVA@EXAMPLE.COM", "15550100123@lid", "usample01", "Zirella", person,
            ):
                result = await session.call_tool("whois", {"reference": reference})
                assert not result.isError, result.content
                card = result.structuredContent
                assert card["person"]["canonical_id"]["value"] == person
                found.append(card)
            assert all(card == found[0] for card in found)
            card = found[0]
            assert card["person"]["preferred_name"] == "Liórava Quillmere"
            assert "Lívy" in card["nicknames"]
            assert "Lióra Ashmere" in {v["variant"] for v in card["name_variants"]}
            assert {
                (i["identifier_type"], i["normalized_value"]) for i in card["person"]["identifiers"]
            } == {
                ("email", "liórava@example.com"), ("phone_e164", "+50622220147"),
                ("whatsapp_jid", "15550100123@lid"), ("slack_uid", "USAMPLE01"),
            }

            ambiguous = await session.call_tool("whois", {"reference": "QUILL"})
            assert not ambiguous.isError
            assert ambiguous.structuredContent["person"] is None
            assert {c["canonical_id"] for c in ambiguous.structuredContent["candidates"]} == {
                person, other,
            }
            missing = await session.call_tool("whois", {"reference": "Lior"})
            assert missing.structuredContent == {"person": None}
        assert tuple(conn.iterdump()) == before

    asyncio.run(exercise())


def test_cli_whois_and_phone_region_precedence(whois_store):
    db, _, person, other = whois_store
    runner = CliRunner()

    def invoke(reference, *options, as_json=True):
        args = ["--db", str(db), *options, "whois", reference]
        if as_json:
            args.append("--json")
        return runner.invoke(cli, args, env={"UNIVERSAL_CONTACTS_PHONE_REGION": "CR"})

    for reference in ("LIVY", "Liorava", "Liora Ashmere", "15550100123@lid", "2222 0147"):
        result = invoke(reference)
        assert result.exit_code == 0, result.output
        card = json.loads(result.output)
        assert card["canonical_id"] == person
        assert "Lívy" in card["nicknames"]
        assert card["identifiers"]["phone_e164"][0]["normalized_value"] == "+50622220147"

    assert invoke("2222 0147", "--phone-region", "US").exit_code == 1
    ambiguous = invoke("quill")
    assert ambiguous.exit_code == 0
    assert {item["canonical_id"] for item in json.loads(ambiguous.output)["candidates"]} == {
        person, other,
    }
    text_result = invoke("quill", as_json=False)
    assert text_result.exit_code == 0
    assert person in text_result.output and other in text_result.output


def test_whois_shared_first_name_returns_five_live_candidates(whois_store):
    _, engine, person, _ = whois_store
    conn = engine._conn_or_raise()
    ids = [f"06666666-0000-4000-8000-{n:012d}" for n in range(3, 10)]
    with conn:
        for n, canonical_id in enumerate(ids):
            storage.create_person(conn, canonical_id, f"Liorava Fernbriar {n}", NOW.isoformat())
        conn.execute("UPDATE persons SET forgotten_at = ? WHERE id = ?", (NOW.isoformat(), ids[0]))
        conn.execute("UPDATE persons SET is_active = 0 WHERE id = ?", (ids[1],))

    found, candidates = engine.lookup_person("Liorava")
    assert found is None
    assert [c["canonical_id"] for c in candidates] == [person, *ids[2:6]]
    assert engine.lookup_person("LIÓRAVA") == (None, candidates)
    with pytest.raises(PersonNotFoundError):
        engine.require_person_id("Liorava")


def test_vcard_roundtrip_when_codec_is_installed(tmp_path):
    pytest.importorskip("vobject")
    contact = tmp_path / "sample.vcf"
    contact.write_text(
        "BEGIN:VCARD\nVERSION:3.0\nFN:Liora Quillmere\nN:Quillmere;Liora;;;\n"
        "EMAIL:liora@example.com\nEND:VCARD\n",
        encoding="utf-8",
    )
    runner = CliRunner()
    prefix = ["--db", str(tmp_path / "people.db")]
    result = runner.invoke(cli, [*prefix, "import", str(contact)])
    assert result.exit_code == 0, result.output
    output = runner.invoke(cli, [*prefix, "export", "--format", "vcard"])
    assert output.exit_code == 0, output.output
    assert "FN:Liora Quillmere" in output.output and "liora@example.com" in output.output


def test_source_and_tests_use_generic_naming():
    import re

    project = Path(__file__).resolve().parents[1]
    legacy = "r" + "oz"
    pattern = re.compile(rf"(?i)(?:{legacy}elyn|(?<![a-z]){legacy}(?![a-z]))")
    offenders = []
    for directory in ("src", "tests"):
        for path in (project / directory).rglob("*"):
            if path.suffix not in {".py", ".json", ".md", ".toml"}:
                continue
            content = path.read_text(encoding="utf-8")
            if path == project / "tests/test_legacy_database_import.py":
                # The owner maintains this separate migration script at its established path.
                content = content.replace(f'"import_{legacy}elyn.py"', "", 1)
            if pattern.search(path.name) or pattern.search(content):
                offenders.append(str(path.relative_to(project)))
    assert not offenders


def test_whois_blank_lookups_match_nothing(whois_store):
    _, engine, _, _ = whois_store
    conn = engine._conn_or_raise()
    assert engine.lookup_person("   ") == (None, [])
    assert storage.find_live_people_by_lookup_name(conn, "  ", 5) == []
    assert (
        storage.find_live_people_by_lookup_identifier(
            conn, {"email": " "}, as_of=NOW.isoformat(), limit=5
        )
        == []
    )
    assert storage._lookup_fold(None) == ""
