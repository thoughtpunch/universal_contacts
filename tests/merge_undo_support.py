"""Shared builders for the merge-provenance / undo tests. Synthetic data only."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from typing import Any

from universal_contacts import storage
from universal_contacts.engine import PeopleEngine
from universal_contacts.file_contacts import ContactRecord, ingest_records
from universal_contacts.same_person import confirm_merge, preview_merge
from universal_contacts.schemas.evidence import IdentitySignal
from universal_contacts.schemas.identity import IdentifierType, IdentityName, RawIdentifier

NOW = datetime(2026, 1, 15, 12, tzinfo=UTC)
LATER = datetime(2026, 2, 1, 9, tzinfo=UTC)

#: Columns stamped from the wall clock at the write boundary (audit columns). They are not
#: part of the identity state and differ between two otherwise identical runs.
_WALL_CLOCK = {"created_at", "updated_at", "ingested_at"}
_STATE_TABLES = (
    "persons",
    "identifiers",
    "name_variants",
    "veto_pairs",
    "merge_veto",
    "merge_candidates",
    "merge_log",
    "corrections",
    "entity_kind_assertions",
    "directory_cards",
    "identity_projection_state",
)


def make_engine(db_path: str = ":memory:", now: datetime = NOW) -> PeopleEngine:
    engine = PeopleEngine(db_path=db_path, now=now, default_phone_region="US")
    engine.initialize()
    return engine


def conn(engine: PeopleEngine) -> sqlite3.Connection:
    return engine._conn_or_raise()


def add(
    engine: PeopleEngine,
    name: str,
    emails: tuple[str, ...] | list[str] = (),
    phones: tuple[str, ...] | list[str] = (),
    source: str = "test",
) -> str:
    """Import one contact the way a file import does; return the canonical ID it resolved to."""
    record = ContactRecord(name=name, emails=list(emails), phones=list(phones))
    result = ingest_records(engine, [record], source=source, now=NOW, default_phone_region="US")
    return str(result["canonical_ids"][0])  # type: ignore[index]


def signal(
    name: str,
    *,
    emails: tuple[str, ...] = (),
    phones: tuple[str, ...] = (),
    cards: tuple[str, ...] = (),
    other: tuple[tuple[IdentifierType, str], ...] = (),
    source: str = "test",
    is_self: bool = False,
) -> IdentitySignal:
    typed = [
        *((IdentifierType.email, value) for value in emails),
        *((IdentifierType.phone_e164, value) for value in phones),
        *((IdentifierType.apple_contact_id, value) for value in cards),
        *other,
    ]
    return IdentitySignal(
        identifiers=[
            RawIdentifier(identifier_type=kind, value=value, source=source, observed_at=NOW)
            for kind, value in typed
        ],
        is_self=is_self,
        co_occurrence_context="test signal",
        display_name=IdentityName(value=name, source=source, confidence=1.0) if name else None,
        source=source,
        observed_at=NOW,
    )


def assert_one(engine: PeopleEngine, sig: IdentitySignal) -> str:
    return str(engine.assert_identities([sig])[0])


def merge(engine: PeopleEngine, a: str, b: str, *, source: str = "test") -> dict[str, Any]:
    """Owner-confirmed merge through the two-step same-person flow."""
    preview = preview_merge(engine, a, b)
    assert preview["blocked"] is None, preview
    return confirm_merge(engine, a, b, preview["confirmation_token"], source=source)


def undo(engine: PeopleEngine, event_id: str, *, reason: str = "They are two people") -> dict:
    preview = engine.preview_undo(event_id)
    assert preview["blocked"] is None, preview
    return engine.undo_merge(event_id, preview["confirmation_token"], source="test", reason=reason)


def live(engine: PeopleEngine, canonical_id: str) -> bool:
    return storage.is_live_person(conn(engine), canonical_id)


def identifier_rows(engine: PeopleEngine, canonical_id: str) -> list[tuple[Any, ...]]:
    """``(seq, type, value, valid_from, valid_until)`` for every row a person holds."""
    return [
        tuple(row)
        for row in conn(engine).execute(
            "SELECT seq, identifier_type, value, valid_from, valid_until FROM identifiers "
            "WHERE canonical_id = ? ORDER BY seq",
            (canonical_id,),
        )
    ]


def merge_events(engine: PeopleEngine) -> list[dict[str, Any]]:
    cursor = conn(engine).execute("SELECT * FROM merge_log ORDER BY seq")
    columns = [column[0] for column in cursor.description]
    return [dict(zip(columns, row, strict=True)) for row in cursor.fetchall()]


def snapshot_of(event: dict[str, Any]) -> dict[str, Any]:
    return json.loads(event["pre_merge_snapshot_json"])


def fts_clean(engine: PeopleEngine) -> bool:
    return engine.health(check_fts=True)["fts"] == {"missing": 0, "surplus": 0, "stale": 0}


def _without_wall_clock(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _without_wall_clock(v) for k, v in value.items() if k not in _WALL_CLOCK}
    if isinstance(value, list):
        return [_without_wall_clock(item) for item in value]
    return value


def state(engine: PeopleEngine) -> dict[str, list[dict[str, Any]]]:
    """The identity state of the whole store, minus wall-clock audit columns."""
    dump: dict[str, list[dict[str, Any]]] = {}
    for table in _STATE_TABLES:
        cursor = conn(engine).execute(f"SELECT * FROM {table}")
        columns = [column[0] for column in cursor.description]
        rows = []
        for raw in cursor.fetchall():
            row = dict(zip(columns, raw, strict=True))
            if row.get("pre_merge_snapshot_json"):
                row["pre_merge_snapshot_json"] = json.loads(row["pre_merge_snapshot_json"])
            rows.append(_without_wall_clock(row))
        dump[table] = sorted(rows, key=lambda r: json.dumps(r, sort_keys=True, default=str))
    return dump
