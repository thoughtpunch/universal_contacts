"""``resolve() is None`` for a forgotten holder never becomes a new or revived person.

Public resolution answers None for a tombstoned identifier, which a consumer could mistake for
"unknown". Every in-package path that acts on that None is pinned here: none of them creates a
person, re-activates the forgotten one, or attaches the value to someone else.
"""

from __future__ import annotations

import asyncio
from uuid import UUID

import pytest
from mcp.shared.memory import create_connected_server_and_client_session
from merge_undo_support import NOW, add, assert_one, conn, make_engine, signal

from universal_contacts.engine import PeopleEngine
from universal_contacts.errors import IdentifierConflictError
from universal_contacts.file_contacts import import_contacts, preview_import
from universal_contacts.mcp_server import create_server
from universal_contacts.schemas.identity import CanonicalID, ForgetScope, IdentifierType
from universal_contacts.testing.factories import make_identifier

pytestmark = pytest.mark.unit

GONE_MAIL = "bexley@ormandine.example"
GONE_PHONE = "+15550100163"


def _store() -> tuple[PeopleEngine, str, str]:
    engine = make_engine()
    keeper = add(engine, "Tereli Quorvane", ["tereli@quorvane.example"])
    gone = add(engine, "Bexley Ormandine", [GONE_MAIL], [GONE_PHONE])
    engine.forget_person(
        engine.resolve_reference(gone).canonical_id,
        reason="asked", scope=ForgetScope.whole_person, now=NOW,
    )
    return engine, keeper, gone


def _state(engine: PeopleEngine) -> tuple[list[tuple[object, ...]], list[tuple[object, ...]]]:
    c = conn(engine)
    persons = [tuple(r) for r in c.execute(
        "SELECT id, is_active, forgotten_at IS NOT NULL FROM persons ORDER BY id")]
    holders = [tuple(r) for r in c.execute(
        "SELECT canonical_id, identifier_type, normalized_value, valid_until FROM identifiers "
        "WHERE normalized_value IN (?, ?) ORDER BY 1, 2", (GONE_MAIL, GONE_PHONE))]
    return persons, holders


def _assert_untouched(engine: PeopleEngine, before: object, gone: str) -> None:
    assert _state(engine) == before
    assert engine.is_forgotten(_cid(gone))
    assert engine.resolve(make_identifier(GONE_MAIL, observed_at=NOW)) is None


def _cid(person: str) -> CanonicalID:
    return CanonicalID(value=UUID(person))


def test_ingest_of_a_tombstoned_identifier_creates_and_revives_nobody() -> None:
    engine, _keeper, gone = _store()
    before = _state(engine)
    probe = make_identifier(GONE_MAIL, observed_at=NOW)
    assert engine.resolve(probe) is None and engine.is_forgotten_identifier(probe)
    assert assert_one(engine, signal("Bexley Ormandine", emails=(GONE_MAIL,), source="mail")) == gone
    assert_one(engine, signal("B. Ormandine", phones=(GONE_PHONE,), source="chat"))
    _assert_untouched(engine, before, gone)


def test_file_import_of_a_tombstoned_identifier_creates_and_revives_nobody() -> None:
    engine, _keeper, gone = _store()
    before = _state(engine)
    content = f"name,email,phone\nBexley Ormandine,{GONE_MAIL},{GONE_PHONE}\n"
    preview = preview_import(engine, content, "csv", now=NOW, default_phone_region="US")
    assert preview == {
        "dry_run": True, "records": 1, "would_match_existing": 1, "would_create": 0,
    }
    result = import_contacts(
        engine, content, "csv", source="file_import", now=NOW, default_phone_region="US"
    )
    assert result["records_imported"] == 1
    _assert_untouched(engine, before, gone)


def test_find_or_activate_does_not_activate_a_tombstoned_identifier() -> None:
    engine, _keeper, gone = _store()
    before = _state(engine)
    for id_type, value in ((IdentifierType.email, GONE_MAIL), (IdentifierType.phone_e164, GONE_PHONE)):
        found = engine.find_or_activate_person(id_type, value, NOW)
        assert found == {"canonical_id": None, "matched": "none", "activated_card_ids": []}
    _assert_untouched(engine, before, gone)


def test_adding_a_tombstoned_identifier_to_someone_else_is_refused_without_naming_them() -> None:
    engine, keeper, gone = _store()
    before = _state(engine)
    with pytest.raises(IdentifierConflictError) as caught:
        engine.add_identifier(keeper, "email", GONE_MAIL, "typo fix", "test")
    details = caught.value.details
    assert details["step"] == "add_identifier" and "holder_canonical_id" not in details
    assert gone not in str(caught.value) and gone not in str(details)
    assert "unforget" in details["user_action"]
    _assert_untouched(engine, before, gone)


def test_mcp_add_assert_and_import_cannot_recreate_a_forgotten_person() -> None:
    async def exercise() -> None:
        engine, keeper, gone = _store()
        before = _state(engine)
        server = create_server(engine)
        async with create_connected_server_and_client_session(server._mcp_server) as session:
            added = await session.call_tool(
                "add_contact", {"name": "Bexley Ormandine", "emails": [GONE_MAIL]}
            )
            assert not added.isError
            refused = await session.call_tool(
                "add_identifier",
                {"reference": keeper, "identifier_type": "email", "value": GONE_MAIL},
            )
            assert refused.isError and gone not in refused.content[0].text
            by_value = await session.call_tool(
                "assert_fact", {"kind": "alias", "reference": GONE_MAIL, "value": "Bex"}
            )
            assert by_value.isError
            imported = await session.call_tool(
                "import", {"content": f"name,email\nBex,{GONE_MAIL}\n", "format": "csv"}
            )
            assert not imported.isError
        _assert_untouched(engine, before, gone)

    asyncio.run(exercise())
