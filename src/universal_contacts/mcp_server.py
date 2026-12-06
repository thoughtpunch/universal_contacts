"""Expose the contact engine to MCP clients (official SDK, stdio transport).

The loop an agent follows, with the owner deciding every merge:

    get_status → list_candidates → explain_match → (show the owner) →
    accept_candidate | reject_candidate → undo_merge if the owner changes their mind

and for two people the owner names directly: ``propose_merge`` → ``merge_people``.

Read tools are annotated read-only. Writes that only add (a contact, an identifier, a name, a
fact, a rejection) are annotated non-destructive; writes that change or remove existing identity
decisions (merge, undo, split, remove, set owner, import) are annotated destructive so a client
asks the user first. Every person argument is called ``reference``: a canonical ID, an email, a
phone number, or an exact name or alias. Errors are JSON with a stable ``code`` and a next step.
"""

from __future__ import annotations

import functools
import json
from collections.abc import Callable
from typing import Any, Literal

from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from mcp.types import ToolAnnotations

from universal_contacts import review
from universal_contacts.engine import PeopleEngine
from universal_contacts.file_contacts import (
    ContactFormat,
    ContactRecord,
    export_contacts,
    import_contacts,
    ingest_records,
    preview_import,
)
from universal_contacts.same_person import (
    confirm_merge,
    preview_merge,
)
from universal_contacts.schemas.errors import UniversalContactsError
from universal_contacts.schemas.identity import IdentifierType

_READ = ToolAnnotations(
    readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False
)
#: Adds something; changes or removes no existing identity decision.
_ADDITIVE = ToolAnnotations(
    readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False
)
_DESTRUCTIVE = ToolAnnotations(
    readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=False
)
_OVERRIDE_ACTION = (
    "Ask the owner whether to override their earlier decision. If yes, call propose_merge "
    "again with override_veto=true and show the new preview."
)


def _typed_errors[F: Callable[..., Any]](fn: F) -> F:
    """Report a domain error as JSON (error, code, message, details) so an agent can recover.

    ``code`` is stable. Ambiguous names carry their candidates, conflicts carry the holder, and
    every error carries the next step in tool terms (``details.user_action``).
    """

    @functools.wraps(fn)
    def run(*args: Any, **kwargs: Any) -> Any:
        try:
            return fn(*args, **kwargs)
        except UniversalContactsError as exc:
            raise ToolError(
                json.dumps(review.error_payload(exc, "mcp"), default=str, ensure_ascii=False)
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

    def rename(winner: str, preferred_name: str | None) -> None:
        if preferred_name:
            engine.correct_person(
                winner, "preferred_name", preferred_name, "Owner chose this name at merge", "mcp"
            )

    @server.tool(annotations=_READ)
    def get_status() -> dict[str, Any]:
        """Start here: how many people, how many suggested duplicates wait, and who the owner is."""
        health = engine.health()
        owner = engine.get_confirmed_owner()
        person = engine.get_person(owner) if owner else None
        return {
            "person_count": health["person_count"],
            "pending_candidates": health["pending_candidates"],
            "deferred_candidates": len(engine.get_deferred_candidates()),
            "owner": {"canonical_id": str(owner), "preferred_name": person.preferred_name}
            if owner and person
            else None,
        }

    @server.tool(annotations=_READ)
    def search_people(query: str, limit: int = 10) -> list[dict[str, Any]]:
        """Search active people by name, alias, or identifier."""
        return [
            person.model_dump(mode="json")
            for person in engine.search(query, max(1, min(limit, 100)))
        ]

    @server.tool(annotations=_READ)
    def get_person(reference: str) -> dict[str, Any]:
        """Look up one person by canonical ID, email, phone, or exact name or alias.

        An unknown reference is a PERSON_NOT_FOUND error; a name several people share is
        AMBIGUOUS_REFERENCE with the candidates. Use search_people for a looser match.
        """
        person = engine.resolve_reference(reference)
        return {
            "person": person.model_dump(mode="json"),
            "owner_facts": engine.get_owner_facts(str(person.canonical_id)),
            "merge_provenance": engine.get_person_merge_provenance(str(person.canonical_id)),
        }

    @server.tool(annotations=_READ)
    def whois(reference: str) -> dict[str, Any]:
        """Look up a name, first name, nickname, canonical ID, or identifier — looser than
        get_person.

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
        """List a person's current identifiers, each with the row_id that split and
        remove_identifier take."""
        return [
            {"row_id": row["id"], "identifier_type": row["identifier_type"], "value": row["value"]}
            for row in engine.list_identifier_rows(engine.require_person_id(reference))
        ]

    @server.tool(annotations=_READ)
    def list_candidates(
        limit: int = 20, offset: int = 0, min_score: float = 0.0, owner_only: bool = False
    ) -> dict[str, Any]:
        """Read the review queue of suggested duplicates, a page at a time.

        Each candidate has its candidate_id, both people (canonical_id, name, emails, phones,
        sources), a confidence (percent and very likely / likely / unsure), and a one-line
        headline in the owner's words. "Looks like the owner" comes first, then the most
        confident; ones the owner skipped come last. ``owner_only`` keeps only the first kind.
        Next: explain_match(candidate_id), show it to the owner, then accept_candidate or
        reject_candidate.
        """
        rows = review.open_candidates(engine, min_score=min_score, owner_only=owner_only)
        page = rows[max(offset, 0) : max(offset, 0) + max(1, min(limit, 100))]
        candidates = []
        for row in page:
            view = review.candidate_view(engine, row)
            del view["reasons"], view["owner_explanation"], view["id"]  # explain_match has them
            candidates.append(view)
        return {
            "total": len(rows),
            "offset": max(offset, 0),
            "returned": len(candidates),
            "candidates": candidates,
        }

    @server.tool(annotations=_READ)
    def explain_match(candidate_id: str) -> dict[str, Any]:
        """Explain one suggested duplicate and preview the merge. Writes nothing.

        ``owner_explanation`` says why in the owner's words (reasons_for, reasons_against,
        confidence); ``reasons`` keeps the scorer's structured evidence beside it;
        ``merge_preview`` says what would move and carries the confirmation_token. Show the
        explanation and the preview to the owner, then call accept_candidate with the token,
        or reject_candidate. ``merge_preview`` is null once the candidate is decided.
        """
        candidate = engine.explain_match(candidate_id)
        view = {**candidate, **review.candidate_view(engine, candidate)}
        if candidate["status"] not in review.OPEN_STATUSES:
            return {**view, "merge_preview": None}  # already decided
        preview = preview_merge(engine, candidate["a_canonical_id"], candidate["b_canonical_id"])
        return {**view, "merge_preview": preview}

    if read_only:
        return server

    @server.tool(annotations=_DESTRUCTIVE)
    def accept_candidate(
        candidate_id: str, confirmation_token: str, preferred_name: str | None = None
    ) -> dict[str, Any]:
        """Merge a suggested duplicate after the owner confirmed explain_match's merge_preview.

        Refuses if either record changed since the preview. Returns the surviving
        canonical_id, the merged_canonical_id, and the merge_event_id that preview_undo and
        undo_merge take. ``preferred_name`` names the merged person; default is the kept name.
        """
        return review.accept_candidate(
            engine, candidate_id, confirmation_token, source="mcp", preferred_name=preferred_name
        )

    @server.tool(annotations=_ADDITIVE)
    def reject_candidate(candidate_id: str) -> dict[str, str]:
        """Record that a suggested pair are different people. They are never suggested again."""
        engine.reject_merge(candidate_id)
        return {"candidate_id": candidate_id, "status": "rejected"}

    # Earlier names, kept for clients that stored them.
    for old_name, replacement, hints in (
        ("merge", accept_candidate, _DESTRUCTIVE),
        ("veto", reject_candidate, _ADDITIVE),
    ):
        server.tool(
            name=old_name,
            description=f"Deprecated name of {replacement.__name__}; same arguments.",
            annotations=hints,
        )(replacement)

    @server.tool(annotations=_READ)
    def find_duplicates(include_similar_names: bool = False) -> list[dict[str, Any]]:
        """Scan for likely duplicates outside the review queue: shared email, shared phone,
        identical name.

        ``include_similar_names`` adds a slower similar-name pass. These have no candidate_id:
        for a pair the owner wants merged, call propose_merge and then merge_people.
        """
        return engine.find_duplicate_groups(fuzzy=include_similar_names)

    @server.tool(annotations=_READ)
    def propose_merge(
        reference_a: str, reference_b: str, override_veto: bool = False
    ) -> dict[str, Any]:
        """Preview merging two people the owner says are the same. Writes nothing.

        Show the returned summary to the owner. If they agree, call merge_people with the same
        two references and the returned confirmation_token. ``can_proceed`` is false and
        ``blocked`` says why when the merge is refused; for a pair the owner earlier marked as
        different, ``veto_reasons`` and ``user_action`` say how to override. Set
        ``override_veto`` only when the owner explicitly asks for that.
        """
        preview = preview_merge(engine, reference_a, reference_b, override_veto=override_veto)
        preview["can_proceed"] = preview["blocked"] is None
        if preview["blocked"]:
            earlier = preview_merge(engine, reference_a, reference_b, override_veto=True)
            reasons = (earlier.get("veto_override") or {}).get("reasons", [])
            preview["veto_reasons"] = reasons
            preview["user_action"] = _OVERRIDE_ACTION if reasons else "Nothing to merge."
        return preview

    @server.tool(annotations=_DESTRUCTIVE)
    def merge_people(
        reference_a: str,
        reference_b: str,
        confirmation_token: str,
        override_veto: bool = False,
        preferred_name: str | None = None,
    ) -> dict[str, Any]:
        """Merge two people after the owner confirmed the propose_merge preview.

        Refuses if either record changed since the preview; preview again in that case. Pass the
        same ``override_veto`` as the preview. The result's merge_event_id can be undone.
        ``preferred_name`` names the merged person; default is the kept name.
        """
        receipt = confirm_merge(
            engine, reference_a, reference_b, confirmation_token, source="mcp",
            override_veto=override_veto,
        )
        rename(receipt["canonical_id"], preferred_name)
        return receipt

    @server.tool(annotations=_READ)
    def list_merges(reference: str | None = None, limit: int = 20) -> list[dict[str, Any]]:
        """List recent merges, newest first: for everyone, or for one person and their lineage.

        Each has an event_id (the merge_event_id for preview_undo), who was merged into whom,
        how and by what, and can_undo.
        """
        return engine.list_merges(reference, limit=limit)

    @server.tool(annotations=_READ)
    def preview_undo(merge_event_id: str) -> dict[str, Any]:
        """Preview undoing one merge (see list_merges or get_person's merge_provenance).

        Writes nothing. Show the summary to the owner; if they agree, call undo_merge with the
        returned confirmation_token. ``can_proceed`` is false, and ``blocked`` and
        ``conflicts`` explain why, when the undo is refused.
        """
        preview = review.reword(engine.preview_undo(merge_event_id), "mcp")
        return {**preview, "can_proceed": preview["blocked"] is None}

    @server.tool(annotations=_DESTRUCTIVE)
    def undo_merge(
        merge_event_id: str, confirmation_token: str, reason: str = "Owner undid merge"
    ) -> dict[str, Any]:
        """Undo a merge after the owner confirmed the preview_undo preview.

        Restores the merged-away person with exactly the identifiers that came from them and
        marks the two as different people. Refuses if anything changed since the preview.
        """
        return engine.undo_merge(merge_event_id, confirmation_token, source="mcp", reason=reason)

    @server.tool(annotations=_ADDITIVE)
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

    @server.tool(annotations=_ADDITIVE)
    def add_identifier(
        reference: str, identifier_type: IdentifierType, value: str
    ) -> dict[str, str]:
        """Attach an identifier (email, phone_e164, whatsapp_jid, slack_uid, ...) to a person."""
        return {
            "correction_id": engine.add_identifier(
                engine.require_person_id(reference), identifier_type, value, "Added via MCP", "mcp"
            )
        }

    @server.tool(annotations=_DESTRUCTIVE)
    def remove_identifier(reference: str, identifier_row_id: str) -> dict[str, str]:
        """Detach one identifier (its row_id from list_identifiers) from a person."""
        return {
            "correction_id": engine.remove_identifier(
                engine.require_person_id(reference), identifier_row_id, "Removed via MCP", "mcp"
            )
        }

    @server.tool(annotations=_ADDITIVE)
    def rename_person(reference: str, name: str) -> dict[str, str]:
        """Set a person's preferred name. The old name stays searchable as a variant."""
        return {
            "correction_id": engine.correct_person(
                engine.require_person_id(reference), "preferred_name", name,
                "Renamed via MCP", "mcp",
            )
        }

    @server.tool(annotations=_READ)
    def export(format: ContactFormat = "json", limit: int = 100, offset: int = 0) -> str:
        """Export active people as JSON, CSV, or vCard text, ``limit`` at a time (at most 1000).

        get_status reports person_count; raise ``offset`` to page through a large store.
        """
        start = max(offset, 0)
        people = engine.get_all_known()[start : start + max(1, min(limit, 1000))]
        return export_contacts(people, format)

    @server.tool(annotations=_DESTRUCTIVE)
    def split(reference: str, identifier_row_ids: list[str]) -> dict[str, str | int]:
        """Move identifiers (row_ids from list_identifiers) to a new person, and keep the two
        apart from then on."""
        new_id, moved = engine.merge_persons_split_person(
            engine.require_person_id(reference),
            identifier_row_ids,
            "Owner split",
            "mcp",
            strict=True,
        )
        return {"canonical_id": new_id, "identifiers_moved": moved}

    @server.tool(annotations=_ADDITIVE)
    def assert_fact(
        kind: Literal["alias", "relationship", "not_same"],
        reference: str,
        value: str = "",
        other_reference: str | None = None,
    ) -> dict[str, str]:
        """Record a fact the owner states. What each kind takes:

        - alias: ``value`` is the other name; no ``other_reference``.
        - relationship: ``value`` is the label (colleague, sister); ``other_reference`` is the
          second person and defaults to the confirmed owner (see get_status).
        - not_same: ``other_reference`` is required, no ``value``; the pair is never merged.
        """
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
        person = engine.resolve_reference(reference)
        return {"canonical_id": str(engine.confirm_owner(person.canonical_id))}

    @server.tool(name="import", annotations=_DESTRUCTIVE)
    def import_file(
        content: str, format: ContactFormat, source: str = "file_import", dry_run: bool = False
    ) -> dict[str, object]:
        """Ingest supplied CSV, JSON, or vCard content.

        A record sharing an email or phone with an existing person joins that person, which can
        bring two people together. ``dry_run`` validates the content and reports how many
        records would match existing people or be new, writing nothing.
        """
        now, region = engine._get_now_dt(), engine.default_phone_region
        if dry_run:
            return preview_import(engine, content, format, now=now, default_phone_region=region)
        return import_contacts(
            engine, content, format, source=source, now=now, default_phone_region=region
        )

    return server
