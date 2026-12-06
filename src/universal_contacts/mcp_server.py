"""Expose the contact engine to MCP clients (official SDK, stdio transport).

Every contact operation an agent needs is here: look up, add, merge (owner-confirmed), find and
review duplicates, see and undo merges, split, assert owner facts, import and export. Read tools are annotated
read-only; write tools are annotated destructive so clients can ask the user first. A person
reference may be a canonical ID, an email, a phone number, or an exact name or alias.
"""

from __future__ import annotations

import functools
import hmac
import json
from collections.abc import Callable
from typing import Any, Literal
from uuid import UUID

from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from mcp.types import ToolAnnotations

from universal_contacts.engine import PeopleEngine
from universal_contacts.errors import MergeConfirmationError, PersonNotFoundError
from universal_contacts.file_contacts import (
    ContactFormat,
    ContactRecord,
    export_contacts,
    import_contacts,
    ingest_records,
)
from universal_contacts.same_person import confirm_merge, preview_merge
from universal_contacts.schemas.errors import UniversalContactsError
from universal_contacts.schemas.identity import IdentifierType
from universal_contacts.schemas.ids import CanonicalID

_READ = ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False)
_DESTRUCTIVE = ToolAnnotations(readOnlyHint=False, destructiveHint=True, openWorldHint=False)


def _typed_errors[F: Callable[..., Any]](fn: F) -> F:
    """Report a domain error as JSON (type, message, details) so an agent can recover.

    Ambiguous names carry their candidates, conflicts carry the holder, and every error carries
    the next step (``details.user_action``).
    """

    @functools.wraps(fn)
    def run(*args: Any, **kwargs: Any) -> Any:
        try:
            return fn(*args, **kwargs)
        except UniversalContactsError as exc:
            raise ToolError(
                json.dumps(
                    {"error": type(exc).__name__, "message": str(exc), "details": exc.details},
                    default=str,
                    ensure_ascii=False,
                )
            ) from exc

    return run  # type: ignore[return-value]  # functools.wraps keeps fn's signature


def create_server(engine: PeopleEngine, *, read_only: bool = False) -> FastMCP:
    """Build a server around an initialized local engine, optionally limited to lookup tools."""
    server = FastMCP("universal-contacts")
    _tool = server.tool

    def tool(**options: Any) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
        def register(fn: Callable[..., Any]) -> Callable[..., Any]:
            _tool(**options)(_typed_errors(fn))
            return fn

        return register

    server.tool = tool  # type: ignore[method-assign]  # every tool below reports typed errors

    @server.tool(annotations=_READ)
    def search_people(query: str, limit: int = 10) -> list[dict[str, Any]]:
        """Search active people by name, alias, or identifier."""
        return [
            person.model_dump(mode="json")
            for person in engine.search(query, max(1, min(limit, 100)))
        ]

    @server.tool(annotations=_READ)
    def get_person(reference: str) -> dict[str, Any]:
        """Look up one person by canonical ID, email, phone, or exact name or alias."""
        try:
            person = engine.resolve_reference(reference)
        except PersonNotFoundError:
            return {"person": None}
        return {
            "person": person.model_dump(mode="json"),
            "owner_facts": engine.get_owner_facts(str(person.canonical_id)),
            "merge_provenance": engine.get_person_merge_provenance(str(person.canonical_id)),
        }

    @server.tool(annotations=_READ)
    def whois(reference: str) -> dict[str, Any]:
        """Look up a name, first name, nickname, canonical ID, or identifier.

        Returns names and normalized identifiers for one person, or a short candidate list.
        """
        person, candidates = engine.lookup_person(reference)
        if person is None:
            return {"person": None, "candidates": candidates} if candidates else {"person": None}
        canonical_id = str(person.canonical_id)
        details = engine.get_lookup_details(canonical_id)
        card = person.model_dump(mode="json", exclude={"identifiers"})
        card["identifiers"] = details.pop("identifiers")
        return {
            "person": card,
            **details,
            "merge_provenance": engine.get_person_merge_provenance(canonical_id),
        }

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
        """Read a review candidate's evidence plus a merge preview and confirmation_token.

        To accept, show the preview to the user, then call merge with the token.
        """
        candidate = engine.explain_match(candidate_id)
        if candidate["status"] not in ("pending", "asked"):
            return {**candidate, "merge_preview": None}  # already decided
        preview = preview_merge(engine, candidate["a_canonical_id"], candidate["b_canonical_id"])
        return {**candidate, "merge_preview": preview}

    if read_only:
        return server

    @server.tool(annotations=_READ)
    def find_duplicates(include_similar_names: bool = False) -> list[dict[str, Any]]:
        """Find likely duplicate people: shared email, shared phone, identical name.

        ``include_similar_names`` adds a slower similar-name pass. Use propose_merge on a pair.
        """
        return engine.find_duplicate_groups(fuzzy=include_similar_names)

    @server.tool(annotations=_READ)
    def propose_merge(person_a: str, person_b: str, override_veto: bool = False) -> dict[str, Any]:
        """Preview merging two people the user says are the same. Writes nothing.

        Show the returned summary to the user. If they agree, call merge_people with the same two
        references and the returned confirmation_token. ``blocked`` explains a refused merge.
        Set ``override_veto`` only when the user explicitly wants to merge a pair they earlier
        marked as different or un-merged; the preview then shows the earlier reason.
        """
        return preview_merge(engine, person_a, person_b, override_veto=override_veto)

    @server.tool(annotations=_DESTRUCTIVE)
    def merge_people(
        person_a: str, person_b: str, confirmation_token: str, override_veto: bool = False
    ) -> dict[str, Any]:
        """Merge two people after the user confirmed the propose_merge preview.

        Refuses if either record changed since the preview; preview again in that case. Pass the
        same ``override_veto`` as the preview. The result's merge_event_id can be undone.
        """
        return confirm_merge(
            engine, person_a, person_b, confirmation_token, source="mcp",
            override_veto=override_veto,
        )

    @server.tool(annotations=_READ)
    def list_merges(reference: str | None = None, limit: int = 20) -> list[dict[str, Any]]:
        """List recent merges, newest first: for everyone, or for one person and their lineage.

        Each has an event_id, who was merged into whom, how and by what, and can_undo.
        """
        return engine.list_merges(reference, limit=limit)

    @server.tool(annotations=_READ)
    def preview_undo(merge_event_id: str) -> dict[str, Any]:
        """Preview undoing one merge (see list_merges or get_person's merge_provenance).

        Writes nothing. Show the summary to the user; if they agree, call undo_merge with the
        returned confirmation_token. ``blocked`` and ``conflicts`` explain why an undo is refused.
        """
        return engine.preview_undo(merge_event_id)

    @server.tool(annotations=_DESTRUCTIVE)
    def undo_merge(
        merge_event_id: str, confirmation_token: str, reason: str = "Owner undid merge"
    ) -> dict[str, Any]:
        """Undo a merge after the user confirmed the preview_undo preview.

        Restores the merged-away person with exactly the identifiers that came from them and
        marks the two as different people. Refuses if anything changed since the preview.
        """
        return engine.undo_merge(merge_event_id, confirmation_token, source="mcp", reason=reason)

    @server.tool(annotations=_DESTRUCTIVE)
    def add_contact(
        name: str = "",
        emails: list[str] | None = None,
        phones: list[str] | None = None,
        source: str = "mcp",
    ) -> dict[str, Any]:
        """Add a contact. It is matched like an import: a known email or phone joins that person."""
        record = ContactRecord(name=name, emails=emails or [], phones=phones or [])
        result = ingest_records(
            engine,
            [record],
            source=source,
            now=engine._get_now_dt(),
            default_phone_region=engine.default_phone_region,
        )
        return {"canonical_id": result["canonical_ids"][0]}

    @server.tool(annotations=_DESTRUCTIVE)
    def add_identifier(person: str, identifier_type: IdentifierType, value: str) -> dict[str, str]:
        """Attach an identifier (email, phone_e164, whatsapp_jid, slack_uid, ...) to a person."""
        return {
            "correction_id": engine.add_identifier(
                engine.require_person_id(person), identifier_type, value, "Added via MCP", "mcp"
            )
        }

    @server.tool(annotations=_DESTRUCTIVE)
    def remove_identifier(person: str, identifier_id: str) -> dict[str, str]:
        """Detach one identifier row (see list_identifiers) from a person."""
        return {
            "correction_id": engine.remove_identifier(
                engine.require_person_id(person), identifier_id, "Removed via MCP", "mcp"
            )
        }

    @server.tool(annotations=_DESTRUCTIVE)
    def rename_person(person: str, name: str) -> dict[str, str]:
        """Set a person's preferred name. The old name stays searchable as a variant."""
        return {
            "correction_id": engine.correct_person(
                engine.require_person_id(person), "preferred_name", name, "Renamed via MCP", "mcp"
            )
        }

    @server.tool(annotations=_READ)
    def export(format: ContactFormat = "json") -> str:
        """Export every active person as JSON, CSV, or vCard text."""
        return export_contacts(engine.get_all_known(), format)

    @server.tool(annotations=_DESTRUCTIVE)
    def merge(candidate_id: str, confirmation_token: str) -> dict[str, str]:
        """Accept a review candidate after the user confirmed explain_match's merge_preview."""
        candidate = engine.explain_match(candidate_id)
        preview = preview_merge(engine, candidate["a_canonical_id"], candidate["b_canonical_id"])
        expected = preview["confirmation_token"]
        if expected is None or not hmac.compare_digest(confirmation_token, expected):
            raise MergeConfirmationError(
                "This candidate changed since the preview, or the token is wrong. "
                "Nothing was merged.",
                details={"step": "merge", "user_action": "Call explain_match again."},
            )
        winner = engine.accept_merge(
            candidate_id, source="mcp", confirmation_token=confirmation_token
        )
        return {"canonical_id": str(winner)}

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
