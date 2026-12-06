"""Expose the contact engine over the official SDK's stdio transport."""

from __future__ import annotations

from typing import Any, Literal
from uuid import UUID

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

from universal_contacts.engine import PeopleEngine
from universal_contacts.file_contacts import ContactFormat, import_contacts
from universal_contacts.schemas.ids import CanonicalID

_READ = ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False)
_DESTRUCTIVE = ToolAnnotations(readOnlyHint=False, destructiveHint=True, openWorldHint=False)


def create_server(engine: PeopleEngine) -> FastMCP:
    """Build a server around an initialized local engine."""
    server = FastMCP("universal-contacts")

    @server.tool(annotations=_READ)
    def search_people(query: str, limit: int = 10) -> list[dict[str, Any]]:
        """Search active people by name, alias, or identifier."""
        return [
            person.model_dump(mode="json")
            for person in engine.search(query, max(1, min(limit, 100)))
        ]

    @server.tool(annotations=_READ)
    def get_person(reference: str) -> dict[str, Any]:
        """Look up a person by canonical ID, unambiguous ID prefix, email, or phone."""
        person = engine.find_person(reference)
        if person is None:
            return {"person": None}
        return {
            "person": person.model_dump(mode="json"),
            "owner_facts": engine.get_owner_facts(str(person.canonical_id)),
        }

    server.add_tool(get_person, name="whois", annotations=_READ)

    @server.tool(annotations=_READ)
    def list_identifiers(reference: str) -> list[dict[str, str]]:
        """List a person's current identifiers and their row IDs for split operations."""
        return engine.list_identifier_rows(engine.require_person_id(reference))

    @server.tool(annotations=_READ)
    def list_candidates() -> list[dict[str, Any]]:
        """List pending merge candidates with their scores and reasons."""
        return engine.get_pending_candidates()

    @server.tool(annotations=_READ)
    def explain_match(candidate_id: str) -> dict[str, Any]:
        """Read the stored evidence and decision status for an existing merge candidate."""
        return engine.explain_match(candidate_id)

    @server.tool(annotations=_DESTRUCTIVE)
    def merge(candidate_id: str) -> dict[str, str]:
        """Accept a pending merge candidate and return the surviving canonical ID."""
        return {"canonical_id": str(engine.accept_merge(candidate_id))}

    @server.tool(annotations=_DESTRUCTIVE)
    def split(reference: str, identifier_ids: list[str]) -> dict[str, str | int]:
        """Move selected identifier rows to a new canonical person and record a veto."""
        new_id, moved = engine.merge_persons_split_person(
            engine.require_person_id(reference),
            identifier_ids,
            "Owner split",
            "mcp",
            strict=True,
        )
        return {"canonical_id": new_id, "identifiers_moved": moved}

    @server.tool(annotations=_DESTRUCTIVE)
    def veto(candidate_id: str) -> dict[str, str]:
        """Reject a pending merge candidate and prevent the pair from merging again."""
        engine.reject_merge(candidate_id)
        return {"candidate_id": candidate_id, "status": "rejected"}

    @server.tool(annotations=_DESTRUCTIVE)
    def assert_fact(
        kind: Literal["alias", "relationship", "not_same"],
        reference: str,
        value: str = "",
        other_reference: str | None = None,
    ) -> dict[str, str]:
        """Record an owner assertion. A relationship defaults to the confirmed owner as the second person."""
        return {
            "correction_id": engine.assert_fact(
                kind,
                engine.require_person_id(reference),
                value=value,
                other_person_id=engine.require_person_id(other_reference)
                if other_reference
                else None,
                source="mcp",
            )
        }

    @server.tool(annotations=_DESTRUCTIVE)
    def set_owner(reference: str) -> dict[str, str]:
        """Confirm an existing active person as the owner, replacing any prior owner."""
        canonical = CanonicalID(value=UUID(engine.require_person_id(reference)))
        return {"canonical_id": str(engine.confirm_owner(canonical))}

    @server.tool(name="import", annotations=_DESTRUCTIVE)
    def import_file(
        content: str, format: ContactFormat, source: str = "file_import"
    ) -> dict[str, object]:
        """Ingest supplied CSV, JSON, or vCard content. Shared hard identifiers can merge people."""
        return import_contacts(
            engine,
            content,
            format,
            source=source,
            now=engine._get_now_dt(),
            default_phone_region=engine.default_phone_region,
        )

    return server
